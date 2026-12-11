import argparse
import csv
import os
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
from typing import Any

from .config import DEFAULT_CONFIG, ROOT, load_config
from .controller import decide_control, save_model, train_model
from .database_diagrams import generate_database_diagrams
from .dataset import expected_rows, generate_rows, read_csv, write_csv
from .reporting import generate_charts, present_results
from .simulation import evaluate_dataset, write_results
from .storage import fetch_results, store_csv_files, store_results, verify_database


def _path(config: dict[str, Any], category: str, filename: str | None = None) -> Path:
    value = Path(config["paths"][category])
    base = value if value.is_absolute() else ROOT / value
    return base / filename if filename else base


def _generated_files(config: dict[str, Any]) -> list[Path]:
    directory = _path(config, "data", "generados")
    return sorted(directory.glob("conteos_*.csv"))


def _dataset_files(config: dict[str, Any]) -> list[Path]:
    files = _generated_files(config)
    processed = _path(config, "data", "procesados")
    files.extend(sorted(processed.glob("conteos_import*.csv")))
    files.extend(sorted(processed.glob("conteos_interpolar*.csv")))
    return files


def generate(
    config: dict[str, Any],
    selected: str | None = None,
    intersection_id: str | None = None,
    seed: int | None = None,
    interval_seconds: int | None = None,
) -> list[Path]:
    config = deepcopy(config)
    if interval_seconds is not None:
        config["project"]["interval_seconds"] = interval_seconds
        from .config import _validate_config

        _validate_config(config)
    directory = _path(config, "data", "generados")
    outputs = []
    scenarios = config["scenarios"]
    if selected:
        scenarios = [item for item in scenarios if item["id"] == selected]
        if not scenarios:
            raise ValueError(f"Escenario desconocido: {selected}")
    intersections = config["intersections"]
    if intersection_id:
        intersections = [item for item in intersections if item["id"] == intersection_id]
        if not intersections:
            raise ValueError(f"Intersección desconocida: {intersection_id}")
        config["intersections"] = intersections
    expected_periods = expected_rows(config)
    expected_records = expected_periods * sum(
        len(intersection["accesses"]) for intersection in intersections
    )
    for scenario in scenarios:
        suffix = f"_{intersection_id}" if intersection_id else ""
        destination = directory / f"conteos_{scenario['id']}{suffix}.csv"
        count = write_csv(
            generate_rows(config, scenario, seed=seed, intersection_id=intersection_id),
            destination,
        )
        if count != expected_records:
            raise RuntimeError(
                f"Volumen inesperado en {destination}: {count}; "
                f"se esperaban {expected_records} registros por acceso."
            )
        print(
            f"{destination.name}: {count} mediciones (una fila por acceso); "
            f"{expected_periods} intervalos por intersección "
            f"({config['project']['interval_seconds']} s; {scenario['id']})."
        )
        outputs.append(destination)
    return outputs


def import_data(config: dict[str, Any], source: str, mode: str = "importar") -> Path:
    rows = read_csv(
        source,
        int(config["project"]["interval_seconds"]),
        interpolate_missing=mode == "interpolar",
    )
    if not rows:
        raise ValueError("El archivo de entrada no contiene registros.")
    destination = _path(config, "data", "procesados") / f"conteos_{mode}.csv"
    write_csv(rows, destination)
    print(f"{mode.capitalize()}: {len(rows)} intervalos normalizados en {destination}.")
    return destination


def train_models(
    config: dict[str, Any],
    files: list[Path],
    algorithm: str | None = None,
) -> int:
    if not files:
        raise FileNotFoundError("No hay CSV; ejecuta primero el generador o importa datos.")
    algorithm = algorithm or config.get("ml", {}).get("algorithm", "ridge")
    if algorithm not in {"ridge", "decision_tree"}:
        raise ValueError(f"Algoritmo de predicción no admitido: {algorithm}")
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for file in files:
        for row in read_csv(file, int(config["project"]["interval_seconds"])):
            grouped[(row["scenario_id"], row["intersection_id"])].append(row)
    output = _path(config, "models")
    output.mkdir(parents=True, exist_ok=True)
    trained = 0
    fraction = float(config["project"]["train_fraction"])
    for (scenario, intersection), rows in sorted(grouped.items()):
        rows.sort(key=lambda row: row["timestamp"])
        split = int(len(rows) * fraction)
        model = train_model(rows[:split], algorithm, config)
        save_model(
            model,
            str(output / f"modelo_{algorithm}_{scenario}_{intersection}.json"),
        )
        decision = decide_control(model.predict(rows[split - 1]), config)
        print(
            f"{scenario}/{intersection}: fase {decision['phase']}, "
            f"verde {decision['green_seconds']} s."
        )
        trained += 1
    print(f"Modelos {algorithm} entrenados y guardados: {trained} en {output}.")
    return trained


