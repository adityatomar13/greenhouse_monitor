"""Run feature checks and show the results in the Blynk app.

  python tools/blynk_check.py tests   # code checks (needs trained models)
  python tools/blynk_check.py live    # checks the deployed app and sensor

Env: BLYNK_AUTH_TOKEN, BLYNK_SERVER (default blynk.cloud), APP_URL, DASHBOARD_PASSWORD
"""
import os
import subprocess
import sys
import time

import requests

# pin -> (label, pytest -k expression)
TESTS = {
    "V20": ("API", "test_api or test_auth"),
    "V21": ("Alerts", "test_alert"),
    "V22": ("ML + dashboard", "test_end_to_end"),
}


def run_tests():
    results = {}
    for pin, (label, expr) in TESTS.items():
        code = subprocess.call([sys.executable, "-m", "pytest", "-q", "tests", "-k", expr])
        results[pin] = (label, code == 0)
    return results


def get(path):
    auth = None
    if os.getenv("DASHBOARD_PASSWORD"):
        auth = (os.getenv("DASHBOARD_USER") or "admin", os.environ["DASHBOARD_PASSWORD"])
    r = requests.get(os.environ["APP_URL"].rstrip("/") + path, auth=auth, timeout=120)
    r.raise_for_status()
    return r


def passes(check):
    try:
        return bool(check())
    except Exception as e:  # noqa: BLE001
        print("check failed:", type(e).__name__, e)
        return False


def run_live():
    server = passes(lambda: get("/health").json()["ok"]
                    and get("/").ok and get("/chart/temperature.png").content[:4] == b"\x89PNG"
                    and get("/api/export.csv").text.startswith("time_local"))
    sensor = passes(lambda: time.time() - get("/api/latest").json()["reading"]["ts"] < 180)
    return {"V23": ("Server", server), "V24": ("Sensor data", sensor)}


def send_to_blynk(mode, results):
    token = os.getenv("BLYNK_AUTH_TOKEN")
    if not token:
        print("BLYNK_AUTH_TOKEN not set, skipping Blynk update")
        return
    failed = [label for label, ok in results.values() if not ok]
    text = f"{mode}: " + ("all passed" if not failed else "FAILED " + ", ".join(failed))
    params = {"token": token, "V25" if mode == "tests" else "V26": text}
    params.update({pin: int(ok) for pin, (_, ok) in results.items()})
    server = os.getenv("BLYNK_SERVER") or "blynk.cloud"
    r = requests.get(f"https://{server}/external/api/batch/update", params=params, timeout=30)
    # don't print the URL: it contains the token
    if r.status_code != 200:
        sys.exit(f"Blynk update failed: {r.status_code} {r.text[:200]}")
    print("Sent to Blynk:", text)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("tests", "live"):
        sys.exit("usage: blynk_check.py tests|live")
    results = run_tests() if mode == "tests" else run_live()
    for label, ok in results.values():
        print(("PASS " if ok else "FAIL ") + label)
    send_to_blynk(mode, results)
    sys.exit(0 if all(ok for _, ok in results.values()) else 1)
