"""Feature checks, grouped by name prefix so tools/blynk_check.py can report each group."""
import time

from tests.test_smoke import H, client  # noqa: F401  (reuse the fixture)


def _send(client, node, **values):
    body = {"node_id": node, "temp": 23.0, "rh": 50.0, **values}
    r = client.post("/api/ingest", headers=H, json=body)
    assert r.status_code == 200, r.get_json()


def _status(client, node):
    return client.get(f"/api/latest?node={node}").get_json()["status"]


def test_api_saves_sensor_fields(client):
    _send(client, "n1", gas=42, fan_cool=1, fan_exh=0, fire=0)
    r = client.get("/api/latest?node=n1").get_json()["reading"]
    assert (r["gas"], r["fan_cool"], r["fan_exh"], r["fire"]) == (42, 1, 0, 0)


def test_api_rejects_wrong_key(client):
    r = client.post("/api/ingest", headers={"X-API-Key": "wrong"}, json={"temp": 23, "rh": 50})
    assert r.status_code == 401


def test_alert_fire_is_critical(client):
    _send(client, "fire", fire=1, gas=1500)
    assert _status(client, "fire")["name"] == "CRITICAL"


def test_alert_gas_warns(client):
    _send(client, "gas", gas=300)
    assert any("Smoke/gas" in x for x in _status(client, "gas")["reasons"])


def test_alert_high_temperature_is_critical(client):
    _send(client, "hot", temp=35)
    assert _status(client, "hot")["name"] == "CRITICAL"


def test_alert_silent_node(client):
    _send(client, "old", ts=time.time() - 600)
    assert any("silent" in x for x in _status(client, "old")["reasons"])
