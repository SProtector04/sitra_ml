import html
from pathlib import Path
from typing import Any

from graphviz import Digraph

from .reporting import summarize_results
from .storage import _connect


def _schema(connection: Any, dialect: str) -> tuple[dict[str, list[dict]], list[dict]]:
    tables: dict[str, list[dict]] = {}
    relationships = []

    if dialect == "sqlite":
        names = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        for table in names:
            quoted_table = table.replace('"', '""')
            columns = connection.execute(
                f'PRAGMA table_info("{quoted_table}")'
            ).fetchall()
            tables[table] = [
                {
                    "name": row[1],
                    "type": row[2] or "TEXT",
                    "primary_key": bool(row[5]),
                    "nullable": not bool(row[3]) and not bool(row[5]),
                }
                for row in columns
            ]
            for row in connection.execute(
                f'PRAGMA foreign_key_list("{quoted_table}")'
            ).fetchall():
                relationships.append(
                    {
                        "source": table,
                        "column": row[3],
                        "target": row[2],
                        "target_column": row[4],
                    }
                )
        return tables, relationships

    column_rows = connection.execute(
        "SELECT table_name, column_name, data_type, is_nullable "
        "FROM information_schema.columns "
        "WHERE table_schema = current_schema() "
        "ORDER BY table_name, ordinal_position"
    ).fetchall()
    primary_keys = {
        (row[0], row[1])
        for row in connection.execute(
            "SELECT tc.table_name, kcu.column_name "
            "FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu "
            "ON tc.constraint_name=kcu.constraint_name "
            "AND tc.table_schema=kcu.table_schema "
            "AND tc.table_name=kcu.table_name "
            "WHERE tc.table_schema=current_schema() "
            "AND tc.constraint_type='PRIMARY KEY'"
        ).fetchall()
    }
    for table, column, data_type, nullable in column_rows:
        tables.setdefault(table, []).append(
            {
                "name": column,
                "type": data_type,
                "primary_key": (table, column) in primary_keys,
                "nullable": nullable == "YES",
            }
        )
    for row in connection.execute(
        "SELECT kcu.table_name, kcu.column_name, "
        "ccu.table_name, ccu.column_name "
        "FROM information_schema.table_constraints tc "
        "JOIN information_schema.key_column_usage kcu "
        "ON tc.constraint_name=kcu.constraint_name "
        "AND tc.table_schema=kcu.table_schema "
        "AND tc.table_name=kcu.table_name "
        "JOIN information_schema.constraint_column_usage ccu "
        "ON ccu.constraint_name=tc.constraint_name "
        "AND ccu.constraint_schema=tc.constraint_schema "
        "WHERE tc.table_schema=current_schema() "
        "AND tc.constraint_type='FOREIGN KEY' "
        "ORDER BY kcu.table_name, kcu.column_name"
    ).fetchall():
        relationships.append(
            {
                "source": row[0],
                "column": row[1],
                "target": row[2],
                "target_column": row[3],
            }
        )
    return tables, relationships


