import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from .dataset import ACCESS_COLUMNS, ACCESS_BY_COLUMN, ORIGINS, read_csv


_SQLITE_SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS intersection (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, location TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS access (
    id TEXT PRIMARY KEY, intersection_id TEXT NOT NULL REFERENCES intersection(id),
    name TEXT NOT NULL, UNIQUE(intersection_id, name)
);
CREATE TABLE IF NOT EXISTS scenario (
    id TEXT PRIMARY KEY, demand_factor REAL NOT NULL, description TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS signal_phase (
    id TEXT PRIMARY KEY, intersection_id TEXT NOT NULL REFERENCES intersection(id),
    name TEXT NOT NULL, min_green_seconds INTEGER NOT NULL,
    max_green_seconds INTEGER NOT NULL, yellow_seconds INTEGER NOT NULL,
    all_red_seconds INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS system_configuration (
    config_key TEXT PRIMARY KEY, config_value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS traffic_measurement (
    measurement_id INTEGER PRIMARY KEY AUTOINCREMENT,
    interseccion_id TEXT NOT NULL REFERENCES intersection(id),
    acceso TEXT NOT NULL,
    fecha_hora TEXT NOT NULL,
    intervalo_min REAL NOT NULL CHECK(intervalo_min > 0),
    vehiculos INTEGER NOT NULL CHECK(vehiculos >= 0),
    origen_dato TEXT NOT NULL CHECK(origen_dato IN ('real','sintetico','interpolado')),
    escenario TEXT NOT NULL REFERENCES scenario(id),
    semilla INTEGER NOT NULL DEFAULT 0,
    UNIQUE(interseccion_id, acceso, fecha_hora, escenario, origen_dato, semilla)
);
CREATE TABLE IF NOT EXISTS controller (
    id TEXT PRIMARY KEY, description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS experiment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scenario_id TEXT NOT NULL REFERENCES scenario(id),
    intersection_id TEXT NOT NULL REFERENCES intersection(id),
    controller_id TEXT NOT NULL REFERENCES controller(id),
    engine TEXT NOT NULL DEFAULT 'analitico',
    model_algorithm TEXT NOT NULL DEFAULT 'ridge',
    seed INTEGER NOT NULL,
    evaluation_records INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS result (
    experiment_id INTEGER PRIMARY KEY REFERENCES experiment(id),
    wait_seconds_per_vehicle REAL NOT NULL,
    delay_seconds_per_vehicle REAL NOT NULL,
    mean_queue_vehicles REAL NOT NULL,
    max_queue_vehicles REAL NOT NULL,
    completion_rate REAL NOT NULL,
    vehicles_arrived REAL NOT NULL
);
"""


def _connect(config: dict[str, Any]):
    dsn = os.environ.get("SITRA_DATABASE_URL", "").strip()
    if dsn:
        if not dsn.startswith(("postgres://", "postgresql://")):
            raise ValueError("SITRA_DATABASE_URL debe usar el esquema postgresql://.")
        try:
            import psycopg
        except ImportError as error:
            raise RuntimeError(
                "Instala psycopg con `python -m pip install -r requirements.txt`."
            ) from error
        try:
            connection = psycopg.connect(dsn, connect_timeout=5)
        except psycopg.Error as error:
            raise RuntimeError(f"No se pudo conectar a PostgreSQL: {error}") from error
        try:
            schema = Path(__file__).resolve().parents[1] / "database" / "schema.sql"
            for statement in schema.read_text(encoding="utf-8").split(";"):
                if statement.strip():
                    connection.execute(statement)
            connection.execute(
                "ALTER TABLE experiment ADD COLUMN IF NOT EXISTS "
                "model_algorithm TEXT NOT NULL DEFAULT 'ridge'"
            )
            legacy_index = connection.execute(
                "SELECT indexdef FROM pg_indexes WHERE schemaname = current_schema() "
                "AND indexname = 'idx_experiment_run_key'"
            ).fetchone()
            if legacy_index and "model_algorithm" not in legacy_index[0]:
                connection.execute("DROP INDEX idx_experiment_run_key")
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_experiment_run_algorithm_key "
                "ON experiment(scenario_id,intersection_id,controller_id,engine,model_algorithm,seed)"
            )
            connection.commit()
        except Exception:
            connection.rollback()
            connection.close()
            raise
        return connection, "postgres"

    database_path = Path(config["paths"]["database"])
    if not database_path.is_absolute():
        database_path = Path(__file__).resolve().parents[1] / database_path
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path)
    connection.executescript(_SQLITE_SCHEMA)
    columns = {
        row[1] for row in connection.execute("PRAGMA table_info(experiment)")
    }
    if "model_algorithm" not in columns:
        connection.execute(
            "ALTER TABLE experiment ADD COLUMN model_algorithm TEXT NOT NULL DEFAULT 'ridge'"
        )
    legacy_index = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_experiment_run_key'"
    ).fetchone()
    if legacy_index and "model_algorithm" not in legacy_index[0]:
        connection.execute("DROP INDEX idx_experiment_run_key")
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_experiment_run_algorithm_key "
        "ON experiment(scenario_id,intersection_id,controller_id,engine,model_algorithm,seed)"
    )
    return connection, "sqlite"


def _placeholder(dialect: str) -> str:
    return "%s" if dialect == "postgres" else "?"


def _seed_metadata(connection: Any, dialect: str, config: dict[str, Any]) -> None:
    placeholder = _placeholder(dialect)
    for intersection in config["intersections"]:
        connection.execute(
            f"INSERT INTO intersection(id,name,location) VALUES({placeholder},{placeholder},{placeholder}) "
            "ON CONFLICT(id) DO NOTHING",
            (intersection["id"], intersection["name"], ""),
        )
        for access in intersection["accesses"]:
            connection.execute(
                f"INSERT INTO access(id,intersection_id,name) VALUES({placeholder},{placeholder},{placeholder}) "
                "ON CONFLICT(id) DO NOTHING",
                (f"{intersection['id']}:{access}", intersection["id"], access),
            )
        controller = config["controller"]
        for name in ("N-S", "E-W"):
            connection.execute(
                f"INSERT INTO signal_phase(id,intersection_id,name,min_green_seconds,max_green_seconds,yellow_seconds,all_red_seconds) "
                f"VALUES({','.join([placeholder] * 7)}) ON CONFLICT(id) DO NOTHING",
                (
                    f"{intersection['id']}:{name}",
                    intersection["id"],
                    name,
                    controller["min_green_seconds"],
                    controller["max_green_seconds"],
                    controller["yellow_seconds"],
                    controller["all_red_seconds"],
                ),
            )
    for scenario in config["scenarios"]:
        connection.execute(
            f"INSERT INTO scenario(id,demand_factor,description) VALUES({placeholder},{placeholder},{placeholder}) "
            "ON CONFLICT(id) DO NOTHING",
            (scenario["id"], scenario["demand_factor"], f"Escenario {scenario['id']}"),
        )
    for key in (
        "controller",
        "project",
        "simulation",
        "traffic",
        "intersections",
        "scenarios",
        "ml",
    ):
        connection.execute(
            f"INSERT INTO system_configuration(config_key,config_value) VALUES({placeholder},{placeholder}) "
            "ON CONFLICT(config_key) DO UPDATE SET config_value=excluded.config_value",
            (key, json.dumps(config[key], sort_keys=True)),
        )


def store_csv_files(config: dict[str, Any], files: list[Path]) -> int:
    connection, dialect = _connect(config)
    placeholder = _placeholder(dialect)
    inserted = 0
    try:
        _seed_metadata(connection, dialect, config)
        sql = (
            "INSERT INTO traffic_measurement(interseccion_id,acceso,fecha_hora,"
            "intervalo_min,vehiculos,origen_dato,escenario,semilla) "
            f"VALUES({','.join([placeholder] * 8)}) "
            "ON CONFLICT(interseccion_id,acceso,fecha_hora,escenario,origen_dato,semilla) DO NOTHING"
        )
        interval = int(config["project"]["interval_seconds"])
        known_intersections = {item["id"] for item in config["intersections"]}
        known_scenarios = {item["id"] for item in config["scenarios"]}
        measurements = []
        for path in files:
            rows = read_csv(path, interval)
            if not rows:
                raise ValueError(f"No hay registros válidos en {path}.")
            for row in rows:
                timestamp = datetime.fromisoformat(row["timestamp"]).replace(tzinfo=None)
                intersection_id = row["intersection_id"]
                scenario = row["scenario_id"]
                if intersection_id not in known_intersections:
                    connection.execute(
                        f"INSERT INTO intersection(id,name,location) VALUES({placeholder},{placeholder},{placeholder}) "
                        "ON CONFLICT(id) DO NOTHING",
                        (intersection_id, row.get("intersection_name", intersection_id), ""),
                    )
                    for access_name in ACCESS_BY_COLUMN.values():
                        connection.execute(
                            f"INSERT INTO access(id,intersection_id,name) VALUES({placeholder},{placeholder},{placeholder}) "
                            "ON CONFLICT(id) DO NOTHING",
                            (
                                f"{intersection_id}:{access_name}",
                                intersection_id,
                                access_name,
                            ),
                        )
                    known_intersections.add(intersection_id)
                if scenario not in known_scenarios:
                    connection.execute(
                        f"INSERT INTO scenario(id,demand_factor,description) VALUES({placeholder},{placeholder},{placeholder}) "
                        "ON CONFLICT(id) DO NOTHING",
                        (scenario, 1.0, f"Escenario {scenario}"),
                    )
                    known_scenarios.add(scenario)
                for column, access in ACCESS_BY_COLUMN.items():
                    origin = row.get("source_by_access", {}).get(
                        column, row.get("source", "real")
                    )
                    if origin not in ORIGINS:
                        origin = "interpolado" if str(origin).startswith("interpolado") else "real"
                    measurements.append(
                        (
                            intersection_id,
                            access,
                            timestamp.isoformat(timespec="seconds"),
                            interval / 60,
                            int(row[column]),
                            origin,
                            scenario,
                            int(row.get("seed", 0)),
                        )
                    )
        cursor = connection.cursor()
        batch_size = 1000
        for start in range(0, len(measurements), batch_size):
            batch = measurements[start : start + batch_size]
            cursor.executemany(sql, batch)
            inserted += max(0, cursor.rowcount)
        cursor.close()
        connection.commit()
        return inserted
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def store_results(config: dict[str, Any], results: list[dict[str, Any]]) -> None:
    connection, dialect = _connect(config)
    placeholder = _placeholder(dialect)
    try:
        if not results:
            raise ValueError("No hay resultados para almacenar.")
        if len({row["engine"] for row in results}) != 1:
            raise ValueError("Cada lote de resultados debe corresponder a un solo motor.")
        connection.execute(
            f"INSERT INTO system_configuration(config_key,config_value) VALUES({placeholder},{placeholder}) "
            "ON CONFLICT(config_key) DO UPDATE SET config_value=excluded.config_value",
            ("last_engine", results[0]["engine"]),
        )
        connection.execute(
            f"INSERT INTO system_configuration(config_key,config_value) VALUES({placeholder},{placeholder}) "
            "ON CONFLICT(config_key) DO UPDATE SET config_value=excluded.config_value",
            ("last_model_algorithm", results[0]["model_algorithm"]),
        )
        for policy, description in (
            ("fijo", "Control de tiempo fijo (línea base)"),
            ("adaptativo", "Predicción y asignación dinámica con límites de seguridad"),
        ):
            connection.execute(
                f"INSERT INTO controller(id,description) VALUES({placeholder},{placeholder}) "
                "ON CONFLICT(id) DO NOTHING",
                (policy, description),
            )
        insert_experiment = (
            "INSERT INTO experiment(scenario_id,intersection_id,controller_id,engine,model_algorithm,seed,evaluation_records) "
            f"VALUES({','.join([placeholder] * 7)}) "
            f"ON CONFLICT(scenario_id,intersection_id,controller_id,engine,model_algorithm,seed) "
            f"DO UPDATE SET evaluation_records=excluded.evaluation_records RETURNING id"
        )
        insert_result = (
            "INSERT INTO result(experiment_id,wait_seconds_per_vehicle,delay_seconds_per_vehicle,"
            "mean_queue_vehicles,max_queue_vehicles,completion_rate,vehicles_arrived) "
            f"VALUES({','.join([placeholder] * 7)}) "
            "ON CONFLICT(experiment_id) DO UPDATE SET "
            "wait_seconds_per_vehicle=excluded.wait_seconds_per_vehicle,"
            "delay_seconds_per_vehicle=excluded.delay_seconds_per_vehicle,"
            "mean_queue_vehicles=excluded.mean_queue_vehicles,"
            "max_queue_vehicles=excluded.max_queue_vehicles,"
            "completion_rate=excluded.completion_rate,"
            "vehicles_arrived=excluded.vehicles_arrived"
        )
        for row in results:
            cursor = connection.execute(
                insert_experiment,
                (
                    row["scenario_id"],
                    row["intersection_id"],
                    row["controller"],
                    row["engine"],
                    row["model_algorithm"],
                    row["seed"],
                    row["evaluation_records"],
                ),
            )
            experiment_id = cursor.fetchone()[0]
            connection.execute(
                insert_result,
                (
                    experiment_id,
                    row["wait_seconds_per_vehicle"],
                    row["delay_seconds_per_vehicle"],
                    row["mean_queue_vehicles"],
                    row["max_queue_vehicles"],
                    row["completion_rate"],
                    row["vehicles_arrived"],
                ),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def fetch_results(
    config: dict[str, Any], latest_only: bool = True
) -> list[dict[str, Any]]:
    connection, _ = _connect(config)
    query = """
        SELECT e.scenario_id, e.intersection_id, e.controller_id AS controller,
               e.engine, e.model_algorithm, e.seed,
               e.evaluation_records, r.wait_seconds_per_vehicle, r.delay_seconds_per_vehicle,
               r.mean_queue_vehicles, r.max_queue_vehicles, r.completion_rate, r.vehicles_arrived
        FROM experiment e JOIN result r ON r.experiment_id = e.id
    """
    if latest_only:
        query += """
            WHERE e.engine = (
                SELECT config_value FROM system_configuration WHERE config_key = 'last_engine'
            )
            AND e.model_algorithm = (
                SELECT config_value FROM system_configuration
                WHERE config_key = 'last_model_algorithm'
            )
        """
    query += """
        ORDER BY e.scenario_id, e.intersection_id, e.seed, e.controller_id, e.engine, e.model_algorithm
    """
    try:
        cursor = connection.execute(query)
        names = [item[0] for item in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]
    finally:
        connection.close()


def fetch_measurements(
    config: dict[str, Any],
    intersection_id: str | None = None,
    scenario_id: str | None = None,
) -> list[dict[str, Any]]:
    connection, dialect = _connect(config)
    placeholder = _placeholder(dialect)
    filters = []
    parameters = []
    if intersection_id:
        filters.append(f"interseccion_id={placeholder}")
        parameters.append(intersection_id)
    if scenario_id:
        filters.append(f"escenario={placeholder}")
        parameters.append(scenario_id)
    query = (
        "SELECT interseccion_id, acceso, fecha_hora, intervalo_min, vehiculos, "
        "origen_dato, escenario, semilla FROM traffic_measurement"
    )
    if filters:
        query += " WHERE " + " AND ".join(filters)
    query += " ORDER BY interseccion_id, escenario, fecha_hora, acceso"
    try:
        cursor = connection.execute(query, parameters)
        columns = [item[0] for item in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]
    finally:
        connection.close()


def verify_database(config: dict[str, Any]) -> tuple[str, dict[str, int]]:
    connection, dialect = _connect(config)
    try:
        connection.execute("SELECT 1").fetchone()
        counts = {}
        for table in ("intersection", "scenario", "traffic_measurement", "experiment", "result"):
            counts[table] = connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
        return dialect, counts
    finally:
        connection.close()
