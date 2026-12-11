from pathlib import Path
from typing import Any

import yaml


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config" / "escenarios.yaml"


def load_config(path: str | Path = DEFAULT_CONFIG) -> dict[str, Any]:
    config_path = Path(path)
    if not config_path.is_absolute():
        config_path = ROOT / config_path
    with config_path.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file)
    if not isinstance(config, dict):
        raise ValueError(f"Configuración YAML inválida: {config_path}")
    _validate_config(config)
    return config


def _validate_config(config: dict[str, Any]) -> None:
    project = config.get("project", {})
    days = int(project.get("days", 0))
    interval = int(project.get("interval_seconds", 0))
    if days <= 0 or interval <= 0 or days * 86400 % interval:
        raise ValueError("days e interval_seconds deben producir intervalos enteros.")
    if not config.get("intersections") or not config.get("scenarios"):
        raise ValueError("Se requiere al menos una intersección y un escenario.")
    for intersection in config["intersections"]:
        rates = intersection.get("base_vehicles_per_hour", {})
        if set(rates) != {"Norte", "Sur", "Este", "Oeste"} or any(
            float(rate) < 0 for rate in rates.values()
        ):
            raise ValueError(
                f"Demanda base inválida para la intersección {intersection.get('id')}."
            )
        axis = intersection.get("dominant_axis")
        if axis not in {"N-S", "E-W"}:
            raise ValueError(
                f"Eje dominante inválido para la intersección {intersection.get('id')}."
            )
    safety = config.get("controller", {})
    minimum = int(safety.get("min_green_seconds", 0))
    maximum = int(safety.get("max_green_seconds", 0))
    if (
        minimum <= 0
        or maximum < minimum
        or int(safety.get("yellow_seconds", -1)) < 0
        or int(safety.get("all_red_seconds", -1)) < 0
    ):
        raise ValueError("Los límites de verde del controlador no son válidos.")
    cycle = int(safety.get("fixed_cycle_seconds", 0))
    clearance = 2 * (
        int(safety.get("yellow_seconds", 0))
        + int(safety.get("all_red_seconds", 0))
    )
    for intersection in config["intersections"]:
        split = intersection.get("fixed_green_seconds", {})
        if (
            set(split) != {"N-S", "E-W"}
            or sum(int(value) for value in split.values()) + clearance != cycle
            or any(
                not minimum <= int(value) <= maximum
                for value in split.values()
            )
        ):
            raise ValueError(
                f"El plan fijo no cumple límites/ciclo en {intersection.get('id')}."
            )
    ml = config.get("ml", {})
    if ml.get("algorithm", "ridge") not in {"ridge", "decision_tree"}:
        raise ValueError("ml.algorithm debe ser 'ridge' o 'decision_tree'.")
    if float(ml.get("ridge_alpha", 1.0)) < 0:
        raise ValueError("ml.ridge_alpha no puede ser negativo.")
    if int(ml.get("decision_tree_max_depth", 5)) < 1:
        raise ValueError("ml.decision_tree_max_depth debe ser positivo.")
    quantiles = ml.get("classification_quantiles", [0.33, 0.67])
    if (
        len(quantiles) != 2
        or not 0 < float(quantiles[0]) < float(quantiles[1]) < 1
    ):
        raise ValueError("Los cuantiles del árbol deben ser dos valores ordenados entre 0 y 1.")
