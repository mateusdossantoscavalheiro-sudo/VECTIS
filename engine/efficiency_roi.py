"""ISO 50001 power factor correction, ANEEL REN 1000 penalty math, and motor upgrade ROI."""

from __future__ import annotations

import math
from typing import Any

# Representative IEC 60034-30-1 efficiencies for medium industrial motors (~11-75 kW)
MOTOR_EFFICIENCY: dict[str, float] = {
    "IE1": 0.876,
    "IE2": 0.904,
    "IE3": 0.927,
    "IE4": 0.946,
    "IE5": 0.958,
}

# Approximate upgrade capex per kW of mechanical power (BRL/kW)
UPGRADE_CAPEX_BRL_PER_KW: dict[str, float] = {
    "IE2": 180.0,
    "IE3": 320.0,
    "IE4": 540.0,
    "IE5": 790.0,
}


def calculate_capacitor_bank_kvar(
    active_power_kw: float,
    current_pf: float,
    target_pf: float = 0.96,
) -> dict[str, Any]:
    """Size the required capacitor bank [kVAR] to correct PF from current_pf to target_pf."""
    p = max(0.0, active_power_kw)
    pf1 = max(0.1, min(0.999, current_pf))
    pf2 = max(0.1, min(0.999, target_pf))

    if pf1 >= pf2 or p == 0.0:
        return {
            "active_power_kw": round(p, 2),
            "current_pf": round(pf1, 3),
            "target_pf": round(pf2, 3),
            "required_kvar": 0.0,
            "penalty_risk": pf1 < 0.92,
            "action_needed": False,
        }

    phi1 = math.acos(pf1)
    phi2 = math.acos(pf2)
    qc_kvar = p * (math.tan(phi1) - math.tan(phi2))

    return {
        "active_power_kw": round(p, 2),
        "current_pf": round(pf1, 3),
        "target_pf": round(pf2, 3),
        "required_kvar": round(max(0.0, qc_kvar), 2),
        "penalty_risk": pf1 < 0.92,
        "action_needed": qc_kvar > 0.05,
    }


def apply_capacitor_compensation(
    active_kw: float,
    reactive_kvar: float,
    injected_kvar: float,
    nominal_voltage_v: float = 380.0,
) -> dict[str, float]:
    """Compute electrical state before & after connecting a capacitor bank of injected_kvar."""
    p = max(0.0, active_kw)
    q_raw = max(0.0, reactive_kvar)
    q_comp = max(0.0, min(injected_kvar, q_raw * 1.15))  # avoid severe overcompensation leading PF
    q_net = max(0.0, q_raw - q_comp)

    s_raw = math.sqrt(p**2 + q_raw**2)
    s_net = math.sqrt(p**2 + q_net**2)
    pf_raw = (p / s_raw) if s_raw > 0 else 1.0
    pf_net = (p / s_net) if s_net > 0 else 1.0

    denom = math.sqrt(3.0) * max(1.0, nominal_voltage_v)
    i_raw = (s_raw * 1000.0) / denom
    i_net = (s_net * 1000.0) / denom

    return {
        "q_raw_kvar": round(q_raw, 2),
        "q_comp_kvar": round(q_comp, 2),
        "q_net_kvar": round(q_net, 2),
        "s_raw_kva": round(s_raw, 2),
        "s_net_kva": round(s_net, 2),
        "pf_raw": round(pf_raw, 3),
        "pf_net": round(pf_net, 3),
        "i_raw_a": round(i_raw, 2),
        "i_net_a": round(i_net, 2),
        "i_saved_a": round(max(0.0, i_raw - i_net), 2),
        "s_saved_kva": round(max(0.0, s_raw - s_net), 2),
    }