def _render_erd(
    tables: dict[str, list[dict]], relationships: list[dict], output_dir: Path
) -> list[Path]:
    diagram = Digraph("sitra_ml_erd", format="png")
    diagram.attr(
        rankdir="LR",
        bgcolor="#F4F6F3",
        pad="0.35",
        nodesep="0.55",
        ranksep="1.0",
        label="SITRA-ML · Modelo entidad-relación",
        labelloc="t",
        fontsize="20",
        fontname="Arial",
        fontcolor="#173B45",
    )
    diagram.attr("node", shape="plain", fontname="Arial")
    diagram.attr("edge", color="#50717A", fontname="Arial", fontsize="9")

    for table, columns in sorted(tables.items()):
        rows = "".join(
            "<TR>"
            f'<TD ALIGN="LEFT"><FONT COLOR="{ "#D39139" if column["primary_key"] else "#173B45" }">'
            f'{ "PK " if column["primary_key"] else "" }'
            f'{ "FK " if any(rel["source"] == table and rel["column"] == column["name"] for rel in relationships) else "" }'
            f'{html.escape(column["name"])}</FONT></TD>'
            f'<TD ALIGN="LEFT"><FONT COLOR="#60777C">{html.escape(column["type"])}</FONT></TD>'
            "</TR>"
            for column in columns
        )
        label = (
            '<<TABLE BORDER="0" CELLBORDER="1" CELLSPACING="0" '
            'CELLPADDING="6" COLOR="#B7C7C4">'
            f'<TR><TD COLSPAN="2" BGCOLOR="#173B45">'
            f'<FONT COLOR="white"><B>{html.escape(table)}</B></FONT></TD></TR>'
            f"{rows}</TABLE>>"
        )
        diagram.node(table, label=label)

    for relation in relationships:
        if relation["source"] in tables and relation["target"] in tables:
            diagram.edge(
                relation["source"],
                relation["target"],
                label=f'{relation["column"]} → {relation["target_column"]}',
                arrowhead="tee",
                arrowtail="crow",
                dir="both",
            )

    return _render_formats(diagram, output_dir, "modelo_entidad_relacion")


def _render_relationship_map(
    tables: dict[str, list[dict]], relationships: list[dict], output_dir: Path
) -> list[Path]:
    diagram = Digraph("sitra_ml_relationships", format="png")
    diagram.attr(
        rankdir="TB",
        bgcolor="#F4F6F3",
        pad="0.35",
        nodesep="0.65",
        ranksep="0.8",
        label="SITRA-ML · Relaciones entre tablas",
        labelloc="t",
        fontsize="20",
        fontname="Arial",
        fontcolor="#173B45",
    )
    diagram.attr(
        "node",
        shape="box",
        style="rounded,filled",
        color="#B7C7C4",
        fillcolor="#FFFFFF",
        fontname="Arial",
        fontcolor="#173B45",
        margin="0.18,0.12",
    )
    diagram.attr("edge", color="#50717A", fontname="Arial", fontsize="9")
    for table, columns in sorted(tables.items()):
        diagram.node(table, f"{table}\\n{len(columns)} columnas")
    grouped_relationships: dict[tuple[str, str], list[str]] = {}
    for relation in relationships:
        if relation["source"] in tables and relation["target"] in tables:
            key = (relation["source"], relation["target"])
            grouped_relationships.setdefault(key, []).append(relation["column"])
    for (source, target), columns in sorted(grouped_relationships.items()):
        diagram.edge(
            source,
            target,
            label=", ".join(columns),
            arrowhead="tee",
            arrowtail="crow",
            dir="both",
        )
    return _render_formats(diagram, output_dir, "relaciones_tablas")


def _render_formats(diagram: Digraph, output_dir: Path, name: str) -> list[Path]:
    outputs = []
    for file_format in ("png", "svg"):
        diagram.format = file_format
        rendered = Path(diagram.render(filename=name, directory=output_dir, cleanup=True))
        outputs.append(rendered)
    return outputs


def _render_table_counts(
    counts: dict[str, int], output_dir: Path
) -> Path:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    labels = list(sorted(counts))
    values = [counts[label] for label in labels]
    figure, axis = plt.subplots(figsize=(max(9, len(labels) * 1.15), 5))
    bars = axis.bar(labels, values, color="#315C68")
    axis.set_title("Registros por tabla")
    axis.set_ylabel("Filas")
    axis.tick_params(axis="x", rotation=30)
    axis.grid(axis="y", alpha=0.25)
    axis.bar_label(bars, padding=3, fmt="%.0f")
    figure.tight_layout()
    output = output_dir / "registros_por_tabla.png"
    figure.savefig(output, dpi=160)
    plt.close(figure)
    return output


