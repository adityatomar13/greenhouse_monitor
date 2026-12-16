"""
Daily summary for greenhouse_monitor: email + Telegram.

Standard library only. Pulls today's readings from the deployed app
(/api/export.csv) plus its current status (/api/latest), builds a summary,
and sends it by email and Telegram.

Env vars
--------
  APP_URL=https://<your-app>.onrender.com
  DASHBOARD_USER=admin            (default admin)
  DASHBOARD_PASSWORD=...          (only if you set it on Render)
  NODE_ID=                        (optional; default = the app's most recent node)
  DISPLAY_TZ=Asia/Kolkata
  TEMP_WARN_HIGH=27               (match backend/config.py)
  GAS_WARN=150                    (match backend/config.py)
  EXPECTED_INTERVAL_S=30          (ESP32 posting interval)

  SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD, EMAIL_FROM, EMAIL_TO
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

Test:  python tools/daily_report.py --dry-run     (prints, sends nothing)
       python tools/daily_report.py               (sends)
"""

import base64
import csv
import io
import json
import logging
import os
import smtplib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("greenhouse.daily")

TZ = ZoneInfo(os.environ.get("DISPLAY_TZ", "Asia/Kolkata"))
TEMP_WARN = float(os.environ.get("TEMP_WARN_HIGH", "27"))
GAS_WARN = float(os.environ.get("GAS_WARN", "150"))
INTERVAL = float(os.environ.get("EXPECTED_INTERVAL_S", "30"))
GAP_LIMIT = 300  # seconds of silence after which the node counts as offline


# ------------------------------------------------------------------ fetch
def _get(path: str, params: dict | None = None, retries: int = 3) -> str:
    base = os.environ["APP_URL"].rstrip("/")
    q = dict(params or {})
    if os.environ.get("NODE_ID"):
        q["node"] = os.environ["NODE_ID"]
    url = f"{base}{path}" + (f"?{urllib.parse.urlencode(q)}" if q else "")

    req = urllib.request.Request(url)
    pw = os.environ.get("DASHBOARD_PASSWORD")
    if pw:
        user = os.environ.get("DASHBOARD_USER", "admin")
        req.add_header("Authorization", "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode())

    last = None
    for attempt in range(retries):  # Render's free tier can take 30-60 s to wake up
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read().decode("utf-8-sig")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):  # retrying will not help
                raise
            last = e
        except Exception as e:  # noqa: BLE001
            last = e
        log.warning("GET %s attempt %d failed: %s", path, attempt + 1, last)
        time.sleep(15)
    raise RuntimeError(f"GET {path} failed: {last}")


def _num(v):
    try:
        return float(v) if v not in ("", None) else None
    except ValueError:
        return None


def todays_rows():
    """Rows for today (in DISPLAY_TZ), oldest first."""
    text = _get("/api/export.csv", {"hours": 30})  # the app defaults to 6 h, so ask for more
    today = datetime.now(TZ).date()
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        ts, temp, rh = _num(r.get("epoch_utc")), _num(r.get("temp_c")), _num(r.get("rh_pct"))
        if ts is None or temp is None or rh is None:
            continue
        if datetime.fromtimestamp(ts, TZ).date() != today:
            continue
        rows.append({
            "ts": ts, "temp": temp, "rh": rh,
            "gas": _num(r.get("gas")),
            "fan_cool": _num(r.get("fan_cool")) or 0,
            "fan_exh": _num(r.get("fan_exh")) or 0,
            "fire": _num(r.get("fire")) or 0,
            "rssi": _num(r.get("rssi")),
        })
    rows.sort(key=lambda x: x["ts"])
    return rows


def current_status():
    """Server-side assessment (OK/WARNING/CRITICAL + reasons), or None."""
    try:
        d = json.loads(_get("/api/latest", retries=1))
        return d.get("status"), d.get("prediction")
    except Exception as e:  # noqa: BLE001
        log.warning("Could not get /api/latest: %s", e)
        return None, None


# ---------------------------------------------------------------- summary
def hhmm(ts):
    return datetime.fromtimestamp(ts, TZ).strftime("%H:%M")


def build_summary() -> dict:
    now = datetime.now(TZ)
    s = {"date": now.strftime("%d %b %Y"), "empty": False}
    rows = todays_rows()
    status, pred = current_status()
    s["status"], s["pred"] = status, pred
    if not rows:
        s["empty"] = True
        return s

    temps, hums = [r["temp"] for r in rows], [r["rh"] for r in rows]
    tmax = max(rows, key=lambda r: r["temp"])
    tmin = min(rows, key=lambda r: r["temp"])

    over = gas_over = fan_cool = fan_exh = offline = longest = 0.0
    for a, b in zip(rows, rows[1:]):
        gap = b["ts"] - a["ts"]
        longest = max(longest, gap)
        if gap > GAP_LIMIT:
            offline += gap
            continue
        if a["temp"] > TEMP_WARN:
            over += gap
        if a["gas"] is not None and a["gas"] >= GAS_WARN:
            gas_over += gap
        fan_cool += gap * (a["fan_cool"] == 1)
        fan_exh += gap * (a["fan_exh"] == 1)

    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    expected = max(1.0, (now - midnight).total_seconds() / INTERVAL)
    gases = [r["gas"] for r in rows if r["gas"] is not None]
    rssis = [r["rssi"] for r in rows if r["rssi"] is not None]
    fires = [r for r in rows if r["fire"] == 1]

    s.update(
        count=len(rows),
        coverage=min(100.0, 100 * len(rows) / expected),
        temp_avg=sum(temps) / len(temps),
        temp_max=(tmax["temp"], hhmm(tmax["ts"])),
        temp_min=(tmin["temp"], hhmm(tmin["ts"])),
        hum_avg=sum(hums) / len(hums), hum_min=min(hums), hum_max=max(hums),
        over_min=over / 60, gas_over_min=gas_over / 60,
        gas_max=max(gases) if gases else None,
        fan_cool_min=fan_cool / 60, fan_exh_min=fan_exh / 60,
        offline_min=offline / 60, longest_gap_min=longest / 60,
        fire_count=len(fires), fire_first=hhmm(fires[0]["ts"]) if fires else None,
        rssi_avg=sum(rssis) / len(rssis) if rssis else None,
        first=hhmm(rows[0]["ts"]), last=hhmm(rows[-1]["ts"]),
    )
    return s


