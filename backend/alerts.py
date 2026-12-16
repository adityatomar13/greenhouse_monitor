"""Instant alerts (Telegram + email) for greenhouse_monitor. Standard library only.

Called from /api/ingest. Sends a message when a node reports a CRITICAL status
(which includes the ESP32 fire alarm), at most once per cooldown period, and
sends one "back to normal" message after the node has been clear for a while.

Env vars (set them on Render, not in code):
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
  SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD, EMAIL_FROM, EMAIL_TO
  ALERTS_ENABLED=1            set to 0 to switch alerts off
  ALERT_COOLDOWN_S=900        minimum seconds between alerts per node
  ALERT_RECOVERY_AFTER_S=300  node must stay non-critical this long before "back to normal"
"""
import json
import logging
import os
import smtplib
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from . import config

log = logging.getLogger("greenhouse.alerts")

COOLDOWN_S = float(os.environ.get("ALERT_COOLDOWN_S", "900"))
RECOVERY_AFTER_S = float(os.environ.get("ALERT_RECOVERY_AFTER_S", "300"))
STALE_AFTER_S = 300          # ignore replayed/buffered readings older than this

_lock = threading.Lock()
_state = {}                  # node_id -> {"last_sent", "last_crit", "active"}


def _when(ts):
    return datetime.fromtimestamp(ts, ZoneInfo(config.DISPLAY_TZ)).strftime("%d %b %H:%M:%S")


def _readings_line(r):
    parts = [f"Temp {r['temp']:.1f} °C", f"Humidity {r['rh']:.0f}%"]
    if r.get("gas") is not None:
        parts.append(f"Gas {r['gas']}")
    return " | ".join(parts)


def _alert_message(r, status):
    title = "FIRE ALERT" if r.get("fire") else "CRITICAL"
    subject = f"Greenhouse {title} - node {r['node_id']}"
    lines = [f"{title} at {_when(r['ts'])}", f"Node: {r['node_id']}", _readings_line(r), ""]
    lines += [f"- {x}" for x in status["reasons"]]
    return subject, "\n".join(lines)


def _recovery_message(r):
    subject = f"Greenhouse back to normal - node {r['node_id']}"
    return subject, f"Back to normal at {_when(r['ts'])}\nNode: {r['node_id']}\n{_readings_line(r)}"


def _send_telegram(text):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000]}).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=20) as r:
        if not json.load(r).get("ok"):
            raise RuntimeError("Telegram rejected the message")


def _send_email(subject, text):
    host, user, to = os.environ.get("SMTP_HOST"), os.environ.get("SMTP_USER"), os.environ.get("EMAIL_TO")
    password = os.environ.get("SMTP_PASSWORD")
    if not (host and user and to and password):
        return
    port = int(os.environ.get("SMTP_PORT") or "587")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("EMAIL_FROM") or user
    msg["To"] = ", ".join(x.strip() for x in to.split(",") if x.strip())
    msg.set_content(text)
    server = smtplib.SMTP_SSL(host, port, timeout=20) if port == 465 else smtplib.SMTP(host, port, timeout=20)
    with server:
        if port != 465:
            server.starttls()
        server.login(user, password)
        server.send_message(msg)


def _send_all(subject, text):
    for name, fn in (("telegram", lambda: _send_telegram(f"{subject}\n\n{text}")),
                     ("email", lambda: _send_email(subject, text))):
        try:
            fn()
        except Exception:
            log.exception("Alert via %s failed", name)


def check(latest, status):
    """latest: reading dict (node_id, ts, temp, rh, gas, fire...). status: result of assess()."""
    if os.environ.get("ALERTS_ENABLED", "1") == "0":
        return
    now = time.time()
    if now - latest["ts"] > STALE_AFTER_S:
        return
    node = latest["node_id"]
    critical = status["level"] >= 2
    msg = None
    with _lock:
        st = _state.setdefault(node, {"last_sent": 0.0, "last_crit": 0.0, "active": False})
        if critical:
            st["last_crit"] = now
            if now - st["last_sent"] >= COOLDOWN_S:
                st["last_sent"], st["active"] = now, True
                msg = _alert_message(latest, status)
        elif st["active"] and now - st["last_crit"] >= RECOVERY_AFTER_S:
            st["active"] = False
            msg = _recovery_message(latest)
    if msg:  # send in the background so the ESP32's request is not delayed
        threading.Thread(target=_send_all, args=msg, daemon=True).start()
