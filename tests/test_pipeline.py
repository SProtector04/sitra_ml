import copy
import csv
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

from sitra_ml.cli import _parser, main
from sitra_ml.config import load_config
from sitra_ml.controller import decide_control, train_model
from sitra_ml.database_diagrams import generate_database_diagrams
from sitra_ml.dataset import (
    expected_rows,
    generate_rows,
    normalize_intervals,
    read_csv,
    write_csv,
)
from sitra_ml.simulation import evaluate_dataset
from sitra_ml.reporting import generate_charts
from sitra_ml.storage import (
    fetch_measurements,
    fetch_results,
    store_csv_files,
    store_results,
    verify_database,
)
from sitra_ml.sumo_engine import _route_file


class CliTests(unittest.TestCase):
    def test_todo_defaults_to_sumo_and_starts_streamlit(self):
        args = _parser().parse_args(["todo"])
        self.assertEqual(args.engine, "sumo")
        self.assertFalse(args.no_streamlit)

    def test_todo_can_skip_streamlit_after_analytic_run(self):
        with (
            patch("sitra_ml.cli.generate"),
            patch("sitra_ml.cli._dataset_files", return_value=[]),
            patch("sitra_ml.cli.store_csv_files"),
            patch("sitra_ml.cli.train_models"),
            patch("sitra_ml.cli.simulate") as simulate,
            patch("sitra_ml.cli.report"),
            patch("sitra_ml.cli.launch_streamlit") as launch,
        ):
            result = main(["todo", "--engine", "analitico", "--no-streamlit"])
        self.assertEqual(result, 0)
        self.assertEqual(simulate.call_args.args[2], "analitico")
        launch.assert_not_called()


class DatasetTests(unittest.TestCase):
    def setUp(self):
        self.config = load_config()

    def test_synthetic_volume_and_provenance(self):
        self.assertEqual(expected_rows(self.config), 2688)
        scenario = self.config["scenarios"][0]
        rows = list(generate_rows(self.config, scenario, seed=7))
        self.assertEqual(len(rows), 2688 * 2)
        self.assertEqual(
            {intersection: sum(row["intersection_id"] == intersection for row in rows)
             for intersection in ("BANIC_SUTIABA", "PALI_PROQUINSA")},
            {"BANIC_SUTIABA": 2688, "PALI_PROQUINSA": 2688},
        )
        self.assertTrue(all(row["source"] == "sintetico" for row in rows))

    def test_synthetic_records_use_configured_directional_base_rates(self):
        config = copy.deepcopy(self.config)
        config["traffic"]["noise_stddev"] = 0
        config["traffic"]["peak_hours"] = []
        config["traffic"]["weekend_factor"] = 1
        scenario = {"id": "media", "demand_factor": 1.0}
        rows = list(generate_rows(config, scenario, seed=7))
        for intersection, dominant_axis in (
            ("BANIC_SUTIABA", ("count_north", "count_south")),
            ("PALI_PROQUINSA", ("count_east", "count_west")),
        ):
            row = next(
                row
                for row in rows
                if row["intersection_id"] == intersection
                and row["timestamp"].endswith("T00:00:00")
            )
            dominant = sum(row[column] for column in dominant_axis)
            self.assertGreater(dominant / row["total_count"], 0.85)

    def test_generated_csv_uses_one_record_per_access(self):
        rows = list(generate_rows(self.config, self.config["scenarios"][0], seed=7))
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "measurements.csv"
            self.assertEqual(write_csv(rows[:1], output), 4)
            with output.open(encoding="utf-8", newline="") as file:
                reader = csv.DictReader(file)
                self.assertEqual(
                    reader.fieldnames,
                    [
                        "interseccion_id",
                        "acceso",
                        "fecha_hora",
                        "intervalo_min",
                        "vehiculos",
                        "origen_dato",
                        "escenario",
                        "semilla",
                    ],
                )
                measurements = list(reader)
            self.assertEqual({row["origen_dato"] for row in measurements}, {"sintetico"})
            self.assertEqual({row["intervalo_min"] for row in measurements}, {"3.75"})

    def test_import_of_15_minute_rows_interpolates_to_configured_interval(self):
        source_fields = [
            "interseccion_id",
            "acceso",
            "fecha_hora",
            "intervalo_min",
            "vehiculos",
            "origen_dato",
            "escenario",
            "semilla",
        ]
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "observations.csv"
            with source.open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=source_fields)
                writer.writeheader()
                for access in ("Norte", "Sur", "Este", "Oeste"):
                    writer.writerow(
                        {
                            "interseccion_id": "BANIC_SUTIABA",
                            "acceso": access,
                            "fecha_hora": "2026-09-01T00:00:00",
                            "intervalo_min": "15",
                            "vehiculos": 8,
                            "origen_dato": "real",
                            "escenario": "importado",
                            "semilla": 3,
                        }
                    )
            rows = read_csv(source, interval_seconds=225)
            self.assertEqual(len(rows), 4)
            self.assertEqual(sum(row["count_north"] for row in rows), 8)
            self.assertTrue(
                all(
                    row["source_by_access"]["count_north"] == "interpolado"
                    for row in rows
                )
            )

    def test_interval_normalization_sums_counts_and_converts_timezone(self):
        rows = []
        for timestamp, count in (
            ("2026-01-01T00:00:00+00:00", 2),
            ("2026-01-01T00:07:30+00:00", 8),
        ):
            row = {
                "timestamp": timestamp,
                "intersection_id": "X",
                "scenario_id": "importado",
                "source": "real",
                "count_north": count,
                "count_south": 0,
                "count_east": 0,
                "count_west": 0,
            }
            rows.append(row)
        result = normalize_intervals(rows, 225)
        self.assertEqual(len(result), 3)
        self.assertEqual(result[0]["count_north"], 2)
        self.assertEqual(result[0]["source"], "real")
        self.assertEqual(result[1]["count_north"], 5)
        self.assertEqual(result[1]["source"], "interpolado")
        self.assertEqual(result[2]["count_north"], 8)


