import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.linear_model import Ridge
from sklearn.tree import DecisionTreeClassifier

from .dataset import ACCESS_COLUMNS


@dataclass
class DemandModel:
    algorithm: str
    models: dict[str, Any]
    thresholds: dict[str, list[float]]
    class_values: dict[str, list[float]]

    def classify(self, row: dict[str, Any]) -> dict[str, str]:
        if self.algorithm != "decision_tree":
            raise ValueError("La clasificación baja/media/alta requiere el árbol de decisión.")
        labels = ("baja", "media", "alta")
        categories = {}
        for column, model in self.models.items():
            category = int(model.predict(np.asarray([_features(row, column)]))[0])
            categories[column] = labels[min(category, len(labels) - 1)]
        return categories

    def predict(self, row: dict[str, Any]) -> dict[str, float]:
        forecasts = {}
        categories = self.classify(row) if self.algorithm == "decision_tree" else {}
        category_ids = {"baja": 0, "media": 1, "alta": 2}
        for column, model in self.models.items():
            if self.algorithm == "ridge":
                features = np.asarray([_features(row, column)])
                value = float(model.predict(features)[0])
            else:
                category = category_ids[categories[column]]
                values = self.class_values[column]
                value = values[min(category, len(values) - 1)]
            forecasts[column] = max(0.0, value)
        return forecasts


def _features(row: dict[str, Any], column: str) -> list[float]:
    from datetime import datetime

    timestamp = datetime.fromisoformat(str(row["timestamp"]))
    hour = timestamp.hour + timestamp.minute / 60
    origin = row.get("source_by_access", {}).get(column, row.get("source", "real"))
    return [
        math.sin(hour * 2 * math.pi / 24),
        math.cos(hour * 2 * math.pi / 24),
        math.sin(timestamp.weekday() * 2 * math.pi / 7),
        math.cos(timestamp.weekday() * 2 * math.pi / 7),
        float(origin == "real"),
        float(origin == "sintetico"),
        float(origin == "interpolado"),
        float(row[column]) / 1000,
    ]


def train_model(
    rows: list[dict[str, Any]],
    algorithm: str = "ridge",
    config: dict[str, Any] | None = None,
) -> DemandModel:
    if len(rows) < 2:
        raise ValueError("Se requieren al menos dos registros para entrenar.")
    if algorithm not in {"ridge", "decision_tree"}:
        raise ValueError(f"Algoritmo de predicción no admitido: {algorithm}")
    ordered = sorted(rows, key=lambda row: row["timestamp"])
    settings = (config or {}).get("ml", {})
    models: dict[str, Any] = {}
    thresholds_by_access: dict[str, list[float]] = {}
    class_values: dict[str, list[float]] = {}
    quantiles = settings.get("classification_quantiles", [0.33, 0.67])
    max_depth = settings.get("decision_tree_max_depth", 5)
    alpha = float(settings.get("ridge_alpha", 1.0))

    for column in ACCESS_COLUMNS:
        features = []
        targets = []
        for current, following in zip(ordered, ordered[1:]):
            features.append(_features(current, column))
            targets.append(float(following[column]))
        x_values = np.asarray(features)
        y_values = np.asarray(targets)
        if algorithm == "ridge":
            model = Ridge(alpha=alpha)
            model.fit(x_values, y_values)
        else:
            boundaries = sorted(
                set(float(value) for value in np.quantile(y_values, quantiles))
            )
            labels = np.searchsorted(boundaries, y_values, side="right")
            model = DecisionTreeClassifier(
                max_depth=max_depth,
                random_state=int((config or {}).get("project", {}).get("random_seed", 0)),
            )
            model.fit(x_values, labels)
            representatives = []
            for category in range(len(boundaries) + 1):
                samples = y_values[labels == category]
                representatives.append(
                    float(np.median(samples)) if len(samples) else float(np.median(y_values))
                )
            thresholds_by_access[column] = [            float(value) for value in boundaries]
            class_values[column] = representatives
        models[column] = model
    return DemandModel(algorithm, models, thresholds_by_access, class_values)


def decide_control(
    forecast: dict[str, float], config: dict[str, Any]
) -> dict[str, Any]:
    controller = config["controller"]
    north_south = forecast["count_north"] + forecast["count_south"]
    east_west = forecast["count_east"] + forecast["count_west"]
    total = north_south + east_west
    raw_green = (
        float(controller["min_green_seconds"])
        if total <= 0
        else float(controller["min_green_seconds"])
        + (
            float(controller["max_green_seconds"])
            - float(controller["min_green_seconds"])
        )
        * north_south
        / total
    )
    green = min(
        int(controller["max_green_seconds"]),
        max(int(controller["min_green_seconds"]), round(raw_green)),
    )
    return {
        "phase": "N-S" if north_south >= east_west else "E-W",
        "green_seconds": green,
        "yellow_seconds": int(controller["yellow_seconds"]),
        "all_red_seconds": int(controller["all_red_seconds"]),
    }


def save_model(model: DemandModel, path: str) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "algorithm": model.algorithm,
        "features": [
            "hour_sin",
            "hour_cos",
            "weekday_sin",
            "weekday_cos",
            "origin_real",
            "origin_synthetic",
            "origin_interpolated",
            "current_access_vehicles_scaled",
        ],
        "coefficients": {
            column: model.models[column].coef_.tolist()
            for column in ACCESS_COLUMNS
            if model.algorithm == "ridge"
        },
        "intercepts": {
            column: float(model.models[column].intercept_)
            for column in ACCESS_COLUMNS
            if model.algorithm == "ridge"
        },
        "classification_thresholds": model.thresholds,
        "class_representative_vehicles": model.class_values,
        "tree_depths": {
            column: model.models[column].get_depth()
            for column in ACCESS_COLUMNS
            if model.algorithm == "decision_tree"
        },
    }
    destination.write_text(json.dumps(payload, indent=2), encoding="utf-8")
