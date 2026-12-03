"""Loads the trained models and turns the latest readings into a prediction."""
import os
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np

from . import config, db
from .features import FEATURES, WARN_HIGH_C, feature_row

BASE = os.path.dirname(os.path.abspath(__file__))
BUNDLE_PATH = os.path.join(BASE, "models", "model_bundle.joblib")
METRICS_PATH = os.path.join(BASE, "models", "metrics.json")

_bundle = None
_tried = False


def load():
    global _bundle, _tried
    if _bundle is None and not _tried:
        _tried = True
        if os.path.exists(BUNDLE_PATH):
            import joblib
            _bundle = joblib.load(BUNDLE_PATH)
    return _bundle


def available():
    return load() is not None


def metrics():
    if os.path.exists(METRICS_PATH):
        with open(METRICS_PATH) as f:
            return json.load(f)
    return None


def _value_at(rows, target_ts, tol=150.0):
    """Latest reading at or before target_ts, but not older than target_ts - tol."""
    best = None
    for r in rows:
        if r["ts"] <= target_ts:
            best = r
        else:
            break
    if best is not None and target_ts - best["ts"] <= tol:
        return best
    return None


def predict_for(latest, weather):
    """latest: newest reading dict. weather: dict from weather.get_weather() or None.
    Returns a dict that always has 'ready' and a 'message'."""
    b = load()
    if b is None:
        return {"ready": False, "message": "Model not trained yet (run ml/train_models.py)."}

    now = latest["ts"]
    rows = db.readings_since(latest["node_id"], now - 20 * 60)
    r5 = _value_at(rows, now - 5 * 60)
    r15 = _value_at(rows, now - 15 * 60)
    if r5 is None:
        have = (now - rows[0]["ts"]) / 60 if rows else 0
        return {"ready": False,
                "message": f"Collecting history: need about 5 minutes of data (have {have:.0f})."}
    slope5 = (latest["temp"] - r5["temp"]) / 5.0
    slope15 = (latest["temp"] - r15["temp"]) / 15.0 if r15 else slope5

    fill = b["fill"]
    out_t = weather["temp"] if weather else fill["outside_temp"]
    out_rh = weather["rh"] if weather else fill["outside_rh"]

    local = datetime.fromtimestamp(now, ZoneInfo(config.DISPLAY_TZ))
    hour = local.hour + local.minute / 60.0
    row = feature_row(latest["temp"], latest["rh"], slope5, slope15, out_t, out_rh, hour, local.weekday())
    x = np.array([row])

    delta = float(b["linreg"].predict(x)[0])
    temp_pred = latest["temp"] + delta
    already_over = latest["temp"] > WARN_HIGH_C
    p = 1.0 if already_over else float(b["logreg"].predict_proba(x)[0, 1])
    thr = float(b["threshold"])
    return {
        "ready": True,
        "message": "" if r15 else "Using a 5-minute trend (15 minutes of history not available yet).",
        "temp_pred": round(temp_pred, 2),
        "delta": round(delta, 2),
        "p_overheat": round(p, 3),
        "threshold": round(thr, 3),
        "early_warning": bool(p >= thr) and not already_over,
        "already_over": already_over,
        "slope_5m": round(slope5, 4),
        "slope_15m": round(slope15, 4),
        "used_weather": weather is not None,
        "horizon_min": b["horizon"],
        "features": dict(zip(FEATURES, [round(v, 3) for v in row])),
    }