class ControlTests(unittest.TestCase):
    def test_ridge_predicts_access_demand(self):
        config = load_config()
        rows = list(generate_rows(config, config["scenarios"][0], seed=2))
        series = [
            row for row in rows if row["intersection_id"] == "BANIC_SUTIABA"
        ][:300]
        model = train_model(series, "ridge", config)
        prediction = model.predict(series[-1])
        self.assertEqual(model.algorithm, "ridge")
        self.assertEqual(set(prediction), {
            "count_north",
            "count_south",
            "count_east",
            "count_west",
        })
        self.assertTrue(all(value >= 0 for value in prediction.values()))

    def test_decision_tree_classifies_low_medium_high_demand(self):
        config = load_config()
        config["ml"]["decision_tree_max_depth"] = 4
        rows = list(generate_rows(config, config["scenarios"][1], seed=5))
        series = [
            row for row in rows if row["intersection_id"] == "PALI_PROQUINSA"
        ][:500]
        model = train_model(series, "decision_tree", config)
        prediction = model.predict(series[-1])
        categories = model.classify(series[-1])
        self.assertEqual(model.algorithm, "decision_tree")
        self.assertTrue(set(categories.values()).issubset({"baja", "media", "alta"}))
        for column, value in prediction.items():
            self.assertIn(value, model.class_values[column])
            self.assertEqual(len(model.thresholds[column]), 2)

    def test_decision_tree_handles_constant_demand_series(self):
        config = load_config()
        rows = list(generate_rows(config, config["scenarios"][0], seed=2))
        series = [
            row for row in rows if row["intersection_id"] == "BANIC_SUTIABA"
        ][:30]
        for row in series:
            for column in ("count_north", "count_south", "count_east", "count_west"):
                row[column] = 5
        model = train_model(series, "decision_tree", config)
        self.assertEqual(set(model.classify(series[-1]).values()), {"media"})
        self.assertEqual(set(model.predict(series[-1]).values()), {5.0})

    def test_decision_respects_green_bounds(self):
        config = load_config()
        decision = decide_control(
            {"count_north": 500, "count_south": 500, "count_east": 0, "count_west": 0},
            config,
        )
        self.assertEqual(decision["phase"], "N-S")
        self.assertGreaterEqual(
            decision["green_seconds"], config["controller"]["min_green_seconds"]
        )
        self.assertLessEqual(
            decision["green_seconds"], config["controller"]["max_green_seconds"]
        )
        self.assertEqual(decision["yellow_seconds"], 3)

    def test_small_analytic_evaluation_returns_paired_policies(self):
        config = copy.deepcopy(load_config())
        config["intersections"] = config["intersections"][:1]
        config["scenarios"] = config["scenarios"][:1]
        config["project"]["days"] = 1
        config["simulation"]["seeds"] = [19]
        rows = list(generate_rows(config, config["scenarios"][0], seed=2))
        result = evaluate_dataset(rows, config, engine="analitico")
        self.assertEqual({row["controller"] for row in result}, {"fijo", "adaptativo"})
        self.assertEqual({row["model_algorithm"] for row in result}, {"ridge"})
        self.assertTrue(all(row["engine"] == "analitico" for row in result))
        self.assertTrue(all(0 <= row["completion_rate"] <= 1 for row in result))

    def test_sumo_route_file_is_departure_sorted(self):
        row = {
            "count_north": 4,
            "count_south": 3,
            "count_east": 2,
            "count_west": 1,
        }
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "demand.rou.xml"
            _route_file([row, row], "BANIC_SUTIABA", 11, 225, destination)
            vehicles = ElementTree.parse(destination).getroot().findall("vehicle")
            departures = [float(vehicle.get("depart")) for vehicle in vehicles]
            self.assertEqual(len(departures), 20)
            self.assertEqual(departures, sorted(departures))


