"""Consume only adequate chronological calibration artifacts for this contract."""
import json
import math
from pathlib import Path


def load_models(path: Path):
    if not path.exists():
        return {}, 'CALIBRATION_DATASET_NOT_AVAILABLE'
    if path.stat().st_size > 2*1024*1024:
        return {}, 'CALIBRATION_ARTIFACT_TOO_LARGE'
    try:
        document = json.loads(path.read_text(encoding='utf-8'))
        if document.get('instrument') != 'XAUUSD' or document.get('timeframe') != 'M1' or not document.get('dataset_sha256'):
            raise ValueError('Wrong calibration scope')
        models = {}
        for key, result in document.get('strategy_calibration', {}).items():
            if result.get('status') != 'OOS_VALIDATED' or result.get('training_samples', 0) < 200 or result.get('test_samples', 0) < 100 or not result.get('horizon_embargo'):
                continue
            model = result.get('model', [])
            if not model or len(model) > 10000:
                continue
            previous = -1.
            for group in model:
                if not all(isinstance(group.get(k), (int, float)) and math.isfinite(group[k]) for k in ('min_score', 'max_score', 'probability')):
                    raise ValueError('Invalid model value')
                if not 0 <= group['min_score'] <= group['max_score'] <= 100 or not previous <= group['probability'] <= 1:
                    raise ValueError('Invalid monotonic model')
                previous = group['probability']
            models[key] = result
        return models, 'OOS_VALIDATED' if models else 'INSUFFICIENT_OR_FAILED_OUT_OF_SAMPLE_CALIBRATION'
    except (OSError, ValueError, TypeError, KeyError):
        return {}, 'INVALID_CALIBRATION_ARTIFACT'


def confidence(model, evidence_score):
    groups = model['model']
    group = next((g for g in groups if g['min_score'] <= evidence_score <= g['max_score']),
        min(groups, key=lambda g: min(abs(evidence_score-g['min_score']), abs(evidence_score-g['max_score']))))
    return round(group['probability']*100, 1)
