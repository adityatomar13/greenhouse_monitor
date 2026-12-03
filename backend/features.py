"""Feature definitions shared by training (ml/) and serving (backend/).

Keeping ONE definition here prevents the classic bug where the model is trained on
features computed one way and served features computed another way.
"""
import numpy as np

# Order matters: the models are trained on columns in exactly this order.
FEATURES = [
    "temp",          # current room temperature, deg C
    "rh",            # current relative humidity, %
    "dew_point",     # deg C (Magnus formula)
    "slope_5m",      # temperature change per minute over the last 5 minutes
    "slope_15m",     # temperature change per minute over the last 15 minutes
    "outside_temp",  # from the weather API
    "outside_rh",    # from the weather API
    "delta_out",     # outside_temp - temp
    "hour_sin",      # time of day, encoded on a circle so 23:59 is next to 00:00
    "hour_cos",
    "is_weekend",
]

WARN_HIGH_C = 27.0   # the logistic model predicts "will the room cross this within HORIZON_MIN?"
HORIZON_MIN = 15


def dew_point(t, rh):
    """Magnus formula. Works on floats and numpy arrays. t in deg C, rh in %."""
    a, b = 17.62, 243.12
    rh = np.clip(rh, 1.0, 100.0)
    g = np.log(rh / 100.0) + a * t / (b + t)
    return b * g / (a - g)


def time_features(hour_float, weekday):
    """hour_float: 0..24 (local time), weekday: 0=Mon..6=Sun. Returns sin, cos, is_weekend."""
    ang = 2.0 * np.pi * np.asarray(hour_float, dtype=float) / 24.0
    wk = np.where(np.asarray(weekday) >= 5, 1.0, 0.0)
    return np.sin(ang), np.cos(ang), wk


def feature_row(temp, rh, slope_5m, slope_15m, outside_temp, outside_rh, hour_float, weekday):
    """Build one feature vector (list) in FEATURES order, used when serving live data."""
    hs, hc, wk = time_features(hour_float, weekday)
    return [
        float(temp),
        float(rh),
        float(dew_point(temp, rh)),
        float(slope_5m),
        float(slope_15m),
        float(outside_temp),
        float(outside_rh),
        float(outside_temp - temp),
        float(hs),
        float(hc),
        float(wk),
    ]
