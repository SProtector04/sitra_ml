# SITRA-ML

Prototipo modular por capas para BANIC–Sutiaba y PALI–Proquinsa: preparación
de datos, persistencia, predictor/controlador, experimentación y resultados.

> Los registros de ejemplo son **sintéticos**; no son conteos de campo de
> BANIC–Sutiaba ni de PALI–Proquinsa. No se conectan ni modifican semáforos
> reales. Las conclusiones de simulación no sustituyen una calibración con datos
> observados.

## Requisito de volumen

La configuración usa 7 días, intervalos de **225 segundos (3 min 45 s)** y
2,688 intervalos por intersección. Cada intervalo se exporta como cuatro filas
largas (una por acceso), por lo que un archivo de escenario tiene 21,504 filas
para las dos intersecciones. Un intervalo de 15 minutos daría 672 intervalos por
intersección; la resolución y el período son configurables.

Las demandas base configuradas en `config/escenarios.yaml` son:

| Intersección | Norte | Sur | Este | Oeste | Eje dominante |
|---|---:|---:|---:|---:|---|
| BANIC–Sutiaba | 1,800 | 1,700 | 250 | 280 | N–S |
| PALI–Proquinsa | 250 | 280 | 1,800 | 1,700 | E–O |

Son tasas base para crear el histórico sintético (vehículos/hora), no conteos
medidos. Los factores de escenario baja/media/alta, hora pico, fin de semana,
ruido, semilla e intervalo se definen en el YAML.
El plan fijo de referencia también es configurable por intersección y respeta
los verdes mínimos/máximos y el ciclo de 60 segundos.

## Instalación y ejecución local

Requiere Python 3.10 o posterior.

```powershell
cd proyecto_sitra_ml
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

El comando sin argumentos abre el menú numerado en terminal. No instala ni
requiere Streamlit, navegador o servidor web. También se puede llamar cada
etapa por comandos. La simulación se ejecuta en el **SUMO externo**; el cuarto
script inicia/controla SUMO por TraCI y recopila sus métricas. Los XML de
`sumo/` describen la red y la demanda: no son scripts del sistema SITRA-ML.

El proyecto guarda los datos y resultados en SQLite por defecto. PostgreSQL
también está implementado: crea la base con PostgreSQL, instala las
dependencias y define `SITRA_DATABASE_URL`, por ejemplo
`postgresql://usuario:clave@localhost:5432/sitra_ml`. Ejecuta
`python main.py verificar-bd` para probar conexión y esquema. No se debe
declarar una verificación PostgreSQL exitosa hasta ejecutar este comando contra
una instancia disponible.

Para seleccionar SUMO explícitamente, instala SUMO por separado y asegúrate de
que `sumo` esté en `PATH` (o configura `SUMO_BINARY`). TraCI se instala con
`requirements.txt`.

## Comandos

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
python main.py todo --algorithm ridge
```

`todo` ejecuta la secuencia completa: genera datos, los guarda, entrena el
predictor, ejecuta la simulación SUMO, presenta y exporta resultados, y al final
inicia Streamlit en `http://127.0.0.1:8501`. SUMO debe estar instalado y
disponible en `PATH` (o definido mediante `SUMO_BINARY`). El tablero queda en
un proceso independiente; ciérralo con `Ctrl+C` desde su proceso/terminal o
finalízalo con el PID guardado en `reports/streamlit.pid`:

```powershell
Stop-Process -Id (Get-Content reports\streamlit.pid)
Remove-Item reports\streamlit.pid
```

El log de Streamlit se guarda en `reports/streamlit.log`. `todo` informa si el
puerto 8501 ya está ocupado, en vez de conectarse a otro tablero por error.

Para escoger explícitamente otro motor, omitir el tablero, o ambas cosas:

```powershell
python main.py todo --engine analitico --no-streamlit
python main.py todo --engine auto --algorithm decision_tree
```

`graficar` lee las métricas guardadas de la última ejecución y exporta
`comparacion_espera.png`, `comparacion_demora.png`, `comparacion_colas.png` e
`informe_resultados.pdf` a `reports/`. Si indicas motor o algoritmo, filtra las
ejecuciones correspondientes. Para regenerar también la tabla resumen y ver los
valores en terminal, usa `python main.py reportar`.

