"""Greenhouse monitor: ingest API, weather, ML prediction and a dashboard with matplotlib charts."""
import csv
import io
import math
import time
from datetime import datetime
from functools import wraps
from zoneinfo import ZoneInfo

from flask import Flask, Response, abort, jsonify, render_template, request

from . import alerts, charts, config, db, ml_service, weather
from .features import dew_point

app = Flask(__name__)
db.init_db()

_chart_cache = {}
CHART_TTL_S = 15
_last_prune = [0.0]

# Gas level (counts above the node's clean-air baseline) that counts as "a little smoke/gas".
# Matches GAS_LITTLE_ON in the ESP32 sketch. Override by adding GAS_WARN to config.py.
GAS_WARN = getattr(config, "GAS_WARN", 150)


# ----------------------------------------------------------------------------- helpers
def _local(ts):
    return datetime.fromtimestamp(ts, ZoneInfo(config.DISPLAY_TZ))


def _fmt_ago(sec):
    sec = int(sec)
    if sec < 90:
        return f"{sec} s ago"
    if sec < 5400:
        return f"{sec // 60} min ago"
    return f"{sec // 3600} h ago"


def assess(latest, pred, now):
    """Turn the latest reading into a status level + human readable reasons."""
    reasons, level = [], 0   # 0 ok, 1 warning, 2 critical

    def bump(lv, msg):
        nonlocal level
        level = max(level, lv)
        reasons.append(msg)

    age = now - latest["ts"]
    if age > config.OFFLINE_AFTER_S:
        bump(1, f"Node silent for {_fmt_ago(age)} (possible Wi-Fi or power problem)")

    # fire / smoke reported by the ESP32 (MQ-2 + rapid temperature rise)
    if latest.get("fire"):
        bump(2, "FIRE ALERT: rapid smoke and heat rise detected by the sensor node")
    gas = latest.get("gas")
    if gas is not None and gas >= GAS_WARN and not latest.get("fire"):
        bump(1, f"Smoke/gas level {gas} is above the warning level ({GAS_WARN})")

    t, rh, dp = latest["temp"], latest["rh"], latest["dew_point"]
    if t > config.TEMP_CRIT_HIGH:
        bump(2, f"Temperature {t:.1f} °C is above the critical limit ({config.TEMP_CRIT_HIGH:.0f} °C)")
    elif t > config.TEMP_WARN_HIGH:
        bump(1, f"Temperature {t:.1f} °C is above the warning limit ({config.TEMP_WARN_HIGH:.0f} °C)")
    elif t < config.TEMP_WARN_LOW:
        bump(1, f"Temperature {t:.1f} °C is below {config.TEMP_WARN_LOW:.0f} °C")
    if rh > config.RH_CRIT_HIGH or rh < config.RH_CRIT_LOW:
        bump(2, f"Humidity {rh:.0f} % is far outside the safe range")
    elif rh > config.RH_WARN_HIGH:
        bump(1, f"Humidity {rh:.0f} % is above {config.RH_WARN_HIGH:.0f} % (condensation/corrosion risk)")
    elif rh < config.RH_WARN_LOW:
        bump(1, f"Humidity {rh:.0f} % is below {config.RH_WARN_LOW:.0f} % (static discharge risk)")
    if dp is not None and not (config.DEW_LOW <= dp <= config.DEW_HIGH):
        bump(1, f"Dew point {dp:.1f} °C is outside {config.DEW_LOW}-{config.DEW_HIGH} °C")
    if pred and pred.get("ready") and pred.get("early_warning"):
        bump(1, f"ML early warning: {pred['p_overheat'] * 100:.0f}% chance of passing "
                f"{config.TEMP_WARN_HIGH:.0f} °C within {pred['horizon_min']} min")
    name = ["OK", "WARNING", "CRITICAL"][level]
    return {"level": level, "name": name, "reasons": reasons or ["All readings are within range."]}