def simulate(
    config: dict[str, Any],
    files: list[Path],
    engine: str = "auto",
    algorithm: str | None = None,
) -> list[dict[str, Any]]:
    if not files:
        raise FileNotFoundError("No hay datos generados para evaluar.")
    config = deepcopy(config)
    if algorithm:
        config["ml"]["algorithm"] = algorithm
        from .config import _validate_config

        _validate_config(config)
    rows = []
    for file in files:
        rows.extend(read_csv(file, int(config["project"]["interval_seconds"])))
    if engine == "auto":
        from .sumo_engine import _get_traci, _sumo_binary

        try:
            _get_traci()
            _sumo_binary()
            supported = {"BANIC_SUTIABA", "PALI_PROQUINSA"}
            intersection_ids = {row["intersection_id"] for row in rows}
            if intersection_ids.issubset(supported):
                engine = "sumo"
            else:
                print(
                    "La red SUMO de ejemplo no incluye todas las intersecciones "
                    "importadas; se usará el motor analítico local."
                )
                engine = "analitico"
        except RuntimeError as error:
            print(f"{error} Se usará el motor analítico local.")
            engine = "analitico"
    results = evaluate_dataset(rows, config, engine)
    report_path = _path(config, "reports", "evaluacion.csv")
    write_results(results, report_path)
    store_csv_files(config, files)
    store_results(config, results)
    print(
        f"Evaluaciones guardadas: {len(results)} (motor {engine}; control fijo y adaptativo; "
        f"semillas {config['simulation']['seeds']}) en {report_path}."
    )
    return results


def report(config: dict[str, Any]) -> None:
    results = fetch_results(config)
    if not results:
        csv_path = _path(config, "reports", "evaluacion.csv")
        if csv_path.exists():
            with csv_path.open("r", newline="", encoding="utf-8-sig") as file:
                results = list(csv.DictReader(file))
    present_results(results, _path(config, "reports"))


def graph_results(
    config: dict[str, Any],
    engine: str | None = None,
    algorithm: str | None = None,
) -> list[Path]:
    results = (
        fetch_results(config, latest_only=False)
        if engine or algorithm
        else fetch_results(config)
    )
    if engine:
        results = [row for row in results if row["engine"] == engine]
    if algorithm:
        results = [
            row for row in results if row["model_algorithm"] == algorithm
        ]
    outputs = generate_charts(results, _path(config, "reports"))
    print("Gráficas e informe generados desde los resultados guardados:")
    for path in outputs:
        print(f"  {path}")
    return outputs


def graph_database(config: dict[str, Any]) -> list[Path]:
    output_dir = _path(config, "reports", "modelo_bd")
    outputs = generate_database_diagrams(config, output_dir)
    print("Diagramas de la base generados:")
    for path in outputs:
        print(f"  {path}")
    return outputs


def launch_streamlit(config: dict[str, Any]) -> str:
    reports = _path(config, "reports")
    reports.mkdir(parents=True, exist_ok=True)
    log_path = reports / "streamlit.log"
    pid_path = reports / "streamlit.pid"
    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 8501))
    except OSError as error:
        raise RuntimeError(
            "El puerto 8501 ya está ocupado. Cierra el otro servidor Streamlit "
            "o libera ese puerto antes de ejecutar todo."
        ) from error

    command = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(ROOT / "streamlit_app.py"),
        "--server.address",
        "127.0.0.1",
        "--server.port",
        "8501",
        "--server.headless",
        "false",
    ]
    creation_flags = 0
    process_options: dict[str, Any] = {}
    if os.name == "nt":
        creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        process_options["start_new_session"] = True

    with log_path.open("a", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            creationflags=creation_flags,
            **process_options,
        )

    url = "http://127.0.0.1:8501"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        try:
            with urlopen(url, timeout=1) as response:
                if response.status == 200:
                    pid_path.write_text(str(process.pid), encoding="utf-8")
                    print(f"Tablero Streamlit iniciado: {url}")
                    print(
                        f"Proceso: {process.pid}; PID: {pid_path}; "
                        f"registro: {log_path}"
                    )
                    return url
        except (OSError, URLError):
            time.sleep(0.25)

    if process.poll() is None:
        process.terminate()
        process.wait(timeout=5)
    log_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    details = "\n".join(log_lines[-20:])
    raise RuntimeError(
        f"Streamlit no inició en {url}. Revisa {log_path}.\n{details}"
    )