## Tablero Streamlit (opcional)

Instala las dependencias en el entorno del proyecto y ejecuta el servicio local:

```powershell
python -m pip install -r requirements.txt
python -m streamlit run streamlit_app.py
```

Streamlit abre el tablero en el navegador usando `localhost`; no lo despliega en
Internet. Incluye filtros de escenario, intersección, motor y predictor;
indicadores de espera, demora, cola y finalización; comparación fijo/adaptativo;
y una serie temporal de demanda por acceso con su procedencia. Detén el servidor
con `Ctrl+C` en la terminal. Si prefieres no usar servidor web, ejecuta
`python main.py graficar` para los PNG/PDF sin Streamlit.

`generar` recibe escenario, intersección, semilla y resolución como parámetros.
`importar` lee CSV; `interpolar` completa huecos y cambia la resolución cuando
se necesita. Los CSV de salida usan una fila por acceso y estos campos:
`interseccion_id`, `acceso`, `fecha_hora`, `intervalo_min`, `vehiculos`,
`origen_dato`, `escenario` y `semilla`. La procedencia se clasifica como `real`,
`sintetico` o `interpolado`. Se aceptan esos CSV y el formato ancho anterior.

Los cinco archivos bajo `scripts/` son puntos de entrada del sistema. En
particular, `04_simular_evaluar.py` usa SUMO/TraCI; no existe un script SUMO
paralelo.

El predictor predeterminado es **Regresión Ridge** (un estimador por acceso);
el árbol `DecisionTreeClassifier` es una alternativa que clasifica cada acceso
como demanda baja, media o alta y convierte esa clase a su demanda mediana
representativa. Selecciona el algoritmo en `config/escenarios.yaml` o al
invocar `entrenar`, `simular` o `todo`:

```powershell
python main.py entrenar --algorithm ridge
python main.py entrenar --algorithm decision_tree
python main.py simular --engine sumo --algorithm decision_tree
python main.py todo --engine sumo --algorithm ridge
```

El controlador adaptativo aplica reglas proporcionales a las predicciones por
acceso y respeta límites de verde, amarillo y despeje; el controlador de tiempo
fijo es la referencia. El entrenamiento usa el primer 70 % de la serie en orden
temporal y la evaluación el 30 % final. Las semillas de `config/escenarios.yaml` se aplican
por igual a ambos controladores para mantener la comparación emparejada. El
controlador limita la fase de verde al rango configurado y registra amarillo y
despeje como intervalos de seguridad. `auto` usa SUMO/TraCI cuando detecta ambas
dependencias y, en caso contrario, informa y usa el modelo analítico local. La
evaluación SUMO convierte una hora del tramo reservado para evaluación en rutas
individuales y conserva la misma demanda para ambos controladores. El predictor
recibe indicadores de procedencia por acceso para diferenciar datos reales,
sintéticos e interpolados.
Los modelos son predicción supervisada sencilla: Ridge estima conteos numéricos;
el árbol clasifica niveles. El controlador de reglas distribuye el verde según
la demanda pronosticada y se compara con el plan fijo; no se usan redes
neuronales ni aprendizaje por refuerzo.

## Diagramas del modelo de base de datos

Genera visualizaciones del esquema activo y de sus datos con:

```powershell
python main.py graficar-bd
```

Los archivos se guardan en `reports/modelo_bd/`: modelo entidad-relación y
relaciones entre tablas en PNG/SVG, filas por tabla, mediciones por procedencia
y escenario, y métricas de experimentos cuando existen resultados. El esquema
se obtiene de SQLite o PostgreSQL según la configuración de conexión. Graphviz
debe estar instalado en el sistema y disponible en `PATH`, además de instalar
las dependencias Python del proyecto.

## Base de datos

`database/schema.sql` define intersecciones, accesos, fases, mediciones
normalizadas por acceso, escenarios, configuración, controladores, experimentos
y resultados. Con `SITRA_DATABASE_URL`, el almacenamiento selecciona
PostgreSQL; sin ella, usa SQLite local.
Los informes presentan el motor de la última simulación para no mezclar métricas
SUMO y analíticas en una misma comparación.
#   s i t r a _ m l  
 