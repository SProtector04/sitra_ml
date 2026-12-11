import csv
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from .controller import decide_control, train_model
from .dataset import ACCESS_COLUMNS


def _run_policy(
    rows: list[dict[str, Any]],
    policy: str,
    model: Any,
    config: dict[str, Any],
    seed: int,
) -> dict[str, float]:
    rng = random.Random(seed)
    controller = config["controller"]
    saturation = float(controller["saturation_flow_vehicles_per_hour"]) / 3600
    interval = int(config["project"]["interval_seconds"])
    queues = {column: 0.0 for column in ACCESS_COLUMNS}
    total_wait = 0.0
    total_arrivals = 0.0
    total_served = 0.0
    queue_sum = 0.0
    maximum_queue = 0.0
    fixed_cycle = int(controller["fixed_cycle_seconds"])
    clearance = int(controller["yellow_seconds"]) + int(controller["all_red_seconds"])
    intersection = next(
        item
        for item in config["intersections"]
        if item["id"] == rows[0]["intersection_id"]
    )
    fixed_ns_share = (
        int(intersection["fixed_green_seconds"]["N-S"]) / max(fixed_cycle, 1)
    )

    for index, row in enumerate(rows):
        arrivals = {
            column: max(0.0, float(row[column]) * rng.uniform(0.97, 1.03))
            for column in ACCESS_COLUMNS
        }
        total_arrivals += sum(arrivals.values())
        if policy == "adaptativo":
            forecast = model.predict(row)
            decision = decide_control(forecast, config)
            east_west_green = (
                int(controller["min_green_seconds"])
                + int(controller["max_green_seconds"])
                - decision["green_seconds"]
            )
            cycle = (
                decision["green_seconds"]
                + east_west_green
                + 2 * clearance
            )
            ns_share = decision["green_seconds"] / cycle
        else:
            ns_share = fixed_ns_share
        group_shares = {
            "count_north": ns_share,
            "count_south": ns_share,
            "count_east": 1 - ns_share,
            "count_west": 1 - ns_share,
        }
        for column in ACCESS_COLUMNS:
            before = queues[column]
            queues[column] += arrivals[column]
            capacity = saturation * interval * group_shares[column]
            served = min(queues[column], capacity)
            queues[column] -= served
            total_served += served
            total_wait += (before + queues[column]) * 0.5 * interval
        current_queue = sum(queues.values())
        queue_sum += current_queue
        maximum_queue = max(maximum_queue, current_queue)

    mean_wait = total_wait / max(total_arrivals, 1.0)
    return {
        "wait_seconds_per_vehicle": mean_wait,
        "delay_seconds_per_vehicle": max(0.0, mean_wait - 5.0),
        "mean_queue_vehicles": queue_sum / max(len(rows), 1),
        "max_queue_vehicles": maximum_queue,
        "completion_rate": min(1.0, total_served / max(total_arrivals, 1.0)),
        "vehicles_arrived": total_arrivals,
    }


def evaluate_dataset(
    rows: list[dict[str, Any]],
    config: dict[str, Any],
    engine: str = "analitico",
) -> list[dict[str, Any]]:
    if engine not in {"analitico", "sumo"}:
        raise ValueError(f"Motor de simulación no admitido: {engine}")
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[(str(row["scenario_id"]), str(row["intersection_id"]))].append(row)
    results = []
    train_fraction = float(config["project"]["train_fraction"])
    for (scenario_id, intersection_id), series in sorted(grouped.items()):
        series.sort(key=lambda row: row["timestamp"])
        split = int(len(series) * train_fraction)
        if split < 2 or split >= len(series):
            raise ValueError(f"Serie insuficiente para entrenar y evaluar: {intersection_id}")
        algorithm = config.get("ml", {}).get("algorithm", "ridge")
        model = train_model(series[:split], algorithm, config)
        for seed in config["simulation"]["seeds"]:
            for policy in ("fijo", "adaptativo"):
                if engine == "sumo":
                    from .sumo_engine import run_sumo

                    metrics = run_sumo(
                        series[split : split + 16],
                        intersection_id,
                        policy,
                        model,
                        config,
                        int(seed),
                    )
                else:
                    metrics = _run_policy(
                        series[split:], policy, model, config, int(seed)
                    )
                evaluation_records = (
                    min(len(series) - split, 16)
                    if engine == "sumo"
                    else len(series) - split
                )
                results.append(
                    {
                        "scenario_id": scenario_id,
                        "intersection_id": intersection_id,
                        "controller": policy,
                        "engine": engine,
                        "model_algorithm": model.algorithm,
                        "seed": int(seed),
                        "evaluation_records": evaluation_records,
                        **metrics,
                    }
                )
    return results


def write_results(results: list[dict[str, Any]], path: str | Path) -> None:
    if not results:
        raise ValueError("No hay resultados para exportar.")
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(results[0]))
        writer.writeheader()
        writer.writerows(results)