def _show_database_summary(config: dict[str, Any]) -> None:
    results = fetch_results(config)
    if not results:
        print("Todavía no hay resultados. Ejecuta primero una simulación.")
        return
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in results:
        grouped[(row["scenario_id"], row["intersection_id"], row["controller"])].append(row)
    print(f"{'Escenario':<10} {'Intersección':<18} {'Control':<12} {'Espera media (s)':>16}")
    for (scenario, intersection, controller), rows in sorted(grouped.items()):
        average = sum(float(row["wait_seconds_per_vehicle"]) for row in rows) / len(rows)
        print(f"{scenario:<10} {intersection:<18} {controller:<12} {average:>16.2f}")


def _interactive_menu(config: dict[str, Any]) -> int:
    while True:
        print(
            "\nSITRA-ML | LABORATORIO\n"
            "1. Generar dataset sintético\n"
            "2. Importar o interpolar un CSV\n"
            "3. Guardar datasets en la base configurada\n"
            "4. Entrenar predictor (Ridge o árbol)\n"
            "5. Ejecutar simulación SUMO mediante TraCI\n"
            "6. Comparar resultados en terminal\n"
            "7. Generar gráficas e informe PDF\n"
            "8. Verificar conexión a base de datos\n"
            "9. Abrir tablero Streamlit en localhost\n"
            "0. Salir"
        )
        choice = input("Seleccione una opción: ").strip()
        try:
            if choice == "1":
                scenario = input("Escenario (baja/media/alta o todos): ").strip().lower()
                intersection = input("Intersección (ID o todas): ").strip()
                generate(
                    config,
                    None if scenario in ("", "todos") else scenario,
                    None if intersection in ("", "todas") else intersection,
                )
            elif choice == "2":
                mode = input("Modo (importar/interpolar): ").strip().lower()
                if mode not in ("importar", "interpolar"):
                    print("Modo no válido.")
                    continue
                import_data(config, input("Ruta del CSV: ").strip(), mode)
            elif choice == "3":
                files = _dataset_files(config)
                if not files:
                    raise FileNotFoundError("No hay datasets para guardar.")
                print(f"Registros insertados: {store_csv_files(config, files)}")
            elif choice == "4":
                algorithm = (
                    input("Algoritmo (ridge/decision_tree) [ridge]: ").strip()
                    or config["ml"]["algorithm"]
                )
                train_models(config, _dataset_files(config), algorithm)
            elif choice == "5":
                engine = input("Motor (sumo/analitico/auto) [sumo]: ").strip() or "sumo"
                algorithm = (
                    input("Predictor (ridge/decision_tree) [ridge]: ").strip()
                    or config["ml"]["algorithm"]
                )
                simulate(config, _dataset_files(config), engine, algorithm)
            elif choice == "6":
                _show_database_summary(config)
            elif choice == "7":
                report(config)
            elif choice == "8":
                dialect, counts = verify_database(config)
                print(f"Conexión {dialect} verificada: {counts}")
            elif choice == "9":
                print(
                    "Inicia el tablero en otra terminal con:\n"
                    "python -m streamlit run streamlit_app.py"
                )
            elif choice == "0":
                return 0
            else:
                print("Opción no válida.")
        except (OSError, RuntimeError, ValueError, ImportError) as error:
            print(f"Error: {error}", file=sys.stderr)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sitra-ml",
        description="Prototipo local de control semafórico adaptativo para León.",
    )
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="Archivo YAML de configuración.")
    commands = parser.add_subparsers(dest="command", required=True)
    generate_parser = commands.add_parser("generar", help="Generar datos sintéticos.")
    generate_parser.add_argument("--config", default=argparse.SUPPRESS)
    generation_options = generate_parser.add_mutually_exclusive_group()
    generation_options.add_argument(
        "--scenario", help="Generar solamente baja, media o alta."
    )
    generation_options.add_argument(
        "--input",
        help="Importar y normalizar un CSV existente en vez de generar datos.",
    )
    generate_parser.add_argument("--intersection", help="ID de una intersección.")
    generate_parser.add_argument("--seed", type=int, help="Semilla reproducible.")
    generate_parser.add_argument(
        "--interval-seconds",
        type=int,
        help="Resolución objetivo; 225 s = 2,688 intervalos en 7 días.",
    )
    import_parser = commands.add_parser("importar", help="Importar un CSV de conteos.")
    import_parser.add_argument("--config", default=argparse.SUPPRESS)
    import_parser.add_argument("archivo")
    interpolation_parser = commands.add_parser(
        "interpolar", help="Completar faltantes y normalizar intervalos de un CSV."
    )
    interpolation_parser.add_argument("--config", default=argparse.SUPPRESS)
    interpolation_parser.add_argument("archivo")
    simulation_parser = None
    training_parser = None
    graph_parser = None
    for command, help_text in (
        ("almacenar", "Validar y guardar los CSV en la base de datos."),
        ("entrenar", "Entrenar el predictor de demanda."),
        ("simular", "Comparar los controladores y persistir métricas."),
        ("reportar", "Presentar resultados y exportar CSV, PNG y PDF."),
        ("graficar", "Crear gráficas PNG y un PDF desde las métricas guardadas."),
        ("graficar-bd", "Diagramar el modelo y contenido de la base de datos."),
        ("verificar-bd", "Probar conexión y esquema de base de datos."),
        ("menu", "Abrir el menú del laboratorio en terminal."),
        ("todo", "Ejecutar el flujo local completo."),
    ):
        subparser = commands.add_parser(command, help=help_text)
        subparser.add_argument(
            "--config", default=argparse.SUPPRESS
        )
        if command == "simular":
            simulation_parser = subparser
        if command == "entrenar":
            training_parser = subparser
        if command == "graficar":
            graph_parser = subparser
        if command == "todo":
            subparser.add_argument(
                "--engine",
                choices=("auto", "sumo", "analitico"),
                default="sumo",
                help="Motor de simulación; SUMO es el predeterminado.",
            )
            subparser.add_argument(
                "--algorithm",
                choices=("ridge", "decision_tree"),
                help="Predictor de demanda; Ridge es el predeterminado.",
            )
            subparser.add_argument(
                "--no-streamlit",
                action="store_true",
                help="No iniciar el tablero local al finalizar el flujo.",
            )
    if simulation_parser:
        simulation_parser.add_argument(
            "--engine",
            choices=("auto", "sumo", "analitico"),
            default="auto",
            help="SUMO/TraCI, motor local analítico o detección automática.",
        )
        simulation_parser.add_argument(
            "--algorithm",
            choices=("ridge", "decision_tree"),
            help="Predictor; Ridge es el predeterminado.",
        )
    if graph_parser:
        graph_parser.add_argument(
            "--engine",
            choices=("sumo", "analitico"),
            help="Filtrar por motor; sin filtro usa la última ejecución.",
        )
        graph_parser.add_argument(
            "--algorithm",
            choices=("ridge", "decision_tree"),
            help="Filtrar por predictor; sin filtro usa la última ejecución.",
        )
    if training_parser:
        training_parser.add_argument(
            "--algorithm",
            choices=("ridge", "decision_tree"),
            help="Predictor; Ridge es el predeterminado.",
        )
    return parser