def verdict(s: dict) -> str:
    if s["empty"]:
        return "NO DATA received today. Check the ESP32, Wi-Fi and the server."
    if s["fire_count"]:
        return f"FIRE ALERT was raised by the sensor node today (first at {s['fire_first']})."
    if s["over_min"] > 0:
        return f"Temperature was above {TEMP_WARN:g} °C for about {s['over_min']:.0f} min."
    if s["gas_over_min"] > 0:
        return f"Smoke/gas was above the warning level for about {s['gas_over_min']:.0f} min."
    if s["offline_min"] > 30:
        return f"Node was silent for about {s['offline_min']:.0f} min today."
    return "All normal today."


def format_text(s: dict) -> str:
    lines = [f"Greenhouse daily summary - {s['date']}", "", verdict(s)]
    if s.get("status"):
        st = s["status"]
        lines += ["", f"Current status: {st['name']}"] + [f"  - {r}" for r in st["reasons"]]
    if s["empty"]:
        return "\n".join(lines)
    lines += [
        "",
        f"Temperature: avg {s['temp_avg']:.1f} °C | max {s['temp_max'][0]:.1f} °C at {s['temp_max'][1]} | min {s['temp_min'][0]:.1f} °C at {s['temp_min'][1]}",
        f"Humidity: avg {s['hum_avg']:.0f}% | range {s['hum_min']:.0f}-{s['hum_max']:.0f}%",
        f"Time above {TEMP_WARN:g} °C: {s['over_min']:.0f} min",
    ]
    if s["gas_max"] is not None:
        lines.append(f"Smoke/gas: peak {s['gas_max']:.0f} (warn at {GAS_WARN:g}), above warn {s['gas_over_min']:.0f} min")
    lines += [
        f"Fans on: cooling {s['fan_cool_min']:.0f} min, exhaust {s['fan_exh_min']:.0f} min",
        f"Readings: {s['count']} ({s['coverage']:.0f}% of expected), first {s['first']}, last {s['last']}",
        f"Offline: {s['offline_min']:.0f} min (longest gap {s['longest_gap_min']:.0f} min)",
    ]
    if s["rssi_avg"] is not None:
        lines.append(f"Wi-Fi signal: avg {s['rssi_avg']:.0f} dBm")
    p = s.get("pred")
    if p and p.get("ready"):
        lines.append(f"ML overheat risk now: {p['p_overheat'] * 100:.0f}% within {p['horizon_min']} min")
    return "\n".join(lines)


def format_html(s: dict) -> str:
    text = format_text(s).replace("&", "&amp;").replace("<", "&lt;")
    return f'<pre style="font-family:Menlo,Consolas,monospace;font-size:14px">{text}</pre>'


# ------------------------------------------------------------------ send
def send_email(subject: str, text: str, html: str) -> None:
    host = os.environ["SMTP_HOST"]
    port = int(os.environ.get("SMTP_PORT") or "587")
    user = os.environ["SMTP_USER"]
    recipients = [r.strip() for r in os.environ["EMAIL_TO"].split(",") if r.strip()]

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("EMAIL_FROM") or user
    msg["To"] = ", ".join(recipients)
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")

    server = smtplib.SMTP_SSL(host, port, timeout=30) if port == 465 else smtplib.SMTP(host, port, timeout=30)
    with server:
        if port != 465:
            server.starttls()
        server.login(user, os.environ["SMTP_PASSWORD"])
        server.send_message(msg)
    log.info("Email sent to %s", recipients)


def send_telegram(text: str) -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text[:4000]}).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=30) as r:
        if not json.load(r).get("ok"):
            raise RuntimeError("Telegram rejected the message")
    log.info("Telegram message sent")


def main() -> int:
    try:
        summary = build_summary()
    except Exception:
        log.exception("Could not build summary")
        summary = {"date": datetime.now(TZ).strftime("%d %b %Y"), "empty": True, "status": None, "pred": None}
        summary["fetch_failed"] = True

    text, html = format_text(summary), format_html(summary)
    if summary.get("fetch_failed"):
        text += "\n\n(The report script could not reach the app. It may be down.)"
    if "--dry-run" in sys.argv:
        print(text)
        return 0

    subject = f"Greenhouse summary - {summary['date']}"
    failed = 0
    for name, fn in (("email", lambda: send_email(subject, text, html)),
                     ("telegram", lambda: send_telegram(text))):
        try:
            fn()
        except Exception:
            failed += 1
            log.exception("Failed to send %s", name)
    return 1 if failed == 2 else 0


if __name__ == "__main__":
    sys.exit(main())
