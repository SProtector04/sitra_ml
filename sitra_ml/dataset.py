import csv
import math
import random
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable


ACCESS_KEYS = ("Norte", "Sur", "Este", "Oeste")
ACCESS_COLUMNS = ("count_north", "count_south", "count_east", "count_west")
ACCESS_BY_COLUMN = dict(zip(ACCESS_COLUMNS, ACCESS_KEYS))
COLUMN_BY_ACCESS = {value.casefold(): key for key, value in ACCESS_BY_COLUMN.items()}
COLUMN_BY_ACCESS.update(
    {
        "n": "count_north",
        "s": "count_south",
        "e": "count_east",
        "w": "count_west",
        "norte (n)": "count_north",
        "sur (s)": "count_south",
        "este (e)": "count_east",
        "oeste (w)": "count_west",
        "north": "count_north",
        "south": "count_south",
        "east": "count_east",
        "west": "count_west",
    }
)
CSV_FIELDS = (
    "interseccion_id",
    "acceso",
    "fecha_hora",
    "intervalo_min",
    "vehiculos",
    "origen_dato",
    "escenario",
    "semilla",
)
ORIGINS = {"real", "sintetico", "interpolado"}


def expected_rows(config: dict[str, Any]) -> int:
    project = config["project"]
    seconds = int(project["days"]) * 86400
    interval = int(project["interval_seconds"])
    if seconds % interval:
        raise ValueError("El intervalo no divide exactamente la duración configurada.")
    return seconds // interval


def _origin(row: dict[str, Any], column: str) -> str:
    sources = row.get("source_by_access", {})
    source = sources.get(column, row.get("source", "sintetico"))
    if source.startswith("interpolado"):
        return "interpolado"
    if source in ORIGINS:
        return source
    if source == "importado":
        return "real"
    raise ValueError(f"Procedencia no admitida: {source}")


def generate_rows(
    config: dict[str, Any],
    scenario: dict[str, Any],
    seed: int | None = None,
    intersection_id: str | None = None,
    origin: str = "sintetico",
) -> Iterable[dict[str, Any]]:
    if origin not in ORIGINS:
        raise ValueError(f"Procedencia no admitida: {origin}")
    project = config["project"]
    traffic = config["traffic"]
    start = datetime.fromisoformat(project["start_datetime"])
    step = timedelta(seconds=int(project["interval_seconds"]))
    count = expected_rows(config)
    actual_seed = int(project["random_seed"] if seed is None else seed)
    rng = random.Random(actual_seed)
    intersections = config["intersections"]
    if intersection_id:
        intersections = [item for item in intersections if item["id"] == intersection_id]
        if not intersections:
            raise ValueError(f"Intersección desconocida: {intersection_id}")
    for intersection in intersections:
        base_rates = intersection["base_vehicles_per_hour"]
        for index in range(count):
            timestamp = start + step * index
            hour = timestamp.hour + timestamp.minute / 60
            weekday_factor = (
                float(traffic["weekend_factor"]) if timestamp.weekday() >= 5 else 1.0
            )
            peak_factor = (
                float(traffic["peak_factor"])
                if timestamp.hour in traffic["peak_hours"]
                else 1.0
            )
            daily_wave = 0.78 + 0.22 * math.sin((hour - 5) * math.pi / 12) ** 2
            common_factor = (
                float(scenario["demand_factor"])
                * weekday_factor
                * peak_factor
                * daily_wave
            )
            counts = {}
            for access, column in zip(ACCESS_KEYS, ACCESS_COLUMNS):
                expected = (
                    float(base_rates[access])
                    * step.total_seconds()
                    / 3600
                    * common_factor
                )
                counts[column] = max(
                    0,
                    round(
                        expected
                        * max(0.1, rng.gauss(1.0, float(traffic["noise_stddev"])))
                    ),
                )
            yield {
                "timestamp": timestamp.isoformat(timespec="seconds"),
                "intersection_id": intersection["id"],
                "intersection_name": intersection["name"],
                "scenario_id": scenario["id"],
                "interval_minutes": step.total_seconds() / 60,
                **counts,
                "total_count": sum(counts.values()),
                "source": origin,
                "source_by_access": {column: origin for column in ACCESS_COLUMNS},
                "seed": actual_seed,
            }


def write_csv(rows: Iterable[dict[str, Any]], path: str | Path) -> int:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with destination.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            for column, access in ACCESS_BY_COLUMN.items():
                origin = _origin(row, column)
                writer.writerow(
                    {
                        "interseccion_id": row["intersection_id"],
                        "acceso": access,
                        "fecha_hora": row["timestamp"],
                        "intervalo_min": row.get("interval_minutes", 0) or "",
                        "vehiculos": int(row[column]),
                        "origen_dato": origin,
                        "escenario": row["scenario_id"],
                        "semilla": int(row.get("seed", 0)),
                    }
                )
                count += 1
    return count


