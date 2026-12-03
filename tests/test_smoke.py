"""Run with:  python -m pytest -q   (from the project root, after python ml/train_models.py)"""
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY", "testkey")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("DATABASE_URL", "")
    for m in [m for m in list(sys.modules) if m == "backend" or m.startswith("backend.")]:
        del sys.modules[m]
    from backend import app as appmod, weather
    weather._cache.update({"fetched": time.time(), "data": {
        "ts": time.time(), "temp": 31.0, "rh": 55.0, "stale": False, "fetched_at": time.time(),
        "hourly": {"ts": [time.time() + 3600 * i for i in range(24)], "temp": [30 - i * 0.2 for i in range(24)],
                   "rh": [50] * 24, "rain_prob": [10] * 24}}})
    return appmod.app.test_client()


H = {"X-API-Key": "testkey"}


def test_auth_and_validation(client):
    assert client.post("/api/ingest", json={"temp": 24, "rh": 50}).status_code == 401
    assert client.post("/api/ingest", headers=H, json={"temp": 999, "rh": 50}).status_code == 400
    assert client.post("/api/ingest", headers=H, json={"temp": "x", "rh": 50}).status_code == 400
    assert client.post("/api/ingest", headers=H, json={"temp": 24, "rh": 50}).status_code == 200


def test_end_to_end(client):
    import send_fake_data as sf
    r = client.post("/api/ingest", headers=H, json={"readings": sf.make_series(2, True)})
    assert r.status_code == 200 and r.get_json()["saved"] > 100
    j = client.get("/api/latest").get_json()
    assert j["reading"]["temp"] > 24
    assert j["prediction"]["ready"] is True
    assert j["status"]["name"] in ("OK", "WARNING", "CRITICAL")
    for name in ("temperature", "humidity", "envelope", "hourly", "forecast"):
        resp = client.get(f"/chart/{name}.png?hours=2")
        assert resp.status_code == 200 and resp.data[:4] == b"\x89PNG"
    assert client.get("/").status_code == 200
    assert client.get("/model").status_code == 200
    assert b"time_local" in client.get("/api/export.csv").data
