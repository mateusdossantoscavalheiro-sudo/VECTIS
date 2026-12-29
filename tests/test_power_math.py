"""Unit tests for three-phase power math, capacitor compensation, ANEEL penalties, and motor ROI."""

import math

from engine.efficiency_roi import (
    apply_capacitor_compensation,
    calculate_capacitor_bank_kvar,
    calculate_demand_penalty_brl,
    calculate_motor_upgrade_roi,
    calculate_reactive_penalty_brl,
)
from engine.substation_sim import compute_power_triangle, simulate_asset_reading


def test_power_triangle_consistency() -> None:
    p, q, s = compute_power_triangle(voltage_v=380.0, current_a=100.0, power_factor=0.85)
    assert math.isclose(s, (math.sqrt(3.0) * 380.0 * 100.0) / 1000.0, rel_tol=1e-6)
    assert math.isclose(p, s * 0.85, rel_tol=1e-6)
    assert math.isclose(p**2 + q**2, s**2, rel_tol=1e-6)


def test_shed_asset_reads_zero_power() -> None:
    asset = {
        "asset_id": "conveyor_01",
        "rated_power_kw": 11.0,
        "nominal_voltage_v": 380.0,
        "motor_class": "IE3",
        "is_shed": 1,
    }
    reading = simulate_asset_reading(asset, state="RUN")
    assert reading.state == "SHED"
    assert reading.active_power_kw == 0.0
    assert reading.current_a == 0.0
    assert reading.energy_delta_kwh == 0.0


def test_offline_asset_reads_zero_power() -> None:
    asset = {
        "asset_id": "cnc_01",
        "rated_power_kw": 37.0,
        "nominal_voltage_v": 380.0,
        "motor_class": "IE4",
        "duty_state": "OFFLINE",
        "is_shed": 0,
    }
    reading = simulate_asset_reading(asset)
    assert reading.state == "OFFLINE"
    assert reading.active_power_kw == 0.0
    assert reading.reactive_power_kvar == 0.0
    assert reading.current_a == 0.0
    assert reading.energy_delta_kwh == 0.0


def test_capacitor_bank_sizing_low_pf() -> None:
    result = calculate_capacitor_bank_kvar(active_power_kw=100.0, current_pf=0.80, target_pf=0.96)
    assert result["penalty_risk"] is True
    assert result["action_needed"] is True
    assert 45.0 < result["required_kvar"] < 46.5


def test_apply_capacitor_compensation_reduces_current() -> None:
    comp = apply_capacitor_compensation(
        active_kw=100.0,
        reactive_kvar=75.0,
        injected_kvar=45.0,
        nominal_voltage_v=380.0,
    )
    assert comp["pf_net"] > comp["pf_raw"]
    assert comp["i_net_a"] < comp["i_raw_a"]
    assert comp["s_net_kva"] < comp["s_raw_kva"]


def test_aneel_demand_penalty_within_tolerance() -> None:
    res = calculate_demand_penalty_brl(
        measured_kw=135.0,
        contract_limit_kw=130.0,
        demand_tariff_brl_kw=28.50,
        tolerance_pct=5.0,
        overrun_multiplier=2.0,
    )
    # 135 <= 136.5 (5% tolerance) -> no overrun penalty
    assert res["within_tolerance"] is True
    assert res["overrun_penalty_brl"] == 0.0


def test_aneel_demand_penalty_exceeds_tolerance() -> None:
    res = calculate_demand_penalty_brl(
        measured_kw=150.0,
        contract_limit_kw=130.0,
        demand_tariff_brl_kw=28.50,
        tolerance_pct=5.0,
        overrun_multiplier=2.0,
    )
    # 20 kW excess * 28.50 * 2.0 = 1140.00 BRL
    assert res["within_tolerance"] is False
    assert math.isclose(res["overrun_penalty_brl"], 1140.0, rel_tol=1e-6)


def test_reactive_penalty_brl() -> None:
    assert calculate_reactive_penalty_brl(100.0, 0.95) == 0.0
    assert calculate_reactive_penalty_brl(100.0, 0.78) > 0.0


def test_motor_upgrade_roi_ie2_to_ie4() -> None:
    roi = calculate_motor_upgrade_roi(
        rated_power_kw=75.0,
        current_class="IE2",
        target_class="IE4",
        annual_hours=4000.0,
        tariff_brl_per_kwh=0.52,
        co2_kg_per_kwh=0.0817,
    )
    assert roi["power_saved_kw"] > 0
    assert roi["annual_kwh_saved"] > 0
    assert roi["annual_brl_saved"] > 0
    assert roi["loss_new_kwh_year"] < roi["loss_old_kwh_year"]
    assert roi["payback_months"] is not None and roi["payback_months"] > 0