def _parse_wide(
    reader: csv.DictReader, path: Path, target_interval_seconds: int
) -> list[dict[str, Any]]:
    required = {"timestamp", "intersection_id", *ACCESS_COLUMNS}
    missing = required.difference(reader.fieldnames or ())
    if missing:
        raise ValueError(f"Faltan columnas requeridas en {path}: {sorted(missing)}")
    rows = []
    for line, raw in enumerate(reader, start=2):
        try:
            datetime.fromisoformat(raw["timestamp"])
            counts = [int(raw[column]) for column in ACCESS_COLUMNS]
        except (TypeError, ValueError) as error:
            raise ValueError(f"Registro inválido en {path}:{line}: {error}") from error
        if any(value < 0 for value in counts):
            raise ValueError(f"Conteo negativo en {path}:{line}")
        source = raw.get("source") or "real"
        origin = "sintetico" if source in {"sintetico", "synthetic"} else "real"
        if source.startswith("interpolado"):
            origin = "interpolado"
        rows.append(
            {
                "timestamp": raw["timestamp"],
                "intersection_id": raw["intersection_id"],
                "intersection_name": raw.get("intersection_name") or raw["intersection_id"],
                "scenario_id": raw.get("scenario_id") or "importado",
                "interval_minutes": float(
                    raw.get("interval_min") or target_interval_seconds / 60
                ),
                **dict(zip(ACCESS_COLUMNS, counts)),
                "source": origin,
                "source_by_access": {column: origin for column in ACCESS_COLUMNS},
                "seed": int(raw.get("seed") or 0),
            }
        )
    return rows