def _snapshot(node):
    """Everything the dashboard and /api/latest need, computed once."""
    latest = db.latest_reading(node)
    if not latest:
        return None
    now = time.time()
    w = weather.get_weather()
    pred = ml_service.predict_for(latest, w)
    status = assess(latest, pred, now)
    return {"latest": latest, "weather": w, "pred": pred, "status": status, "now": now}


def _node():
    node = request.args.get("node")
    if node:
        return node[:32]
    row = db.latest_reading()
    return row["node_id"] if row else config.DEFAULT_NODE


def _hours():
    try:
        return min(max(float(request.args.get("hours", 6)), 0.25), 24 * 30)
    except ValueError:
        return 6.0


# ----------------------------------------------------------------------------- optional login
@app.before_request
def _protect():
    if not config.DASHBOARD_PASSWORD:
        return
    if request.endpoint in ("health", "ingest", "static"):
        return
    auth = request.authorization
    if not auth or auth.username != config.DASHBOARD_USER or auth.password != config.DASHBOARD_PASSWORD:
        return Response("Login required", 401, {"WWW-Authenticate": 'Basic realm="Greenhouse monitor"'})


# ----------------------------------------------------------------------------- API
@app.get("/health")
def health():
    return jsonify(ok=True, model=ml_service.available())


def _opt_int(item, key, lo, hi):
    """Optional integer field, clamped to lo..hi. Missing or invalid -> None."""
    v = item.get(key)
    if v is None:
        return None
    try:
        v = int(float(v))
    except (TypeError, ValueError):
        return None
    return max(lo, min(hi, v))


def _clean_reading(item, now):
    try:
        temp, rh = float(item["temp"]), float(item["rh"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("temp and rh are required numbers")
    if not (math.isfinite(temp) and math.isfinite(rh)):
        raise ValueError("temp/rh must be finite")
    if not -40 <= temp <= 85:
        raise ValueError("temp out of range (-40..85)")
    if not 0 <= rh <= 100:
        raise ValueError("rh out of range (0..100)")
    ts = now
    if item.get("ts") is not None:
        ts = float(item["ts"])
        if not (now - 7 * 86400 <= ts <= now + 60):
            raise ValueError("ts must be epoch seconds within the last 7 days")
    node = str(item.get("node_id") or config.DEFAULT_NODE)[:32]
    rssi = item.get("rssi")
    rssi = int(rssi) if rssi is not None else None
    extra = {
        "gas": _opt_int(item, "gas", 0, 4095),
        "fan_cool": _opt_int(item, "fan_cool", 0, 1),
        "fan_exh": _opt_int(item, "fan_exh", 0, 1),
        "fire": _opt_int(item, "fire", 0, 1),
    }
    return node, ts, temp, rh, float(dew_point(temp, rh)), rssi, extra


@app.post("/api/ingest")
def ingest():
    if not config.API_KEY:
        return jsonify(error="API_KEY is not configured on the server"), 503
    if request.headers.get("X-API-Key", "") != config.API_KEY:
        return jsonify(error="invalid API key"), 401
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="send a JSON object"), 400
    items = data.get("readings") if isinstance(data.get("readings"), list) else [data]
    if len(items) > 500:
        return jsonify(error="max 500 readings per request"), 400
    now, saved = time.time(), 0
    newest = {}                              # node_id -> newest reading in this request
    try:
        for item in items:
            node, ts, temp, rh, dp, rssi, extra = _clean_reading(item, now)
            saved += db.insert_reading(node, ts, temp, rh, dp, rssi, **extra) or 0
            if node not in newest or ts >= newest[node]["ts"]:
                newest[node] = {"node_id": node, "ts": ts, "temp": temp, "rh": rh, "dew_point": dp, **extra}
    except ValueError as e:
        return jsonify(error=str(e), saved=saved), 400
    if now - _last_prune[0] > 3600:          # delete old rows at most once an hour
        _last_prune[0] = now
        db.prune(config.RETENTION_DAYS)
    for reading in newest.values():
        try:                                 # an alert problem must never fail the upload
            alerts.check(reading, assess(reading, None, now))
        except Exception:
            app.logger.exception("Alert check failed")
    return jsonify(ok=True, saved=saved)


@app.get("/api/latest")
def api_latest():
    snap = _snapshot(_node())
    if not snap:
        return jsonify(error="no data yet"), 404
    return jsonify(reading=snap["latest"], status=snap["status"], prediction=snap["pred"],
                   weather={k: snap["weather"][k] for k in ("temp", "rh", "stale")} if snap["weather"] else None)


@app.get("/api/readings")
def api_readings():
    rows = db.readings_since(_node(), time.time() - _hours() * 3600, limit=20000)
    return jsonify(rows)


def _blank(v, fmt="{}"):
    return "" if v is None else fmt.format(v)


@app.get("/api/export.csv")
def export_csv():
    rows = db.readings_since(_node(), time.time() - _hours() * 3600, limit=100000)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["time_local", "epoch_utc", "node_id", "temp_c", "rh_pct", "dew_point_c", "rssi",
                "gas", "fan_cool", "fan_exh", "fire"])
    for r in rows:
        w.writerow([_local(r["ts"]).strftime("%Y-%m-%d %H:%M:%S"), f"{r['ts']:.0f}", r["node_id"],
                    f"{r['temp']:.2f}", f"{r['rh']:.1f}",
                    f"{r['dew_point']:.2f}" if r["dew_point"] is not None else "",
                    r["rssi"] if r["rssi"] is not None else "",
                    _blank(r.get("gas")), _blank(r.get("fan_cool")),
                    _blank(r.get("fan_exh")), _blank(r.get("fire"))])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=greenhouse_readings.csv"})


