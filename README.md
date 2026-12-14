# SITRA-ML

**A modular prototype for managing and evaluating traffic signals at BANIC–Sutiaba and PALI–Proquinsa.**

SITRA-ML brings together traffic-data preparation, storage, demand prediction, adaptive signal control, simulation, and reporting.

> [!WARNING]
> Example traffic records are **synthetic** and do not represent field counts from BANIC–Sutiaba or PALI–Proquinsa. SITRA-ML does not connect to or control real traffic signals. Simulation results are not a substitute for calibration against observed traffic data.

## At a glance

| Area | What it provides |
|---|---|
| Data | Generate synthetic counts, import CSV files, interpolate gaps, and store measurements |
| Prediction | Ridge regression by default, with a decision-tree demand classifier as an alternative |
| Signal control | Adaptive timing compared with a configurable fixed-time baseline |
| Simulation | Local analytical engine; optional SUMO/TraCI integration |
| Outputs | CSV summaries, PNG charts, a PDF report, and an optional local Streamlit dashboard |

### Workflow

```mermaid
flowchart LR
    A[Generate or import counts] --> B[Validate and interpolate]
    B --> C[Store in SQLite or PostgreSQL]
    C --> D[Train demand predictor]
    D --> E[Simulate fixed and adaptive control]
    E --> F[Compare metrics]
    F --> G[CSV, PNG, and PDF reports]
    F --> H[Optional Streamlit dashboard]
```

## Requirements

- Python 3.10 or later.
- SUMO is optional and is only needed for simulations using that engine.
- Streamlit is optional and is only needed for the local web dashboard.

## Installation

```bash
git clone https://github.com/SProtector04/sitra_ml.git
cd sitra_ml
python -m venv .venv
```

Activate the virtual environment and install dependencies:

```bash
# macOS / Linux
source .venv/bin/activate

# Windows PowerShell
# .\.venv\Scripts\Activate.ps1

python -m pip install -r requirements.txt
python main.py
```

Running `python main.py` without arguments opens a numbered command-line menu. The CLI does not require Streamlit, a browser, or a web server.

SQLite is used by default. PostgreSQL support is also implemented. Create a database, install the PostgreSQL driver, and set `SITRA_DATABASE_URL`, for example:

```text
postgresql://user:password@localhost:5432/sitra_ml
```

Then check the connection and schema with `python main.py verificar-bd`. PostgreSQL should not be considered verified until this command has been run against an available database.

## Commands

| Command | Purpose |
|---|---|
| `python main.py generar` | Generate synthetic traffic counts |
| `python main.py importar path/to/counts.csv` | Import traffic counts from CSV |
| `python main.py interpolar path/to/counts.csv` | Fill gaps and resample a CSV series |
| `python main.py almacenar` | Store prepared measurements |
| `python main.py entrenar` | Train the selected predictor |
| `python main.py simular --engine auto` | Run a simulation using the available engine |
| `python main.py graficar` | Export charts and a PDF from saved simulation results |
| `python main.py reportar` | Regenerate and print the summary table |

Examples:

```bash
python main.py generar --scenario alta
python main.py generar --scenario alta --intersection BANIC_SUTIABA --seed 19
python main.py generar --interval-seconds 900
python main.py entrenar --algorithm ridge
python main.py entrenar --algorithm decision_tree
python main.py simular --engine sumo --algorithm decision_tree
python main.py todo --engine sumo --algorithm ridge
python main.py graficar --engine sumo --algorithm ridge
```

`auto` selects SUMO/TraCI when both dependencies are detected; otherwise it reports that it will use the local analytical engine. To explicitly select SUMO, install it separately and ensure `sumo` is on `PATH` or set `SUMO_BINARY`. TraCI is installed through `requirements.txt`.

The `graficar` command exports these files to `reports/`:

- `comparacion_espera.png`
- `comparacion_demora.png`
- `comparacion_colas.png`
- `informe_resultados.pdf`

Use `python main.py reportar` to regenerate the summary table and print its values.

## Traffic data

`generar` accepts a scenario, intersection, random seed, and interval resolution. `importar` reads CSV files; `interpolar` fills missing observations and changes the resolution when needed.

Each long-format CSV row represents one approach and includes:

