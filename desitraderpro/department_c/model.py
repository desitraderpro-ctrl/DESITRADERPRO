"""Controlled chronological training on completed actual MT5 outcomes only."""
import importlib
import json
import time
from typing import Any

import numpy as np

from .store import unpacked

FEATURE_NAMES = ("momentum", "structure", "candle", "sweep", "breakout", "m5", "m15",
                 "mt_return", "binance_return", "correlation", "basis_z", "a_evidence",
                 "b_evidence", "atr_fraction", "spread_atr")
CLASSES = (1, -1, 0)


def softmax(logits):
    scores = np.exp(logits-np.max(logits, axis=1, keepdims=True))
    return scores/np.sum(scores, axis=1, keepdims=True)


class MovementModel:
    def __init__(self, directory):
        self.path = directory / "calibrated-models.json"
        self.models = {}
        self.status = "MODEL NOT TRAINED"
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.models = saved.get("models", {})
            if self.models:
                self.status = "CHRONOLOGICALLY VALIDATED"
        except (OSError, ValueError):
            pass

    def predict(self, account, vector, horizon, cost_signature):
        model = self.models.get(account+":"+str(horizon))
        if not model or not model.get("calibrated") or model.get("drift_detected") or model.get("cost_signature") != cost_signature:
            return None
        x = (np.array([vector], dtype=float)-np.array(model["mean"]))/np.array(model["scale"])
        if model["backend"] == "logistic_regression":
            x = np.c_[np.ones(len(x)), x]
            logits = x @ np.array(model["weights"])
        else:
            try:
                lib = importlib.import_module("lightgbm")
                estimator = lib.Booster(model_str=model["model_text"])
                logits = np.log(np.maximum(estimator.predict(x, num_threads=1), 1e-12))
            except (ImportError, OSError, ValueError):
                return None
        probabilities = softmax(logits/model["temperature"])[0]
        return {"up": float(probabilities[0]), "down": float(probabilities[1]),
            "no_trade": float(probabilities[2]), "calibration_status": "HELD_OUT_VALIDATED",
            "backend": model["backend"], "test_accuracy": model["accuracy"],
            "brier_score": model["brier_score"], "test_samples": model["test_samples"],
            "trained_at_ms": model["trained_at_ms"]}

    def train(self, store, account, settings, backend="logistic_regression", cancelled=None):
        if backend not in ("logistic_regression", "lightgbm"):
            raise ValueError("Choose Logistic Regression or LightGBM")
        if backend == "lightgbm":
            try:
                library = importlib.import_module("lightgbm")
            except ImportError:
                return {"status": "MODEL RUNTIME UNAVAILABLE", "backend": backend,
                        "reason": "LightGBM is not installed in this runtime; rules remain active"}
        models = dict(self.models)
        report: dict[str, Any] = {}
        if cancelled is not None and cancelled.is_set():
            return {"status": "CANCELLED", "horizons": report}
        if settings.commission_price is None or settings.slippage_price is None:
            return {"status": "MODEL NOT TRAINED", "reason": "Configure explicit costs before assigning trade/no-trade target labels"}
        for horizon in (15, 30, 60):
            if cancelled is not None and cancelled.is_set():
                return {"status": "CANCELLED", "horizons": report}
            rows = []
            for original in store.training_rows(account, horizon):
                outcome = unpacked(original["payload"])
                row = dict(original)
                if outcome.get("cost_signature") == cost_signature(settings) and row.get("direction") is not None:
                    rows.append(row)
                elif outcome.get("feature_eligible") and outcome.get("movement") is not None:
                    initial_spread, future_spread = outcome.get("initial_spread"), outcome.get("future_spread")
                    if initial_spread is None or future_spread is None:
                        continue
                    extra = settings.min_movement_price+settings.commission_price+settings.slippage_price
                    row["direction"] = 1 if outcome["movement"] > initial_spread+extra else (
                        -1 if outcome["movement"] < -future_spread-extra else 0)
                    rows.append(row)
            if len(rows) < settings.min_training_samples:
                report[str(horizon)] = {"status": "MODEL NOT TRAINED", "samples": len(rows),
                    "required": settings.min_training_samples}
                continue
            first, second = int(len(rows)*.6), int(len(rows)*.8)
            calibration_start, test_start = rows[first]["timestamp"], rows[second]["timestamp"]
            # Purge target horizons at both boundaries: overlapping outcomes cannot
            # leak the calibration or test period into the previous training split.
            purge = (horizon*1000)+settings.outcome_tolerance_ms
            sets = ([r for r in rows[:first] if r["timestamp"]+purge < calibration_start],
                    [r for r in rows[first:second] if r["timestamp"]+purge < test_start], rows[second:])
            if any(len(s) < settings.min_class_samples*3 for s in sets):
                report[str(horizon)] = {"status": "INSUFFICIENT_PURGED_SPLITS"}
                continue
            labels = [np.array([CLASSES.index(r["direction"]) for r in s]) for s in sets]
            if any(min(np.bincount(y, minlength=3)) < settings.min_class_samples for y in labels):
                report[str(horizon)] = {"status": "INSUFFICIENT_CLASS_COVERAGE"}
                continue
            data = [np.array([r["features"] for r in s], dtype=float) for s in sets]
            center, scale = data[0].mean(axis=0), data[0].std(axis=0)
            scale[scale < 1e-8] = 1
            data = [(x-center)/scale for x in data]
            if backend == "logistic_regression":
                data = [np.c_[np.ones(len(x)), x] for x in data]
                weights = np.zeros((data[0].shape[1], 3))
                targets = np.eye(3)[labels[0]]
                for _ in range(400):
                    if cancelled is not None and cancelled.is_set():
                        return {"status": "CANCELLED", "horizons": report}
                    error = softmax(data[0] @ weights)-targets
                    weights -= .05*(data[0].T @ error/len(data[0])+.001*weights)
                logits = [x @ weights for x in data]
                fitted = {"weights": weights.tolist()}
            else:
                def check_cancel(environment):
                    if cancelled is not None and cancelled.is_set():
                        raise RuntimeError("Department C training cancelled")
                estimator = library.train({"objective": "multiclass", "num_class": 3,
                    "max_depth": 3, "num_leaves": 7, "learning_rate": .05,
                    "num_threads": 1, "seed": 17, "verbosity": -1},
                    library.Dataset(data[0], label=labels[0]), num_boost_round=80,
                    callbacks=[check_cancel])
                logits = [np.log(np.maximum(estimator.predict(x, num_threads=1), 1e-12)) for x in data]
                fitted = {"model_text": estimator.model_to_string()}
            temperatures = (.5, .75, 1., 1.25, 1.5, 2., 3.)
            temperature = min(temperatures, key=lambda t: -np.mean(np.log(
                np.maximum(softmax(logits[1]/t)[np.arange(len(labels[1])), labels[1]], 1e-12))))
            probabilities = softmax(logits[2]/temperature)
            target = np.eye(3)[labels[2]]
            brier = float(np.mean(np.sum((probabilities-target)**2, axis=1)))
            prior = np.bincount(labels[0], minlength=3)/len(labels[0])
            baseline = float(np.mean(np.sum((prior-target)**2, axis=1)))
            confidence = np.max(probabilities, axis=1)
            correct = np.argmax(probabilities, axis=1) == labels[2]
            ece = 0.
            for lo in np.linspace(0, .8, 5):
                selected = (confidence >= lo) & (confidence < lo+.2)
                if selected.any():
                    ece += float(selected.mean()*abs(confidence[selected].mean()-correct[selected].mean()))
            accepted = brier < baseline and ece <= .15
            metadata = {"backend": backend, "calibrated": accepted, "mean": center.tolist(),
                "scale": scale.tolist(), "temperature": temperature, **fitted,
                "accuracy": float(correct.mean()), "brier_score": brier,
                "baseline_brier": baseline, "calibration_error": ece,
                "test_samples": len(labels[2]), "training_samples": len(labels[0]),
                "calibration_samples": len(labels[1]), "trained_at_ms": int(time.time()*1000),
                "cost_signature": cost_signature(settings), "feature_names": FEATURE_NAMES,
                "training_source": "DEPARTMENT_C_COMPLETED_MT5_OUTCOMES_ONLY"}
            report[str(horizon)] = {k: v for k, v in metadata.items()
                                   if k not in ("weights", "model_text", "mean", "scale")}
            report[str(horizon)]["status"] = "VALIDATED" if accepted else "VALIDATION_FAILED"
            if accepted:
                models[account+":"+str(horizon)] = metadata
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"models": models}, allow_nan=False), encoding="utf-8")
        temporary.replace(self.path)
        self.models = models
        self.status = "CHRONOLOGICALLY VALIDATED" if models else "MODEL NOT TRAINED"
        return {"status": self.status, "horizons": report, "automatic_retraining": False}

    def monitor_drift(self, account, performance, settings):
        for key, values in performance.get("calibration_monitor", {}).items():
            if not key.startswith(account+":"):
                continue
            if values["samples"] < settings.drift_min_samples:
                continue
            model = self.models.get(key)
            if model and values["correct"]/values["samples"] < model["accuracy"]-settings.drift_accuracy_drop:
                model["drift_detected"] = True
                self.status = "MODEL DRIFT — RULES FALLBACK"


def cost_signature(settings):
    return [settings.commission_price, settings.slippage_price, settings.min_movement_price]
