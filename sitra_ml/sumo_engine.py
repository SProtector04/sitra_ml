import os
import random
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .controller import DemandModel, decide_control
from .dataset import ACCESS_COLUMNS


_ROUTES = {
    "BANIC_SUTIABA": {
        "count_north": "banic_ns",
        "count_south": "banic_sn",
        "count_east": "banic_ew",
        "count_west": "banic_we",
    },
    "PALI_PROQUINSA": {
        "count_north": "pali_ns",
        "count_south": "pali_sn",
        "count_east": "pali_ew",
        "count_west": "pali_we",
    },
}
_TLS_IDS = {"BANIC_SUTIABA": "banic", "PALI_PROQUINSA": "pali"}


def _sumo_binary() -> str:
    configured = os.environ.get("SUMO_BINARY")
    if configured:
        return configured
    discovered = shutil.which("sumo")
    if discovered:
        return discovered
    sumo_home = os.environ.get("SUMO_HOME")
    if sumo_home:
        for candidate in (
            Path(sumo_home) / "bin" / "sumo.exe",
            Path(sumo_home) / "bin" / "sumo",
            Path(sumo_home) / "sumo.exe",
        ):
            if candidate.exists():
                return str(candidate)
    raise RuntimeError(
        "No se encontró SUMO. Añade sumo a PATH o configura SUMO_BINARY."
    )


def _get_traci():
    try:
        import traci
    except ImportError as error:
        raise RuntimeError(
            "No se encontró TraCI. Instala requirements.txt en este Python."
        ) from error
    return traci


def _route_file(
    series: list[dict[str, Any]],
    intersection_id: str,
    seed: int,
    interval_seconds: int,
    output: Path,
) -> None:
    root = ET.Element("routes")
    ET.SubElement(
        root,
        "vType",
        {
            "id": "car",
            "accel": "2.6",
            "decel": "4.5",
            "sigma": "0.5",
            "length": "5",
            "maxSpeed": "13.89",
        },
    )
    intersection_routes = _ROUTES[intersection_id]
    for route_id, edges in {
        "banic_ns": "b_n_in b_s_out",
        "banic_sn": "b_s_in b_n_out",
        "banic_we": "b_w_in b_to_p p_e_out",
        "banic_ew": "p_e_in p_to_b b_w_out",
        "pali_ns": "p_n_in p_s_out",
        "pali_sn": "p_s_in p_n_out",
        "pali_we": "b_w_in b_to_p p_e_out",
        "pali_ew": "p_e_in p_to_b b_w_out",
    }.items():
        ET.SubElement(root, "route", {"id": route_id, "edges": edges})

    rng = random.Random(seed)
    vehicles = []
    interval = interval_seconds
    for interval_index, row in enumerate(series):
        begin = interval_index * interval
        for column in ACCESS_COLUMNS:
            route_id = intersection_routes[column]
            count = int(row[column])
            for vehicle_index in range(count):
                depart = begin + (vehicle_index + rng.random()) * interval / max(count, 1)
                vehicles.append(
                    (
                        depart,
                        {
                            "id": f"v{len(vehicles)}",
                            "type": "car",
                            "route": route_id,
                            "depart": f"{depart:.2f}",
                        },
                    )
                )
    for _, attributes in sorted(vehicles, key=lambda item: item[0]):
        ET.SubElement(root, "vehicle", attributes)
    output.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(output, encoding="utf-8", xml_declaration=True)


def _signal_groups(network: Path, tls_id: str) -> tuple[str, str, list[str]]:
    root = ET.parse(network).getroot()
    connections = [
        connection
        for connection in root.iter("connection")
        if connection.get("tl") == tls_id
    ]
    if not connections:
        raise ValueError(f"No se encontraron enlaces semafóricos para {tls_id}.")
    indices = [int(item.get("linkIndex", "0")) for item in connections]
    size = max(indices) + 1
    north_south = ["r"] * size
    east_west = ["r"] * size
    lanes = set()
    for item in connections:
        if item.get("dir") != "s":
            continue
        index = int(item.get("linkIndex", "0"))
        incoming = item.get("from", "")
        target = north_south if incoming.endswith("_n_in") or incoming.endswith("_s_in") else east_west
        target[index] = "G"
    for item in connections:
        incoming = item.get("from", "")
        lanes.add(f"{incoming}_0")
    return "".join(north_south), "".join(east_west), sorted(lanes)


