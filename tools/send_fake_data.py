"""Send fake readings to your server, so you can test the dashboard and the models WITHOUT the ESP32.

Examples
  python tools/send_fake_data.py --url http://127.0.0.1:5000 --key change-me --hours 3
  python tools/send_fake_data.py --url https://your-app.onrender.com --key YOUR_KEY --hours 2 --failure
  python tools/send_fake_data.py --url ... --key ... --live            # keep posting every 30 s

--failure makes the last 40 minutes simulate an AC failure (temperature climbs), which should trigger
the forecast and the overheat early warning.
"""
import argparse
import math
import random
import time

import requests


def make_series(hours, failure, step=30):
    n = int(hours * 3600 / step)
    now = time.time()
    T, ac, rh = 23.0, False, 48.0
    out = []
    fail_start = n - int(40 * 60 / step) if failure else None
    for i in range(n):
        ts = now - (n - i) * step
        heat = 0.06 / 2                      # per 30 s step
        if fail_start is not None and i >= fail_start:
            ac = False
            heat += 0.10 / 2
        else:
            if T > 24.0:
                ac = True
            elif T < 22.2:
                ac = False
        T += heat - (0.14 / 2 if ac else 0) + random.gauss(0, 0.01)
        rh += (47 - 1.0 * (T - 23) - rh) * 0.03 + random.gauss(0, 0.1)
        out.append({"ts": round(ts, 1), "temp": round(T + random.gauss(0, 0.08), 2),
                    "rh": round(rh + random.gauss(0, 0.4), 1), "rssi": random.randint(-70, -55)})
    return out


def post(url, key, readings, node):
    for i in range(0, len(readings), 100):
        chunk = readings[i:i + 100]
        r = requests.post(url.rstrip("/") + "/api/ingest", headers={"X-API-Key": key},
                          json={"readings": [dict(x, node_id=node) for x in chunk]}, timeout=60)
        print(r.status_code, r.text.strip()[:120])
        r.raise_for_status()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--node", default="rack1")
    ap.add_argument("--hours", type=float, default=3)
    ap.add_argument("--failure", action="store_true")
    ap.add_argument("--live", action="store_true")
    a = ap.parse_args()
    post(a.url, a.key, make_series(a.hours, a.failure), a.node)
    while a.live:
        time.sleep(30)
        r = {"temp": round(23 + 1.2 * math.sin(time.time() / 600) + random.gauss(0, 0.1), 2),
             "rh": round(47 + random.gauss(0, 0.5), 1), "node_id": a.node}
        print(requests.post(a.url.rstrip("/") + "/api/ingest", headers={"X-API-Key": a.key}, json=r, timeout=60).text.strip())