class StorageTests(unittest.TestCase):
    def test_database_visualization_exports_schema_and_data_charts(self):
        config = load_config()
        with tempfile.TemporaryDirectory() as temporary:
            config["paths"]["database"] = str(Path(temporary) / "sitra.sqlite")
            source = Path(temporary) / "counts.csv"
            row = {
                "timestamp": "2026-09-01T00:00:00",
                "intersection_id": "BANIC_SUTIABA",
                "intersection_name": "BANIC - Sutiaba",
                "scenario_id": "baja",
                "count_north": 1,
                "count_south": 2,
                "count_east": 3,
                "count_west": 4,
                "total_count": 10,
                "source": "sintetico",
                "seed": 8,
            }
            write_csv([row], source)
            store_csv_files(config, [source])
            store_results(
                config,
                [
                    {
                        "scenario_id": "baja",
                        "intersection_id": "BANIC_SUTIABA",
                        "controller": controller,
                        "engine": "analitico",
                        "model_algorithm": "ridge",
                        "seed": 11,
                        "evaluation_records": 1,
                        "wait_seconds_per_vehicle": wait,
                        "delay_seconds_per_vehicle": 1.0,
                        "mean_queue_vehicles": 2.0,
                        "max_queue_vehicles": 3.0,
                        "completion_rate": 1.0,
                        "vehicles_arrived": 10.0,
                    }
                    for controller, wait in (("fijo", 10.0), ("adaptativo", 8.0))
                ],
            )
            output_dir = Path(temporary) / "diagrams"
            outputs = generate_database_diagrams(config, output_dir)
            names = {path.name for path in outputs}
            self.assertTrue(
                {
                    "modelo_entidad_relacion.png",
                    "modelo_entidad_relacion.svg",
                    "relaciones_tablas.png",
                    "relaciones_tablas.svg",
                    "registros_por_tabla.png",
                    "mediciones_por_origen.png",
                    "mediciones_por_escenario.png",
                    "metricas_experimentos.png",
                }.issubset(names)
            )
            self.assertTrue(all(path.stat().st_size > 0 for path in outputs))

    def test_sqlite_dataset_and_results_roundtrip(self):
        config = load_config()
        with tempfile.TemporaryDirectory() as temporary:
            config["paths"]["database"] = str(Path(temporary) / "sitra.sqlite")
            source = Path(temporary) / "counts.csv"
            row = {
                "timestamp": "2026-09-01T00:00:00",
                "intersection_id": "BANIC_SUTIABA",
                "intersection_name": "BANIC - Sutiaba",
                "scenario_id": "baja",
                "count_north": 1,
                "count_south": 2,
                "count_east": 3,
                "count_west": 4,
                "total_count": 10,
                "source": "sintetico",
                "seed": 8,
            }
            write_csv([row], source)
            self.assertEqual(store_csv_files(config, [source]), 4)
            results = [
                {
                    "scenario_id": "baja",
                    "intersection_id": "BANIC_SUTIABA",
                    "controller": "fijo",
                    "engine": "analitico",
                    "model_algorithm": "ridge",
                    "seed": 11,
                    "evaluation_records": 1,
                    "wait_seconds_per_vehicle": 1.0,
                    "delay_seconds_per_vehicle": 0.0,
                    "mean_queue_vehicles": 2.0,
                    "max_queue_vehicles": 3.0,
                    "completion_rate": 1.0,
                    "vehicles_arrived": 10.0,
                }
            ]
            store_results(config, results)
            stored = fetch_results(config)
            self.assertEqual(len(stored), 1)
            self.assertEqual(stored[0]["engine"], "analitico")
            self.assertEqual(stored[0]["controller"], "fijo")
            connection = sqlite3.connect(config["paths"]["database"])
            measurements = connection.execute(
                "SELECT acceso,vehiculos,origen_dato,escenario FROM traffic_measurement ORDER BY acceso"
            ).fetchall()
            connection.close()
            self.assertEqual(len(measurements), 4)
            self.assertEqual({row[2] for row in measurements}, {"sintetico"})
            self.assertEqual({row[3] for row in measurements}, {"baja"})
            dialect, counts = verify_database(config)
            self.assertEqual(dialect, "sqlite")
            self.assertEqual(counts["traffic_measurement"], 4)
            measurements_view = fetch_measurements(
                config, "BANIC_SUTIABA", "baja"
            )
            self.assertEqual(len(measurements_view), 4)
            self.assertEqual(
                {row["origen_dato"] for row in measurements_view}, {"sintetico"}
            )
            store_results(config, results)
            self.assertEqual(len(fetch_results(config)), 1)
            alternate = {
                **results[0],
                "engine": "sumo",
                "model_algorithm": "decision_tree",
                "wait_seconds_per_vehicle": 9.0,
            }
            store_results(config, [alternate])
            latest = fetch_results(config)
            self.assertEqual({row["engine"] for row in latest}, {"sumo"})
            self.assertEqual({row["model_algorithm"] for row in latest}, {"decision_tree"})
            self.assertEqual(latest[0]["wait_seconds_per_vehicle"], 9.0)
            store_results(config, results)
            latest_ridge = fetch_results(config)
            self.assertEqual({row["model_algorithm"] for row in latest_ridge}, {"ridge"})
            all_runs = fetch_results(config, latest_only=False)
            self.assertEqual(
                {(row["engine"], row["model_algorithm"]) for row in all_runs},
                {("analitico", "ridge"), ("sumo", "decision_tree")},
            )

    def test_graph_export_creates_png_and_pdf_from_result_rows(self):
        config = load_config()
        rows = [
            {
                "scenario_id": "baja",
                "intersection_id": "BANIC_SUTIABA",
                "controller": "fijo",
                "engine": "analitico",
                "model_algorithm": "ridge",
                "wait_seconds_per_vehicle": 10.0,
                "delay_seconds_per_vehicle": 5.0,
                "mean_queue_vehicles": 3.0,
                "completion_rate": 1.0,
            },
            {
                "scenario_id": "baja",
                "intersection_id": "BANIC_SUTIABA",
                "controller": "adaptativo",
                "engine": "analitico",
                "model_algorithm": "ridge",
                "wait_seconds_per_vehicle": 8.0,
                "delay_seconds_per_vehicle": 3.0,
                "mean_queue_vehicles": 2.0,
                "completion_rate": 1.0,
            },
        ]
        with tempfile.TemporaryDirectory() as temporary:
            outputs = generate_charts(rows, temporary)
            self.assertEqual(
                {path.name for path in outputs},
                {
                    "comparacion_espera.png",
                    "comparacion_demora.png",
                    "comparacion_colas.png",
                    "informe_resultados.pdf",
                },
            )
            self.assertTrue(all(path.stat().st_size > 0 for path in outputs))

    @unittest.skipUnless(
        os.environ.get("SITRA_DATABASE_URL"),
        "Define SITRA_DATABASE_URL para ejecutar la prueba de integración PostgreSQL.",
    )
    def test_postgresql_schema_connectivity_and_queries(self):
        config = load_config()
        dialect, counts = verify_database(config)
        self.assertEqual(dialect, "postgres")
        self.assertIn("traffic_measurement", counts)


if __name__ == "__main__":
    unittest.main()