| Field | Description |
|---|---|
| `interseccion_id` | Intersection identifier |
| `acceso` | Intersection approach |
| `fecha_hora` | Observation date and time |
| `intervalo_min` | Interval duration in minutes |
| `vehiculos` | Vehicle count |
| `origen_dato` | `real`, `sintetico`, or `interpolado` |
| `escenario` | Demand scenario |
| `semilla` | Random seed used to generate the record |

The application also accepts the earlier wide-format CSV. The predictor receives data-provenance indicators for each approach, distinguishing real, synthetic, and interpolated records.

The five scripts in `scripts/` are system entry points. In particular, `04_simular_evaluar.py` uses SUMO/TraCI; there is no separate SUMO script. XML files in `sumo/` define the network and demand and are not SITRA-ML scripts.

### Example measurement profiles

The following figures are existing report outputs for a local sample dataset. The records shown are synthetic and are not field measurements. The original chart labels are in Spanish.

![Distribution of sample measurements across demand scenarios](reports/modelo_bd/mediciones_por_escenario.png)

*Sample measurement distribution by scenario.*

![Data provenance of sample measurements](reports/modelo_bd/mediciones_por_origen.png)

*Sample measurement counts by data provenance.*

## Demand and simulation

The default predictor is **Ridge regression**, with one estimator per approach. As an alternative, `DecisionTreeClassifier` classifies each approach as low, medium, or high demand and maps that class to its representative median demand.

| Scenario | Demand factor |
|---|---:|
| Low (`baja`) | 0.55 |
| Medium (`media`) | 1.00 |
| High (`alta`) | 1.55 |

Select the algorithm in `config/escenarios.yaml` or pass it to `entrenar`, `simular`, or `todo`. Training uses the first 70% of the time-ordered series; evaluation uses the final 30%. The seeds in `config/escenarios.yaml` are applied to both controllers for a paired comparison.

The adaptive controller allocates green time using approach-level predictions and observes the configured green, yellow, and all-red limits. The fixed-time controller is the baseline; its reference cycle is 60 seconds. For SUMO evaluation, one hour from the reserved evaluation period is converted into individual routes, with the same demand supplied to both controllers.

These are straightforward supervised prediction methods: Ridge estimates numeric counts, while the decision tree classifies demand levels. The rule-based signal controller is compared with the fixed-time plan; **the project does not use neural networks or reinforcement learning**.

### Configured base demand

The values below are rates used to generate synthetic history, in vehicles per hour. **They are not measured traffic counts.**

| Intersection | North | South | East | West | Dominant axis |
|---|---:|---:|---:|---:|---|
| BANIC–Sutiaba | 1,800 | 1,700 | 250 | 280 | N–S |
| PALI–Proquinsa | 250 | 280 | 1,800 | 1,700 | E–W |

The default configuration spans seven days with 225-second intervals (3 minutes 45 seconds), or 2,688 intervals per intersection. Each interval produces four approach rows. A single scenario therefore contains 21,504 rows across both intersections. For comparison, 15-minute intervals produce 672 intervals per intersection. The period and resolution are configurable.

Scenario factors, peak hours, weekend adjustment, noise, seed, and interval length are defined in `config/escenarios.yaml`. The fixed-time reference plan is configurable per intersection and observes the minimum/maximum green limits and 60-second cycle.

## Optional Streamlit dashboard

Install the project dependencies and start the local dashboard:

```bash
python -m pip install -r requirements.txt
python -m streamlit run streamlit_app.py
```

The dashboard opens in a browser on `localhost`; it is not published to the Internet. It provides filters for scenario, intersection, engine, and predictor; wait, delay, queue, and completion indicators; fixed-versus-adaptive comparisons; and an approach-level demand timeline with data provenance. Stop the server with `Ctrl+C`.

To avoid the web dashboard, run `python main.py graficar` to export PNG and PDF reports.

## Database

`database/schema.sql` defines the tables for intersections, approaches, signal phases, normalized traffic measurements, scenarios, system configuration, controllers, experiments, and results.

Set `SITRA_DATABASE_URL` to use PostgreSQL. Without it, the application uses a local SQLite database. Reports show the engine used for the latest simulation so analytical and SUMO metrics are not mixed in one comparison.

## Repository documentation and figures

This repository does not currently contain a `docs/` folder or committed dashboard screenshots. The workflow figure above is rendered from Mermaid in GitHub. Existing measurement-profile figures are under `reports/modelo_bd/`; generated simulation charts and the PDF report are available under `reports/` after running the corresponding commands.
