"""Unit tests for the 15-minute demand window forecaster and load shedding logic."""

from engine.demand_controller import evaluate_demand_window, project_demand_kw


def test_project_demand_exact_constant_load() -> None:
    # Constant 100 kW for 15 min: after 7.5 min, accumulated is 12.5 kWh
    d_proj = project_demand_kw(accumulated_kwh=12.5, instantaneous_kw=100.0, elapsed_minutes=7.5)
    assert abs(d_proj - 100.0) < 1e-6


def test_evaluate_demand_ok() -> None:
    assets = [
        {"asset_id": "press_01", "rated_power_kw": 75.0, "priority_tier": "CRITICAL", "is_shed": 0},
        {"asset_id": "conveyor_01", "rated_power_kw": 11.0, "priority_tier": "SHEDDABLE", "is_shed": 0},
    ]
    ev = evaluate_demand_window(
        window_id="2026-12-28T15:30Z",
        elapsed_minutes=5.0,
        accumulated_kwh=7.0,
        instantaneous_kw=85.0,
        contract_limit_kw=130.0,
        assets=assets,
    )
    assert ev.status == "OK"
    assert ev.penalty_risk is False
    assert ev.recommended_shed_asset is None


def test_evaluate_demand_warning_recommends_sheddable() -> None:
    assets = [
        {"asset_id": "press_01", "rated_power_kw": 75.0, "priority_tier": "CRITICAL", "is_shed": 0},
        {"asset_id": "conveyor_01", "rated_power_kw": 11.0, "priority_tier": "SHEDDABLE", "is_shed": 0},
    ]
    ev = evaluate_demand_window(
        window_id="2026-12-28T15:30Z",
        elapsed_minutes=7.5,
        accumulated_kwh=15.0,
        instantaneous_kw=126.0,
        contract_limit_kw=130.0,
        assets=assets,
    )
    assert ev.status == "WARNING"
    assert ev.penalty_risk is True
    assert ev.recommended_shed_asset == "conveyor_01"


def test_evaluate_demand_exceeded() -> None:
    ev = evaluate_demand_window(
        window_id="2026-12-28T15:30Z",
        elapsed_minutes=7.5,
        accumulated_kwh=17.5,
        instantaneous_kw=140.0,
        contract_limit_kw=130.0,
        assets=[],
    )
    assert ev.status == "EXCEEDED"
    assert ev.penalty_risk is True