def calculate_demand_penalty_brl(
    measured_kw: float,
    contract_limit_kw: float,
    demand_tariff_brl_kw: float = 28.50,
    tolerance_pct: float = 5.0,
    overrun_multiplier: float = 2.0,
) -> dict[str, Any]:
    """Calculate ANEEL REN 1000/2021 demand charge and overrun penalty in BRL.

    If measured_kw > contract_limit_kw * (1 + tolerance_pct / 100), the utility charges
    overrun_multiplier (2x) on the entire excess above contracted demand.
    """
    limit = max(0.0, contract_limit_kw)
    tolerance_limit = limit * (1.0 + max(0.0, tolerance_pct) / 100.0)
    excess_kw = max(0.0, measured_kw - limit)
    within_tolerance = measured_kw <= tolerance_limit

    base_charge = limit * max(0.0, demand_tariff_brl_kw)
    if within_tolerance:
        penalty_brl = 0.0
    else:
        penalty_brl = excess_kw * max(0.0, demand_tariff_brl_kw) * max(1.0, overrun_multiplier)

    return {
        "contract_limit_kw": round(limit, 2),
        "tolerance_limit_kw": round(tolerance_limit, 2),
        "excess_kw": round(excess_kw, 2),
        "within_tolerance": within_tolerance,
        "base_demand_charge_brl": round(base_charge, 2),
        "overrun_penalty_brl": round(penalty_brl, 2),
        "total_demand_bill_brl": round(base_charge + penalty_brl, 2),
    }


def calculate_reactive_penalty_brl(
    active_kw: float,
    power_factor: float,
    target_min_pf: float = 0.92,
    tariff_brl_per_kwh: float = 0.52,
    hours_per_month: float = 440.0,
) -> float:
    """Estimate monthly reactive energy excess charge (UFER concept) when PF < 0.92."""
    if power_factor >= target_min_pf or active_kw <= 0.0:
        return 0.0
    # Simplified ANEEL excess reactive energy ratio approximation
    pf = max(0.2, min(0.999, power_factor))
    excess_ratio = (target_min_pf / pf) - 1.0
    return round(active_kw * hours_per_month * tariff_brl_per_kwh * excess_ratio, 2)


def calculate_motor_upgrade_roi(
    rated_power_kw: float,
    current_class: str,
    target_class: str,
    annual_hours: float = 4000.0,
    tariff_brl_per_kwh: float = 0.52,
    co2_kg_per_kwh: float = 0.0817,
) -> dict[str, Any]:
    """Compute annual kWh, BRL, CO2 savings and simple payback for a motor class upgrade."""
    cur = current_class.upper()
    tgt = target_class.upper()
    if cur not in MOTOR_EFFICIENCY or tgt not in MOTOR_EFFICIENCY:
        raise ValueError(f"Unsupported motor class. Choose from {list(MOTOR_EFFICIENCY)}.")

    eta_old = MOTOR_EFFICIENCY[cur]
    eta_new = MOTOR_EFFICIENCY[tgt]

    loss_old_kw = rated_power_kw * ((1.0 / eta_old) - 1.0)
    loss_new_kw = rated_power_kw * ((1.0 / eta_new) - 1.0)

    if eta_new <= eta_old:
        return {
            "rated_power_kw": round(rated_power_kw, 2),
            "current_class": cur,
            "target_class": tgt,
            "eta_old": eta_old,
            "eta_new": eta_new,
            "loss_old_kwh_year": round(loss_old_kw * annual_hours, 2),
            "loss_new_kwh_year": round(loss_new_kw * annual_hours, 2),
            "power_saved_kw": 0.0,
            "annual_kwh_saved": 0.0,
            "annual_brl_saved": 0.0,
            "annual_co2_kg_saved": 0.0,
            "estimated_capex_brl": 0.0,
            "payback_months": None,
        }

    p_saved = rated_power_kw * ((1.0 / eta_old) - (1.0 / eta_new))
    annual_kwh = p_saved * max(0.0, annual_hours)
    annual_brl = annual_kwh * max(0.0, tariff_brl_per_kwh)
    annual_co2 = annual_kwh * max(0.0, co2_kg_per_kwh)

    capex = rated_power_kw * UPGRADE_CAPEX_BRL_PER_KW.get(tgt, 540.0)
    payback_months = (capex / annual_brl) * 12.0 if annual_brl > 0 else None

    return {
        "rated_power_kw": round(rated_power_kw, 2),
        "current_class": cur,
        "target_class": tgt,
        "eta_old": eta_old,
        "eta_new": eta_new,
        "loss_old_kwh_year": round(loss_old_kw * annual_hours, 2),
        "loss_new_kwh_year": round(loss_new_kw * annual_hours, 2),
        "power_saved_kw": round(p_saved, 3),
        "annual_kwh_saved": round(annual_kwh, 2),
        "annual_brl_saved": round(annual_brl, 2),
        "annual_co2_kg_saved": round(annual_co2, 2),
        "estimated_capex_brl": round(capex, 2),
        "payback_months": round(payback_months, 1) if payback_months is not None else None,
    }