# ----------------------------------------------------------------------------- charts
CHARTS = ("temperature", "humidity", "envelope", "hourly", "forecast")


@app.get("/chart/<name>.png")
def chart(name):
    if name not in CHARTS:
        abort(404)
    node, hours = _node(), _hours()
    key = (name, node, hours)
    hit = _chart_cache.get(key)
    if hit and time.time() - hit[0] < CHART_TTL_S:
        return Response(hit[1], mimetype="image/png")

    now = time.time()
    if name == "temperature":
        rows = db.readings_since(node, now - hours * 3600)
        wrows = db.weather_since(now - hours * 3600)
        pred = None
        if rows:
            pred = ml_service.predict_for(rows[-1], weather.get_weather())
        png = charts.temp_chart(rows, wrows, pred, hours)
    elif name == "humidity":
        png = charts.humidity_chart(db.readings_since(node, now - hours * 3600), hours)
    elif name == "envelope":
        png = charts.envelope_chart(db.readings_since(node, now - 24 * 3600))
    elif name == "hourly":
        png = charts.hourly_chart(db.readings_since(node, now - 30 * 86400, limit=50000))
    else:
        png = charts.forecast_chart(weather.get_weather())
    if len(_chart_cache) > 60:
        _chart_cache.clear()
    _chart_cache[key] = (now, png)
    return Response(png, mimetype="image/png")


# ----------------------------------------------------------------------------- pages
@app.get("/")
def dashboard():
    node, hours = _node(), _hours()
    snap = _snapshot(node)
    recent = []
    if snap:
        for r in db.last_n(node, 15):
            recent.append({"time": _local(r["ts"]).strftime("%H:%M:%S"), "temp": r["temp"], "rh": r["rh"],
                           "dew": r["dew_point"], "rssi": r["rssi"],
                           "gas": r.get("gas"), "fan_cool": r.get("fan_cool"),
                           "fan_exh": r.get("fan_exh"), "fire": r.get("fire")})
    return render_template("dashboard.html", snap=snap, node=node, hours=hours, recent=recent,
                           cfg=config, t=int(time.time()),
                           last_seen=_fmt_ago(snap["now"] - snap["latest"]["ts"]) if snap else None,
                           model_ready=ml_service.available())


@app.get("/model")
def model_page():
    return render_template("model.html", m=ml_service.metrics(), cfg=config, t=int(time.time()))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
