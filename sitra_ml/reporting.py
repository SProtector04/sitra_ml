import csv
import statistics
from pathlib import Path
from typing import Any


def summarize_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = {}
    for row in results:
        key = (
            row["scenario_id"],
            row["intersection_id"],
            row["controller"],
            row.get("engine", "no registrado"),
            row.get("model_algorithm", "no registrado"),
        )
        grouped.setdefault(key, []).append(row)
    return [
        {
            "scenario_id": scenario,
            "intersection_id": intersection,
            "controller": controller,
            "engine": engine,
            "model_algorithm": algorithm,
            "replications": len(rows),
            "mean_wait_seconds": statistics.mean(
                float(row["wait_seconds_per_vehicle"]) for row in rows
            ),
            "mean_delay_seconds": statistics.mean(
                float(row["delay_seconds_per_vehicle"]) for row in rows
            ),
            "mean_queue_vehicles": statistics.mean(
                float(row["mean_queue_vehicles"]) for row in rows
            ),
            "mean_completion_rate": statistics.mean(
                float(row["completion_rate"]) for row in rows
            ),
        }
        for (scenario, intersection, controller, engine, algorithm), rows in sorted(grouped.items())
    ]


def present_results(results: list[dict[str, Any]], output_dir: str | Path) -> list[dict[str, Any]]:
    if not results:
        raise ValueError("No hay resultados guardados. Ejecuta primero la simulación.")
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    summary = summarize_results(results)
    csv_path = destination / "resumen_resultados.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(summary[0]))
        writer.writeheader()
        writer.writerows(summary)

    print("\nResumen de evaluación (datos sintéticos; no representan mediciones de campo):")
    print(
        f"{'Escenario':<10} {'Intersección':<18} {'Control':<12} "
        f"{'Predictor':<14} {'Motor':<11} "
        f"{'Espera (s/veh)':>15} {'Demora (s/veh)':>16} {'Cola (veh)':>12}"
    )
    for row in summary:
        print(
            f"{row['scenario_id']:<10} {row['intersection_id']:<18} "
            f"{row['controller']:<12} {row['model_algorithm']:<14} "
            f"{row['engine']:<11} {row['mean_wait_seconds']:>15.2f} "
            f"{row['mean_delay_seconds']:>16.2f} {row['mean_queue_vehicles']:>12.2f}"
        )
    _write_charts(summary, destination)
    return summary


def _write_charts(summary: list[dict[str, Any]], destination: Path) -> list[Path]:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_pdf import PdfPages
    except ImportError as error:
        raise RuntimeError(
            "Instala matplotlib desde requirements.txt para crear gráficos y PDF."
        ) from error

    chart_specs = (
        ("mean_wait_seconds", "Espera media (segundos por vehículo)", "comparacion_espera.png"),
        ("mean_delay_seconds", "Demora media (segundos por vehículo)", "comparacion_demora.png"),
        ("mean_queue_vehicles", "Cola media (vehículos)", "comparacion_colas.png"),
    )
    labels = [
        f"{row['scenario_id']} / {row['intersection_id']}\n"
        f"{row['controller']} ({row['model_algorithm']}, {row['engine']})"
        for row in summary
    ]
    pdf_path = destination / "informe_resultados.pdf"
    outputs = []
    with PdfPages(pdf_path) as pdf:
        for metric, axis_label, filename in chart_specs:
            figure, axis = plt.subplots(figsize=(max(10, len(summary) * 1.1), 5))
            colors = [
                "#315C68" if row["controller"] == "fijo" else "#D39139"
                for row in summary
            ]
            axis.bar(range(len(summary)), [row[metric] for row in summary], color=colors)
            axis.set_xticks(range(len(labels)), labels, rotation=35, ha="right")
            axis.set_ylabel(axis_label)
            axis.set_title(f"{axis_label} — SITRA-ML")
            axis.grid(axis="y", alpha=0.25)
            figure.tight_layout()
            image_path = destination / filename
            figure.savefig(image_path, dpi=160)
            pdf.savefig(figure)
            plt.close(figure)
            outputs.append(image_path)
    outputs.append(pdf_path)
    return outputs


def generate_charts(
    results: list[dict[str, Any]],
    output_dir: str | Path,
) -> list[Path]:
    if not results:
        raise ValueError("No hay resultados guardados para graficar. Ejecuta primero una simulación.")
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    return _write_charts(summarize_results(results), destination)