def _parse_long(
    reader: csv.DictReader,
    path: Path,
    target_interval_seconds: int,
    interpolate_missing: bool,
) -> list[dict[str, Any]]:
    required = {
        "interseccion_id",
        "acceso",
        "fecha_hora",
        "vehiculos",
        "origen_dato",
        "escenario",
    }
    missing = required.difference(reader.fieldnames or ())
    if missing:
        raise ValueError(f"Faltan columnas requeridas en {path}: {sorted(missing)}")
    counts: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for line, raw in enumerate(reader, start=2):
        try:
            timestamp = datetime.fromisoformat(raw["fecha_hora"])
            vehicles = int(raw["vehiculos"])
            interval_seconds = round(float(raw.get("intervalo_min") or 0) * 60)
        except (TypeError, ValueError) as error:
            raise ValueError(f"Registro inválido en {path}:{line}: {error}") from error
        if vehicles < 0:
            raise ValueError(f"Conteo negativo en {path}:{line}")
        if timestamp.tzinfo is not None:
            timestamp = timestamp.astimezone(timezone.utc).replace(tzinfo=None)
        origin = (raw["origen_dato"] or "real").casefold()
        if origin not in ORIGINS:
            raise ValueError(f"Procedencia no admitida en {path}:{line}: {origin}")
        access_key = COLUMN_BY_ACCESS.get(raw["acceso"].strip().casefold())
        if access_key is None:
            raise ValueError(f"Acceso no reconocido en {path}:{line}: {raw['acceso']}")
        if interval_seconds > target_interval_seconds:
            parts = math.ceil(interval_seconds / target_interval_seconds)
            for part in range(parts):
                part_timestamp = timestamp + timedelta(seconds=target_interval_seconds * part)
                fraction = min(
                    1.0,
                    max(
                        0.0,
                        (part_timestamp - timestamp).total_seconds()
                        / max(interval_seconds, 1),
                    ),
                )
                key = (
                    raw["interseccion_id"],
                    raw["escenario"] or "importado",
                    access_key,
                    (part_timestamp.isoformat(timespec="seconds")),
                )
                record = counts.setdefault(
                    key,
                    {"vehicles": 0.0, "origin": "interpolado", "seed": int(raw.get("semilla") or 0)},
                )
                record["vehicles"] += vehicles / parts
                record["origin"] = "interpolado"
        else:
            epoch = datetime(1970, 1, 1)
            if timestamp.tzinfo is not None:
                timestamp = timestamp.astimezone(timezone.utc).replace(tzinfo=None)
            seconds = int((timestamp - epoch).total_seconds())
            bucket = epoch + timedelta(
                seconds=(seconds // target_interval_seconds) * target_interval_seconds
            )
            key = (
                raw["interseccion_id"],
                raw["escenario"] or "importado",
                access_key,
                bucket.isoformat(timespec="seconds"),
            )
            record = counts.setdefault(
                key, {"vehicles": 0.0, "origin": origin, "seed": int(raw.get("semilla") or 0)}
            )
            record["vehicles"] += vehicles
            if record["origin"] != origin:
                record["origin"] = "interpolado"

    by_series: dict[tuple[str, str, str], list[tuple[datetime, dict[str, Any]]]] = defaultdict(list)
    for (intersection, scenario, access, timestamp), record in counts.items():
        by_series[(intersection, scenario, access)].append(
            (datetime.fromisoformat(timestamp), record)
        )
    if interpolate_missing:
        for (intersection, scenario, access), items in by_series.items():
            items.sort(key=lambda item: item[0])
            for current_index, (start, current) in enumerate(items[:-1]):
                end, following = items[current_index + 1]
                gap_count = int((end - start).total_seconds()) // target_interval_seconds
                for offset in range(1, gap_count):
                    timestamp = start + timedelta(seconds=target_interval_seconds * offset)
                    fraction = offset / gap_count
                    counts[
                        (
                            intersection,
                            scenario,
                            access,
                            timestamp.isoformat(timespec="seconds"),
                        )
                    ] = {
                        "vehicles": current["vehicles"]
                        + (following["vehicles"] - current["vehicles"]) * fraction,
                        "origin": "interpolado",
                        "seed": current["seed"],
                    }

    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    for (intersection, scenario, access, timestamp), value in counts.items():
        row = rows.setdefault(
            (intersection, scenario, timestamp),
            {
                "timestamp": timestamp,
                "intersection_id": intersection,
                "intersection_name": intersection,
                "scenario_id": scenario,
                "interval_minutes": target_interval_seconds / 60,
                **{column: 0 for column in ACCESS_COLUMNS},
                "source_by_access": {},
                "seed": value["seed"],
            },
        )
        row[access] = round(value["vehicles"])
        row["source_by_access"][access] = value["origin"]
    result = list(rows.values())
    for row in result:
        row["source"] = (
            next(iter(set(row["source_by_access"].values())))
            if len(set(row["source_by_access"].values())) == 1
            else "mixto"
        )
        for column in ACCESS_COLUMNS:
            row["source_by_access"].setdefault(column, "interpolado")
        row["total_count"] = sum(row[column] for column in ACCESS_COLUMNS)
    return sorted(result, key=lambda row: (row["intersection_id"], row["timestamp"]))


def read_csv(
    path: str | Path,
    interval_seconds: int = 225,
    interpolate_missing: bool = True,
) -> list[dict[str, Any]]:
    source = Path(path)
    with source.open("r", newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        fields = set(reader.fieldnames or ())
        if {"interseccion_id", "acceso", "fecha_hora", "vehiculos"}.issubset(fields):
            return _parse_long(
                reader, source, interval_seconds, interpolate_missing
            )
        rows = _parse_wide(reader, source, interval_seconds)
        if interpolate_missing:
            return normalize_intervals(rows, interval_seconds)
        return rows


def normalize_intervals(
    rows: list[dict[str, Any]], interval_seconds: int = 225
) -> list[dict[str, Any]]:
    """Interpolate missing rows while retaining per-access data provenance."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[(str(row["intersection_id"]), str(row.get("scenario_id", "importado")))].append(row)
    normalized = []
    for items in groups.values():
        items.sort(key=lambda row: row["timestamp"])
        indexed: dict[str, dict[str, Any]] = {}
        for row in items:
            timestamp = datetime.fromisoformat(str(row["timestamp"]))
            if timestamp.tzinfo:
                timestamp = timestamp.astimezone(timezone.utc).replace(tzinfo=None)
            epoch = datetime(1970, 1, 1)
            seconds = int((timestamp - epoch).total_seconds())
            bucket = epoch + timedelta(seconds=(seconds // interval_seconds) * interval_seconds)
            key = bucket.isoformat(timespec="seconds")
            current = indexed.setdefault(
                key,
                {
                    **row,
                    "timestamp": key,
                    **{column: 0 for column in ACCESS_COLUMNS},
                    "source_by_access": {},
                },
            )
            for column in ACCESS_COLUMNS:
                current[column] += int(row[column])
                current["source_by_access"][column] = _origin(row, column)
        timestamps = sorted(indexed)
        for timestamp_index, timestamp_text in enumerate(timestamps):
            current = indexed[timestamp_text]
            normalized.append(current)
            if timestamp_index == len(timestamps) - 1:
                continue
            following = indexed[timestamps[timestamp_index + 1]]
            start = datetime.fromisoformat(timestamp_text)
            end = datetime.fromisoformat(following["timestamp"])
            gaps = int((end - start).total_seconds()) // interval_seconds
            for offset in range(1, gaps):
                fraction = offset / gaps
                interpolated = {
                    **current,
                    "timestamp": (start + timedelta(seconds=interval_seconds * offset)).isoformat(
                        timespec="seconds"
                    ),
                    "source": "interpolado",
                    "source_by_access": {column: "interpolado" for column in ACCESS_COLUMNS},
                }
                for column in ACCESS_COLUMNS:
                    interpolated[column] = round(
                        int(current[column])
                        + (int(following[column]) - int(current[column])) * fraction
                    )
                interpolated["total_count"] = sum(
                    interpolated[column] for column in ACCESS_COLUMNS
                )
                normalized.append(interpolated)
        for row in normalized:
            if row["intersection_id"] == items[0]["intersection_id"]:
                row["total_count"] = sum(row[column] for column in ACCESS_COLUMNS)
    return sorted(
        normalized, key=lambda row: (row["intersection_id"], row["scenario_id"], row["timestamp"])
    )
