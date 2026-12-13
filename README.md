# SITRA-ML

**Prototipo modular para la gestión y evaluación de semáforos en BANIC–Sutiaba y PALI–Proquinsa.**

Preparación de datos, persistencia, predicción, control adaptativo, simulación y generación de resultados en un solo flujo.

> [!WARNING]
> Los registros de ejemplo son **sintéticos**; no representan conteos de campo de BANIC–Sutiaba ni de PALI–Proquinsa. El sistema no se conecta a semáforos reales ni los modifica. Los resultados de simulación no sustituyen una calibración con datos observados.

## Contenido

- [Requisitos](#requisitos)
- [Instalación](#instalación)
- [Comandos disponibles](#comandos-disponibles)
- [Generación y formato de datos](#generación-y-formato-de-datos)
- [Simulación y predicción](#simulación-y-predicción)
- [Tablero Streamlit opcional](#tablero-streamlit-opcional)
- [Volumen y configuración](#volumen-y-configuración)
- [Base de datos](#base-de-datos)

## Requisitos

- Python 3.10 o posterior.
- SUMO es opcional; se requiere para ejecutar simulaciones con ese motor.
- Streamlit es opcional y solo se necesita para el tablero web local.

## Instalación

```powershell
cd proyecto_sitra_ml
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

Al ejecutar `python main.py` sin argumentos se abre un menú numerado en la terminal. No se instala ni se requiere Streamlit, un navegador o un servidor web para usar la interfaz de línea de comandos.

Los datos y resultados se guardan en SQLite por defecto. PostgreSQL también está implementado: crea la base de datos, instala las dependencias y define `SITRA_DATABASE_URL`, por ejemplo:

```text
postgresql://usuario:clave@localhost:5432/sitra_ml
```

Después, comprueba la conexión y el esquema con `python main.py verificar-bd`. No se debe considerar PostgreSQL verificado hasta ejecutar este comando contra una instancia disponible.

## Comandos disponibles

Cada etapa también se puede ejecutar directamente:

```powershell
python main.py generar
python main.py generar --scenario alta
python main.py generar --scenario alta --intersection BANIC_SUTIABA --seed 19
python main.py generar --interval-seconds 900
python main.py importar ruta\conteos.csv
python main.py interpolar ruta\conteos.csv
python main.py almacenar
python main.py entrenar
python main.py simular --engine auto
python main.py simular --engine analitico
python main.py simular --engine sumo
python main.py graficar
python main.py graficar --engine sumo --algorithm ridge
python main.py reportar
```

`auto` selecciona SUMO/TraCI cuando detecta ambas dependencias; de lo contrario, informa que usará el modelo analítico local. Para seleccionar SUMO explícitamente, instálalo por separado y asegúrate de que `sumo` esté en `PATH` o configura `SUMO_BINARY`. TraCI se instala con `requirements.txt`.

`graficar` lee las métricas de la última ejecución y exporta a `reports/`:

- `comparacion_espera.png`
- `comparacion_demora.png`
- `comparacion_colas.png`
- `informe_resultados.pdf`

Si indicas motor o algoritmo, se filtran las ejecuciones correspondientes. Usa `python main.py reportar` para regenerar la tabla resumen y mostrar sus valores en la terminal.

## Generación y formato de datos

`generar` acepta escenario, intersección, semilla y resolución como parámetros. `importar` lee archivos CSV e `interpolar` completa huecos y cambia la resolución cuando hace falta.

Los CSV de salida tienen una fila por acceso y estos campos:

| Campo | Descripción |
|---|---|
| `interseccion_id` | Identificador de la intersección |
| `acceso` | Acceso de la intersección |
| `fecha_hora` | Fecha y hora del registro |
| `intervalo_min` | Duración del intervalo en minutos |
| `vehiculos` | Conteo de vehículos |
| `origen_dato` | `real`, `sintetico` o `interpolado` |
| `escenario` | Escenario de demanda |
| `semilla` | Semilla usada para generar los datos |

Se aceptan estos CSV y el formato ancho anterior. El predictor recibe indicadores de procedencia por acceso para diferenciar datos reales, sintéticos e interpolados.

Los cinco archivos de `scripts/` son puntos de entrada del sistema. En particular, `04_simular_evaluar.py` usa SUMO/TraCI; no existe un script SUMO paralelo. Los XML de `sumo/` describen la red y la demanda: no son scripts del sistema SITRA-ML.

## Simulación y predicción

El predictor predeterminado es **Regresión Ridge**, con un estimador por acceso. Como alternativa, `DecisionTreeClassifier` clasifica cada acceso en demanda baja, media o alta y convierte la clase en su demanda mediana representativa.

Elige el algoritmo en `config/escenarios.yaml` o al ejecutar `entrenar`, `simular` o `todo`:

```powershell
python main.py entrenar --algorithm ridge
python main.py entrenar --algorithm decision_tree
python main.py simular --engine sumo --algorithm decision_tree
python main.py todo --engine sumo --algorithm ridge
```

El entrenamiento utiliza el primer 70 % de la serie en orden temporal y la evaluación, el 30 % final. Las semillas de `config/escenarios.yaml` se aplican por igual a ambos controladores para mantener una comparación emparejada.

El controlador adaptativo distribuye el tiempo de verde según las predicciones por acceso y respeta los límites configurados de verde, amarillo y despeje. El controlador de tiempo fijo sirve como referencia. El ciclo de referencia es de 60 segundos. La evaluación SUMO convierte una hora del tramo reservado para evaluación en rutas individuales y mantiene la misma demanda para ambos controladores.

Los modelos realizan predicción supervisada sencilla: Ridge estima conteos numéricos y el árbol clasifica niveles de demanda. El controlador basado en reglas se compara con el plan fijo; **no se usan redes neuronales ni aprendizaje por refuerzo**.

## Tablero Streamlit opcional

Instala las dependencias del proyecto y ejecuta el tablero local:

```powershell
python -m pip install -r requirements.txt
python -m streamlit run streamlit_app.py
```

Streamlit abre el tablero en el navegador usando `localhost`; no lo publica en Internet. Incluye filtros de escenario, intersección, motor y predictor; indicadores de espera, demora, cola y finalización; comparación entre control fijo y adaptativo; y una serie temporal de demanda por acceso con su procedencia. Detén el servidor con `Ctrl+C` en la terminal.

Si prefieres no usar un servidor web, ejecuta `python main.py graficar` para generar los archivos PNG y PDF.

## Volumen y configuración

La configuración utiliza 7 días, intervalos de **225 segundos (3 min 45 s)** y 2,688 intervalos por intersección. Cada intervalo se exporta como cuatro filas largas —una por acceso—, por lo que un archivo de escenario contiene 21,504 filas para las dos intersecciones. Con intervalos de 15 minutos habría 672 intervalos por intersección. La resolución y el período se pueden configurar.

Las demandas base de `config/escenarios.yaml` son tasas para generar el histórico sintético, en vehículos por hora; **no son conteos medidos**:

| Intersección | Norte | Sur | Este | Oeste | Eje dominante |
|---|---:|---:|---:|---:|---|
| BANIC–Sutiaba | 1,800 | 1,700 | 250 | 280 | N–S |
| PALI–Proquinsa | 250 | 280 | 1,800 | 1,700 | E–O |

Los factores de escenario bajo, medio y alto, la hora pico, los fines de semana, el ruido, la semilla y el intervalo se definen en el YAML. El plan fijo de referencia también es configurable por intersección y respeta los mínimos y máximos de verde y el ciclo de 60 segundos.

## Base de datos

`database/schema.sql` define intersecciones, accesos, fases, mediciones normalizadas por acceso, escenarios, configuración, controladores, experimentos y resultados. Con `SITRA_DATABASE_URL` configurada, el almacenamiento usa PostgreSQL; sin ella, utiliza SQLite local.

Los informes muestran el motor de la última simulación para evitar mezclar métricas SUMO y analíticas en una misma comparación.
