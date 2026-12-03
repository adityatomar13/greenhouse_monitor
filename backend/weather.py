"""Outside weather from Open-Meteo (free, no API key). Cached so we do not call it on every reading."""
import threading
import time

import requests

from . import config, db

_cache = {"fetched": 0.0, "data": None}
_lock = threading.Lock()
URL = "https://api.open-meteo.com/v1/forecast"


def _fetch():
    params = {
        "latitude": config.WEATHER_LAT,
        "longitude": config.WEATHER_LON,
        "current": "temperature_2m,relative_humidity_2m",
        "hourly": "temperature_2m,relative_humidity_2m,precipitation_probability",
        "forecast_days": 2,
        "timezone": "GMT",
        "timeformat": "unixtime",
    }
    r = requests.get(URL, params=params, timeout=8)
    r.raise_for_status()
    j = r.json()
    cur = j["current"]
    data = {
        "ts": float(cur["time"]),
        "temp": float(cur["temperature_2m"]),
        "rh": float(cur["relative_humidity_2m"]),
        "hourly": {
            "ts": [float(x) for x in j["hourly"]["time"]],
            "temp": j["hourly"]["temperature_2m"],
            "rh": j["hourly"]["relative_humidity_2m"],
            "rain_prob": j["hourly"].get("precipitation_probability", []),
        },
        "fetched_at": time.time(),
        "stale": False,
    }
    return data


def get_weather(force=False):
    """Return the cached weather dict, refreshing when older than WEATHER_TTL_S.
    On failure returns the last good data marked stale, or None if we never had any."""
    with _lock:
        age = time.time() - _cache["fetched"]
        if not force and _cache["data"] is not None and age < config.WEATHER_TTL_S:
            return _cache["data"]
        # Do not hammer the API when it is failing: retry at most every 60 s.
        if _cache["data"] is None and age < 60 and _cache["fetched"] > 0:
            return None
        try:
            data = _fetch()
            _cache["data"], _cache["fetched"] = data, time.time()
            try:
                db.insert_weather(data["ts"], data["temp"], data["rh"])
            except Exception:
                pass
            return data
            except Exception:
            _cache["fetched"] = time.time() - config.WEATHER_TTL_S + 60  # retry in about 1 minute
            if _cache["data"] is not None:
                _cache["data"]["stale"] = True
            return _cache["data"]
    