def run_sumo(
    series: list[dict[str, Any]],
    intersection_id: str,
    policy: str,
    model: DemandModel,
    config: dict[str, Any],
    seed: int,
) -> dict[str, float]:
    if intersection_id not in _ROUTES:
        raise ValueError(f"Intersección no configurada para SUMO: {intersection_id}")
    traci = _get_traci()
    sumo_dir = Path(__file__).resolve().parents[1] / "sumo"
    network = sumo_dir / "red_leon.net.xml"
    additionals = sumo_dir / "semaforos.add.xml"
    if not network.exists():
        raise FileNotFoundError(f"No se encontró la red SUMO: {network}")
    routes = sumo_dir / "demanda_evaluacion.rou.xml"
    interval_seconds = int(config["project"]["interval_seconds"])
    _route_file(series, intersection_id, seed, interval_seconds, routes)
    tls_id = _TLS_IDS[intersection_id]
    ns_state, ew_state, incoming_lanes = _signal_groups(network, tls_id)
    all_red = "r" * len(ns_state)
    controller = config["controller"]
    intersection = next(
        item for item in config["intersections"] if item["id"] == intersection_id
    )
    min_green = int(controller["min_green_seconds"])
    max_green = int(controller["max_green_seconds"])

    def select_green(group: str, row: dict[str, Any]) -> tuple[str, int, str]:
        state = ns_state if group == "N-S" else ew_state
        yellow = "".join("y" if char == "G" else "r" for char in state)
        if policy == "fijo":
            duration = int(intersection["fixed_green_seconds"][group])
            return state, duration, yellow
        decision = decide_control(model.predict(row), config)
        duration = decision["green_seconds"]
        if group == "E-W":
            duration = min_green + max_green - duration
        return state, min(max(duration, min_green), max_green), yellow

    command = [
        _sumo_binary(),
        "--net-file",
        str(network),
        "--route-files",
        str(routes),
        "--additional-files",
        str(additionals),
        "--begin",
        "0",
        "--end",
        "5400",
        "--step-length",
        "1",
        "--no-step-log",
        "true",
        "--duration-log.disable",
        "true",
        "--seed",
        str(seed),
    ]
    states: dict[str, dict[str, Any]] = {}
    wait_vehicle_seconds = 0
    queue_samples = 0
    queue_sum = 0
    max_queue = 0
    departed = 0
    arrived = 0
    try:
        traci.start(command)
        tls_ids = set(traci.trafficlight.getIDList())
        if tls_id not in tls_ids:
            raise RuntimeError(f"El semáforo {tls_id} no existe en la red cargada.")
        initial_row = series[0]
        initial_group = "N-S"
        initial_state, initial_duration, initial_yellow = select_green(
            initial_group, initial_row
        )
        traci.trafficlight.setRedYellowGreenState(tls_id, initial_state)
        states[tls_id] = {
            "phase": "green",
            "group": initial_group,
            "state": initial_state,
            "yellow": initial_yellow,
            "duration": initial_duration,
            "elapsed": 0,
            "interval_index": 0,
        }
        lane_ids = set(traci.lane.getIDList())

        while traci.simulation.getMinExpectedNumber() > 0 and traci.simulation.getTime() < 5400:
            traci.simulationStep()
            departed += traci.simulation.getDepartedNumber()
            arrived += traci.simulation.getArrivedNumber()
            current_state = states[tls_id]
            current_queue = sum(
                traci.lane.getLastStepHaltingNumber(lane)
                for lane in incoming_lanes
                if lane in lane_ids
            )
            queue_sum += current_queue
            queue_samples += 1
            max_queue = max(max_queue, current_queue)
            wait_vehicle_seconds += current_queue
            current_state["elapsed"] += 1
            if current_state["elapsed"] < current_state["duration"]:
                continue
            current_state["elapsed"] = 0
            if current_state["phase"] == "green":
                traci.trafficlight.setRedYellowGreenState(
                    tls_id, current_state["yellow"]
                )
                current_state["phase"] = "yellow"
                current_state["duration"] = int(controller["yellow_seconds"])
            elif current_state["phase"] == "yellow":
                traci.trafficlight.setRedYellowGreenState(tls_id, all_red)
                current_state["phase"] = "all_red"
                current_state["duration"] = int(controller["all_red_seconds"])
            else:
                preferred_group = (
                    "E-W" if current_state["group"] == "N-S" else "N-S"
                )
                interval_index = min(
                    int(traci.simulation.getTime()) // interval_seconds,
                    len(series) - 1,
                )
                forecast_row = series[interval_index]
                state, duration, yellow = select_green(
                    preferred_group, forecast_row
                )
                traci.trafficlight.setRedYellowGreenState(tls_id, state)
                current_state.update(
                    {
                        "phase": "green",
                        "group": preferred_group,
                        "state": state,
                        "yellow": yellow,
                        "duration": duration,
                        "interval_index": interval_index,
                    }
                )
    finally:
        if traci.isLoaded():
            traci.close()
        routes.unlink(missing_ok=True)

    return {
        "wait_seconds_per_vehicle": wait_vehicle_seconds / max(departed, 1),
        "delay_seconds_per_vehicle": max(
            0.0, wait_vehicle_seconds / max(departed, 1) - 5.0
        ),
        "mean_queue_vehicles": queue_sum / max(queue_samples, 1),
        "max_queue_vehicles": float(max_queue),
        "completion_rate": min(1.0, arrived / max(departed, 1)),
        "vehicles_arrived": float(arrived),
    }
