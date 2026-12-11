from pathlib import Path
import sys

import pandas as pd
import streamlit as st


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sitra_ml.config import load_config  # noqa: E402
from sitra_ml.reporting import summarize_results  # noqa: E402
from sitra_ml.storage import fetch_measurements, fetch_results  # noqa: E402


st.set_page_config(
    page_title="SITRA-ML | Tablero",
    page_icon="🚦",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .block-container { max-width: 1440px; padding-top: 2rem; }
    h1, h2, h3 { letter-spacing: -0.035em; }
    [data-testid="stMetric"] {
        background: #E5EBE7;
        border-left: 4px solid #D39139;
        padding: 0.85rem 1rem;
    }
    [data-testid="stSidebar"] { border-right: 1px solid #CBD5D0; }
    .notice {
        background: #E5EBE7;
        border-left: 4px solid #315C68;
        padding: 0.75rem 1rem;
        margin: 0.6rem 0 1.2rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_data(ttl=15, show_spinner=False)
def _load_results(config_path: str) -> list[dict]:
    config = load_config(config_path)
    return fetch_results(config, latest_only=False)


@st.cache_data(ttl=15, show_spinner=False)
def _load_measurements(
    config_path: str, intersection_id: str | None, scenario_id: str | None
) -> list[dict]:
    config = load_config(config_path)
    return fetch_measurements(config, intersection_id, scenario_id)


def _filtered_results(
    results: list[dict],
    scenario: str,
    intersection: str,
    engine: str,
    algorithm: str,
) -> list[dict]:
    return [
        row
        for row in results
        if (scenario == "Todos" or row["scenario_id"] == scenario)
        and (intersection == "Todas" or row["intersection_id"] == intersection)
        and (engine == "Todos" or row["engine"] == engine)
        and (algorithm == "Todos" or row["model_algorithm"] == algorithm)
    ]


config_path = str(ROOT / "config" / "escenarios.yaml")
config = load_config(config_path)

st.title("SITRA-ML")
st.subheader("Demanda, control y desempeño de las intersecciones")
st.markdown(
    '<div class="notice"><strong>Datos de laboratorio:</strong> los registros '
    "sintéticos e interpolados no son aforos de campo. Las métricas describen "
    "la simulación seleccionada, no resultados del tránsito real.</div>",
    unsafe_allow_html=True,
)

with st.sidebar:
    st.header("Vista de resultados")
    if st.button("Actualizar datos", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

try:
    all_results = _load_results(config_path)
    current_results = fetch_results(config)
except (OSError, RuntimeError, ValueError, ImportError) as error:
    st.error(f"No se pudo leer la base de datos configurada: {error}")
    st.info("Verifica la base con `python main.py verificar-bd` y vuelve a cargar.")
    st.stop()

if not all_results:
    st.warning("Todavía no hay resultados. Ejecuta una simulación para poblar el tablero.")
    st.code("python main.py todo --engine sumo --algorithm ridge", language="powershell")
    st.stop()

scenarios = ["Todos", *sorted({row["scenario_id"] for row in all_results})]
intersections = ["Todas", *sorted({row["intersection_id"] for row in all_results})]
engines = ["Todos", *sorted({row["engine"] for row in all_results})]
algorithms = ["Todos", *sorted({row["model_algorithm"] for row in all_results})]
active_engine = current_results[0]["engine"] if current_results else engines[1]
active_algorithm = (
    current_results[0]["model_algorithm"] if current_results else algorithms[1]
)

with st.sidebar:
    selected_scenario = st.selectbox("Escenario", scenarios)
    selected_intersection = st.selectbox("Intersección", intersections)
    selected_engine = st.selectbox(
        "Simulador",
        engines,
        index=engines.index(active_engine) if active_engine in engines else 0,
    )
    selected_algorithm = st.selectbox(
        "Predictor",
        algorithms,
        index=algorithms.index(active_algorithm) if active_algorithm in algorithms else 0,
    )

results = _filtered_results(
    all_results,
    selected_scenario,
    selected_intersection,
    selected_engine,
    selected_algorithm,
)

if not results:
    st.warning("No hay corridas que coincidan con esos filtros.")
    st.stop()

summary = pd.DataFrame(summarize_results(results))
average_wait = summary["mean_wait_seconds"].mean()
average_delay = summary["mean_delay_seconds"].mean()
average_queue = summary["mean_queue_vehicles"].mean()
completion = summary["mean_completion_rate"].mean() * 100

metric_columns = st.columns(4)
metric_columns[0].metric("Espera media", f"{average_wait:,.1f} s/veh")
metric_columns[1].metric("Demora media", f"{average_delay:,.1f} s/veh")
metric_columns[2].metric("Cola media", f"{average_queue:,.1f} vehículos")
metric_columns[3].metric("Llegadas completadas", f"{completion:.1f}%")

st.caption(
    f"{len(results)} repeticiones · {results[0]['engine']} · "
    f"{results[0]['model_algorithm']} · datos sintéticos/interpolados"
)

st.divider()
left, right = st.columns([1.2, 0.8], gap="large")
with left:
    st.subheader("Tiempo de espera")
    wait_chart = summary.pivot_table(
        index=["scenario_id", "intersection_id"],
        columns="controller",
        values="mean_wait_seconds",
        aggfunc="mean",
    )
    wait_chart = wait_chart.reindex(
        columns=[name for name in ("fijo", "adaptativo") if name in wait_chart.columns]
    )
    wait_chart.index = [
        f"{scenario} / {intersection}"
        for scenario, intersection in wait_chart.index
    ]
    st.bar_chart(wait_chart, color=["#315C68", "#D39139"], horizontal=True)
    st.caption("Comparación de la media por escenario e intersección.")

with right:
    st.subheader("Demora y colas")
    display_columns = {
        "scenario_id": "Escenario",
        "intersection_id": "Intersección",
        "controller": "Control",
        "mean_delay_seconds": "Demora (s/veh)",
        "mean_queue_vehicles": "Cola (veh)",
        "replications": "Repeticiones",
    }
    st.dataframe(
        summary[list(display_columns)].rename(columns=display_columns),
        hide_index=True,
        use_container_width=True,
    )

st.divider()
st.subheader("Demanda observada en el dataset")
measurement_intersection = (
    None if selected_intersection == "Todas" else selected_intersection
)
measurement_scenario = None if selected_scenario == "Todos" else selected_scenario
try:
    measurements = _load_measurements(
        config_path, measurement_intersection, measurement_scenario
    )
except (OSError, RuntimeError, ValueError, ImportError) as error:
    st.error(f"No se pudieron consultar las mediciones: {error}")
    measurements = []

if measurements:
    measurements_frame = pd.DataFrame(measurements)
    measurements_frame["fecha_hora"] = pd.to_datetime(
        measurements_frame["fecha_hora"]
    )
    demand = measurements_frame.pivot_table(
        index="fecha_hora",
        columns=["escenario", "acceso"],
        values="vehiculos",
        aggfunc="sum",
    ).sort_index()
    demand.columns = [f"{scenario} · {access}" for scenario, access in demand.columns]
    palette = ("#315C68", "#D39139", "#579B82", "#A45B4E")
    st.line_chart(
        demand,
        color=[palette[index % len(palette)] for index in range(len(demand.columns))],
        height=300,
    )
    origins = measurements_frame["origen_dato"].value_counts().to_dict()
    st.caption(
        "Procedencia de las mediciones mostradas: "
        + " · ".join(f"{name}: {count:,}" for name, count in sorted(origins.items()))
    )
else:
    st.info("No hay mediciones asociadas a los filtros seleccionados.")

with st.expander("Ver tabla de resultados y semillas"):
    st.dataframe(
        pd.DataFrame(results),
        hide_index=True,
        use_container_width=True,
    )