def main(argv: list[str] | None = None, forced_command: str | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if forced_command:
        args_list.insert(0, forced_command)
    elif not args_list:
        args_list.append("menu")
    parser = _parser()
    args = parser.parse_args(args_list)
    try:
        config = load_config(args.config)
        if args.command == "generar":
            if args.input:
                import_data(config, args.input, "importar")
            else:
                generate(
                    config,
                    args.scenario,
                    args.intersection,
                    args.seed,
                    args.interval_seconds,
                )
        elif args.command == "importar":
            import_data(config, args.archivo)
        elif args.command == "interpolar":
            import_data(config, args.archivo, "interpolar")
        elif args.command == "almacenar":
            files = _dataset_files(config)
            if not files:
                raise FileNotFoundError("Genera o importa datos antes de almacenarlos.")
            inserted = store_csv_files(config, files)
            print(f"Registros nuevos almacenados: {inserted}.")
        elif args.command == "entrenar":
            train_models(config, _dataset_files(config), args.algorithm)
        elif args.command == "simular":
            simulate(
                config,
                _dataset_files(config),
                args.engine,
                args.algorithm,
            )
        elif args.command == "reportar":
            report(config)
        elif args.command == "graficar":
            graph_results(config, args.engine, args.algorithm)
        elif args.command == "graficar-bd":
            graph_database(config)
        elif args.command == "verificar-bd":
            dialect, counts = verify_database(config)
            print(f"Conexión {dialect} verificada: {counts}")
        elif args.command == "menu":
            return _interactive_menu(config)
        elif args.command == "todo":
            generate(config)
            files = _dataset_files(config)
            store_csv_files(config, files)
            train_models(config, files, args.algorithm)
            simulate(config, files, args.engine, args.algorithm)
            report(config)
            if not args.no_streamlit:
                launch_streamlit(config)
    except (OSError, RuntimeError, ValueError, ImportError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0
