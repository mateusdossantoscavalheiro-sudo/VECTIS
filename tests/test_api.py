"""API integration tests for VECTIS v2.0 (Auth, CRUD, Config, Scenarios, Capacitor, ROI)."""

from pathlib import Path

from fastapi.testclient import TestClient

from dashboard import app as app_module
from dashboard import auth
from engine import database


def test_api_v2_full_flow(tmp_path: Path, monkeypatch) -> None:
    energy_db = tmp_path / "energy.db"
    auth_db = tmp_path / "auth.db"
    database.init_energy_db(energy_db)
    auth.init_auth_db(auth_db)
    auth.reset_rate_limits()

    monkeypatch.setattr(database, "DEFAULT_ENERGY_DB", str(energy_db))
    monkeypatch.setattr(auth, "DEFAULT_AUTH_DB", str(auth_db))

    client = TestClient(app_module.app)

    assert client.get("/health").status_code == 200
    assert client.get("/api/v1/energy/overview").status_code == 401

    # Initially test with VIGILIA offline -> scenario/spike must return 503
    monkeypatch.setattr(
        app_module,
        "get_vigilia_snapshot",
        lambda: {"available": True, "live": False, "online_count": 0, "total_rows": 0, "db_path": "", "devices": {}},
    )
    assert client.post("/api/v1/auth/setup", json={"username": "admin", "password": "Password123!"}).status_code == 200
    assert client.post("/api/v1/auth/login", json={"username": "admin", "password": "Password123!"}).status_code == 200

    ov_off = client.get("/api/v1/energy/overview")
    assert ov_off.status_code == 200
    assert ov_off.json()["vigilia"]["live"] is False
    assert ov_off.json()["operating"] is False
    assert ov_off.json()["simulation_active"] is False
    assert ov_off.json()["totals"]["active_power_kw"] == 0.0
    # Simulation scenarios are locked (403); Peak Spike returns 503 while VIGILIA is offline and sim is OFF
    assert client.post("/api/v1/simulation/scenario", json={"scenario": "OVERLOAD"}).status_code == 403
    assert client.post("/api/v1/loadshed/spike").status_code == 503

    # Now simulate VIGILIA ONLINE
    monkeypatch.setattr(
        app_module,
        "get_vigilia_snapshot",
        lambda: {
            "available": True,
            "live": True,
            "online_count": 1,
            "total_rows": 10,
            "db_path": "mock.db",
            "devices": {
                "press_01": {
                    "device_id": "press_01",
                    "status": "RUN",
                    "telemetry_status": "RUN",
                    "online_state": "ONLINE",
                    "temperature_c": 49.0,
                    "vibration_mm_s": 2.1,
                    "cycle_time_ms": 1800,
                }
            },
        },
    )

    # Overview & Config
    ov = client.get("/api/v1/energy/overview")
    assert ov.status_code == 200
    body = ov.json()
    assert len(body["assets"]) == 4
    assert body["vigilia"]["live"] is True
    assert "financial" in body and "advice" in body

    cfg_put = client.put("/api/v1/config", json={"contract_limit_kw": 200.0, "simulated_period": "PEAK"})
    assert cfg_put.status_code == 200
    assert cfg_put.json()["config"]["contract_limit_kw"] == 200.0

    # Assets CRUD
    create_res = client.post(
        "/api/v1/assets",
        json={
            "asset_id": "compressor_01",
            "name": "Air Compressor 01",
            "rated_power_kw": 45.0,
            "nominal_voltage_v": 380.0,
            "motor_class": "IE2",
            "priority_tier": "SHEDDABLE",
            "duty_state": "RUN",
            "load_factor_pct": 90.0,
            "power_factor_nominal": 0.85,
        },
    )
    assert create_res.status_code == 201

    upd_res = client.put("/api/v1/assets/compressor_01", json={"rated_power_kw": 55.0, "duty_state": "IDLE"})
    assert upd_res.status_code == 200
    assert upd_res.json()["asset"]["rated_power_kw"] == 55.0
    assert upd_res.json()["asset"]["duty_state"] == "IDLE"

    # Capacitor bank and Peak Spike allowed while VIGILIA is live; scenarios remain locked until Simulation Mode
    assert client.post("/api/v1/simulation/capacitor", json={"kvar": 30.0, "auto": False}).status_code == 200
    assert client.post("/api/v1/loadshed/spike").status_code == 200
    assert client.post("/api/v1/simulation/scenario", json={"scenario": "OVERLOAD"}).status_code == 403

    # Explicitly disable VIGILIA sync and enable Simulation Mode -> unlocks scenario & spike
    sim_cfg = client.put("/api/v1/config", json={"vigilia_sync_enabled": False, "simulation_mode": True})
    assert sim_cfg.status_code == 200
    assert sim_cfg.json()["config"]["vigilia_sync_enabled"] == 0
    assert sim_cfg.json()["config"]["simulation_mode"] == 1
    assert client.post("/api/v1/simulation/scenario", json={"scenario": "OVERLOAD"}).status_code == 200
    assert client.post("/api/v1/loadshed/spike").status_code == 200

    # Re-enabling VIGILIA sync automatically forces simulation_mode=0
    resync = client.put("/api/v1/config", json={"vigilia_sync_enabled": True})
    assert resync.json()["config"]["simulation_mode"] == 0

    # Audit & Windows
    assert client.get("/api/v1/energy/windows").status_code == 200
    assert client.get("/api/v1/energy/events").status_code == 200
    audit = client.get("/api/v1/audit")
    assert audit.status_code == 200
    assert len(audit.json()["logs"]) >= 4

    # Delete asset
    assert client.delete("/api/v1/assets/compressor_01").status_code == 200

    # ROI
    roi = client.post("/api/v1/roi/motor-upgrade", json={"asset_id": "press_01", "target_class": "IE4", "annual_hours": 4000})
    assert roi.status_code == 200
    assert roi.json()["annual_kwh_saved"] > 0
