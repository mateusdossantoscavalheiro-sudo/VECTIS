"""Three-phase substation electrical physics simulator for VECTIS."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any

SQRT_3 = math.sqrt(3.0)

# Typical nominal power factors and THD_i (%) by motor class & load state
_CLASS_PROFILES: dict[str, dict[str, float]] = {
    "IE1": {"pf_run": 0.78, "thd_run": 8.2},
    "IE2": {"pf_run": 0.84, "thd_run": 6.8},
    "IE3": {"pf_run": 0.88, "thd_run": 5.4},
    "IE4": {"pf_run": 0.92, "thd_run": 4.2},
    "IE5": {"pf_run": 0.95, "thd_run": 3.1},
}

_STATE_MULTIPLIER: dict[str, float] = {
    "RUN": 1.0,
    "IDLE": 0.25,
    "FAULT": 0.03,
    "OFFLINE": 0.0,
    "SHED": 0.0,
}


@dataclass(frozen=True)
class PowerReading:
    """Single three-phase electrical telemetry reading for an asset."""

    asset_id: str
    state: str
    voltage_v: float
    current_a: float
    active_power_kw: float
    reactive_power_kvar: float
    apparent_power_kva: float
    power_factor: float
    thd_i_pct: float
    energy_delta_kwh: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "state": self.state,
            "voltage_v": round(self.voltage_v, 2),
            "current_a": round(self.current_a, 2),
            "active_power_kw": round(self.active_power_kw, 2),
            "reactive_power_kvar": round(self.reactive_power_kvar, 2),
            "apparent_power_kva": round(self.apparent_power_kva, 2),
            "power_factor": round(self.power_factor, 3),
            "thd_i_pct": round(self.thd_i_pct, 2),
            "energy_delta_kwh": round(self.energy_delta_kwh, 5),
        }


def compute_power_triangle(
    voltage_v: float,
    current_a: float,
    power_factor: float,
) -> tuple[float, float, float]:
    """Compute (P [kW], Q [kVAR], S [kVA]) from line voltage, line current, and PF."""
    pf = max(0.0, min(1.0, power_factor))
    apparent_kva = (SQRT_3 * voltage_v * current_a) / 1000.0
    active_kw = apparent_kva * pf
    reactive_kvar = math.sqrt(max(0.0, apparent_kva**2 - active_kw**2))
    return active_kw, reactive_kvar, apparent_kva


def simulate_asset_reading(
    asset: dict[str, Any],
    state: str | None = None,
    dt_seconds: float = 5.0,
    spike_multiplier: float = 1.0,
    rng: random.Random | None = None,
    deterministic: bool = False,
) -> PowerReading:
    """Generate a physically coherent three-phase reading for one plant asset.

    When deterministic=True (used in real VIGILIA sync mode), no random jitter
    is injected — values change strictly when VIGILIA state or CRUD config changes.
    """
    r = rng or random
    asset_id = str(asset["asset_id"])
    rated_kw = float(asset["rated_power_kw"])
    nominal_v = float(asset.get("nominal_voltage_v", 380.0))
    motor_class = str(asset.get("motor_class", "IE2")).upper()
    duty_state = (state or str(asset.get("duty_state", "RUN"))).upper()
    load_factor_pct = float(asset.get("load_factor_pct", 85.0))
    is_shed = bool(asset.get("is_shed", 0))

    effective_state = "SHED" if is_shed else duty_state
    profile = _CLASS_PROFILES.get(motor_class, _CLASS_PROFILES["IE2"])
    nominal_pf = float(asset.get("power_factor_nominal") or profile["pf_run"])
    state_mult = _STATE_MULTIPLIER.get(effective_state, 0.25)

    voltage_v = nominal_v if deterministic else nominal_v * (1.0 + r.uniform(-0.012, 0.012))

    if effective_state in {"SHED", "OFFLINE"} or rated_kw <= 0.0 or load_factor_pct <= 0.0:
        return PowerReading(
            asset_id=asset_id,
            state="SHED" if is_shed else effective_state,
            voltage_v=voltage_v,
            current_a=0.0,
            active_power_kw=0.0,
            reactive_power_kvar=0.0,
            apparent_power_kva=0.0,
            power_factor=1.0,
            thd_i_pct=0.0,
            energy_delta_kwh=0.0,
        )

    jitter = 1.0 if deterministic else r.uniform(0.96, 1.04)
    load_ratio = max(0.0, min(1.30, load_factor_pct / 100.0))
    target_active_kw = rated_kw * load_ratio * state_mult * jitter * max(0.0, spike_multiplier)

    pf_base = nominal_pf if effective_state == "RUN" else max(0.58, nominal_pf - 0.14)
    pf_jitter = 0.0 if deterministic else r.uniform(-0.015, 0.015)
    power_factor = max(0.50, min(0.99, pf_base + pf_jitter))

    apparent_kva = target_active_kw / power_factor if power_factor > 0 else 0.0
    current_a = (apparent_kva * 1000.0) / (SQRT_3 * voltage_v) if voltage_v > 0 else 0.0

    active_kw, reactive_kvar, apparent_kva = compute_power_triangle(voltage_v, current_a, power_factor)
    thd_base = profile["thd_run"] if effective_state == "RUN" else profile["thd_run"] * 0.65
    thd_jitter = 0.0 if deterministic else r.uniform(-0.35, 0.45)
    thd_i_pct = max(0.5, thd_base + thd_jitter)
    energy_delta_kwh = active_kw * (dt_seconds / 3600.0)

    return PowerReading(
        asset_id=asset_id,
        state=effective_state,
        voltage_v=voltage_v,
        current_a=current_a,
        active_power_kw=active_kw,
        reactive_power_kvar=reactive_kvar,
        apparent_power_kva=apparent_kva,
        power_factor=power_factor,
        thd_i_pct=thd_i_pct,
        energy_delta_kwh=energy_delta_kwh,
    )