def _render_measurement_profile(
    connection: Any, output_dir: Path
) -> list[Path]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    outputs = []
    for column, title, filename, color in (
        ("origen_dato", "Mediciones por procedencia", "mediciones_por_origen.png", "#D39139"),
        ("escenario", "Mediciones por escenario", "mediciones_por_escenario.png", "#315C68"),
    ):
        rows = connection.execute(
            f"SELECT {column}, COUNT(*) FROM traffic_measurement "
            f"GROUP BY {column} ORDER BY {column}"
        ).fetchall()
        if not rows:
            continue
        labels = [str(row[0]) for row in rows]
        values = [int(row[1]) for row in rows]
        figure, axis = plt.subplots(figsize=(8, 4.5))
        if len(values) > 1:
            palette = (color, "#579B82", "#A45B4E", "#9AABB0")
            axis.pie(
                values,
                labels=labels,
                autopct="%1.1f%%",
                startangle=90,
                colors=[palette[index % len(palette)] for index in range(len(values))],
            )
            axis.set_title(title)
        else:
            bars = axis.bar(labels, values, color=color)
            axis.set_title(title)
            axis.set_ylabel("Mediciones")
            axis.bar_label(bars, padding=3, fmt="%.0f")
        figure.tight_layout()
        output = output_dir / filename
        figure.savefig(output, dpi=160)
        plt.close(figure)
        outputs.append(output)
    return outputs


def _render_result_comparison(
    connection: Any, output_dir: Path
) -> Path | None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = connection.execute(
        "SELECT e.scenario_id, e.intersection_id, c.id, e.engine, "
        "e.model_algorithm, r.wait_seconds_per_vehicle, "
        "r.delay_seconds_per_vehicle, r.mean_queue_vehicles, r.completion_rate "
        "FROM experiment e JOIN controller c ON c.id=e.controller_id "
        "JOIN result r ON r.experiment_id=e.id "
        "ORDER BY e.scenario_id, e.intersection_id, c.id"
    ).fetchall()
    if not rows:
        return None

    names = (
        "scenario_id",
        "intersection_id",
        "controller",
        "engine",
        "model_algorithm",
        "wait_seconds_per_vehicle",
        "delay_seconds_per_vehicle",
        "mean_queue_vehicles",
        "completion_rate",
    )
    summary = summarize_results([dict(zip(names, row)) for row in rows])
    labels = [
        f'{row["scenario_id"]}/{row["intersection_id"]}\\n{row["controller"]}'
        for row in summary
    ]
    figure, axes = plt.subplots(3, 1, figsize=(max(10, len(summary) * 1.1), 10))
    metrics = (
        ("mean_wait_seconds", "Espera media (s/veh)"),
        ("mean_delay_seconds", "Demora media (s/veh)"),
        ("mean_queue_vehicles", "Cola media (vehículos)"),
    )
    colors = [
        "#315C68" if row["controller"] == "fijo" else "#D39139"
        for row in summary
    ]
    for axis, (metric, title) in zip(axes, metrics):
        axis.bar(labels, [row[metric] for row in summary], color=colors)
        axis.set_title(title)
        axis.grid(axis="y", alpha=0.2)
        axis.tick_params(axis="x", labelrotation=25)
    figure.suptitle("Desempeño de experimentos guardados")
    figure.tight_layout()
    output = output_dir / "metricas_experimentos.png"
    figure.savefig(output, dpi=160)
    plt.close(figure)
    return output


def generate_database_diagrams(
    config: dict[str, Any], output_dir: str | Path
) -> list[Path]:
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    connection, dialect = _connect(config)
    try:
        tables, relationships = _schema(connection, dialect)
        if not tables:
            raise RuntimeError("La base de datos no contiene tablas para diagramar.")
        counts = {
            table: int(connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
            for table in tables
        }
        outputs = _render_erd(tables, relationships, destination)
        outputs.extend(_render_relationship_map(tables, relationships, destination))
        outputs.append(_render_table_counts(counts, destination))
        outputs.extend(_render_measurement_profile(connection, destination))
        result_comparison = _render_result_comparison(connection, destination)
        if result_comparison:
            outputs.append(result_comparison)
        return outputs
    finally:
        connection.close()
