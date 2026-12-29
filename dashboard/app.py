"""FastAPI backend for VECTIS Industrial Energy Management System (EMS / ISO 50001)."""

from __future__ import annotations

import re
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from dashboard import auth
from engine import database
from engine.demand_controller import evaluate_demand_window
from engine.efficiency_roi import (
    apply_capacitor_compensation,
    calculate_capacitor_bank_kvar,
    calculate_demand_penalty_brl,
    calculate_motor_upgrade_roi,
    calculate_reactive_penalty_brl,
)
from engine.mqtt_bridge import MqttBridge, build_loadshed_payload
from engine.substation_sim import simulate_asset_reading
from engine.vigilia_sync import get_vigilia_snapshot

STATIC_DIR = Path(__file__).resolve().parent / "static"
ASSET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")


class RuntimeState:
    """In-memory simulation clock synchronized across API requests."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.spike_until: float = 0.0
        self.sim_window_seq: int = 1
        self.sim_window_id: str = ""
        self.sim_elapsed_min: float = 0.5
        self.accumulated_kwh: float = 0.0
        self.peak_kw: float = 0.0
        self.total_shed_relieved_kw: float = 0.0
        self.last_tick_ts: float = time.monotonic()
        self.latest_readings: dict[str, dict[str, Any]] = {}
        self.demand_history: list[dict[str, Any]] = []
        self.mqtt = MqttBridge()
        self.reset_window(initial_kw=95.0)

    def reset_window(self, initial_kw: float = 95.0, start_elapsed_min: float = 0.5) -> None:
        now = datetime.now(timezone.utc)
        self.sim_window_id = f"{now.strftime('%Y-%m-%dT%H:%M')}Z#{self.sim_window_seq:02d}"
        self.sim_elapsed_min = max(0.2, min(14.5, start_elapsed_min))
        self.accumulated_kwh = max(0.0, initial_kw * (self.sim_elapsed_min / 60.0))
        self.peak_kw = initial_kw
        self.last_tick_ts = time.monotonic()
        self.demand_history = []

    def trigger_spike(self, duration_seconds: float = 25.0) -> None:
        with self.lock:
            self.spike_until = time.monotonic() + duration_seconds

    def is_spike_active(self) -> bool:
        return time.monotonic() < self.spike_until


state = RuntimeState()


def _client_ip(request: Request) -> str:
    cf_ip = request.headers.get("CF-Connecting-IP")
    if cf_ip:
        return cf_ip.strip()
    return request.client.host if request.client else "unknown"


def _active_energy_tariff(cfg: dict[str, Any]) -> float:
    return float(
        cfg["tariff_peak_brl_kwh"]
        if str(cfg.get("simulated_period", "OFF_PEAK")).upper() == "PEAK"
        else cfg["tariff_offpeak_brl_kwh"]
    )


def _step_simulation() -> dict[str, Any]:
    """Advance the physics & simulated 15-minute billing window by one step."""
    now_mono = time.monotonic()
    cfg = database.get_plant_config(database.DEFAULT_ENERGY_DB)
    vigilia_sync_on = bool(cfg.get("vigilia_sync_enabled", 1))
    simulation_mode = bool(cfg.get("simulation_mode", 0))
    sim_active = (not vigilia_sync_on) and simulation_mode

    vig_snap = get_vigilia_snapshot()
    vigilia_live = bool(vig_snap.get("live", False))

    if vigilia_sync_on:
        if vig_snap.get("available"):
            for did, dev in vig_snap["devices"].items():
                if database.get_asset(did, database.DEFAULT_ENERGY_DB):
                    database.update_asset(did, {"duty_state": dev["status"]}, database.DEFAULT_ENERGY_DB)
        else:
            for a in database.fetch_assets(database.DEFAULT_ENERGY_DB):
                database.update_asset(a["asset_id"], {"duty_state": "OFFLINE"}, database.DEFAULT_ENERGY_DB)

    operating = sim_active or (vigilia_sync_on and vigilia_live)
    assets = database.fetch_assets(database.DEFAULT_ENERGY_DB)

    contract_limit_kw = float(cfg["contract_limit_kw"])
    shed_threshold_pct = float(cfg["shed_threshold_pct"])
    shed_threshold_ratio = shed_threshold_pct / 100.0
    tolerance_pct = float(cfg["tolerance_pct"])
    demand_tariff = float(cfg["demand_tariff_brl_kw"])
    overrun_mult = float(cfg["overrun_multiplier"])
    target_pf = float(cfg["target_power_factor"])
    energy_tariff = _active_energy_tariff(cfg)
    sim_speed = max(1.0, min(60.0, float(cfg.get("simulation_speed", 10.0))))
    load_shed_mode = str(cfg.get("load_shed_mode", "AUTO")).upper()
    cap_auto = bool(cfg.get("capacitor_auto", 0))
    cap_bank_kvar = float(cfg.get("capacitor_bank_kvar", 0.0))

    spike_mult = (1.32 if state.is_spike_active() else 1.0) if operating else 1.0
    if not operating and state.spike_until > 0.0:
        state.spike_until = 0.0

    with state.lock:
        real_dt = max(0.0, min(10.0, now_mono - state.last_tick_ts))
        state.last_tick_ts = now_mono
        sim_dt_sec = real_dt * (sim_speed if sim_active else 1.0)

        total_p = 0.0
        total_q_raw = 0.0
        total_shed_kw = 0.0
        weighted_thd_num = 0.0
        weighted_thd_den = 0.0
        avg_v_num = 0.0
        readings_list: list[dict[str, Any]] = []

        for asset in assets:
            effective_state = "OFFLINE" if not operating else str(asset.get("duty_state", "OFFLINE")).upper()
            reading = simulate_asset_reading(
                asset=asset,
                state=effective_state,
                dt_seconds=max(0.5, sim_dt_sec) if operating else 0.0,
                spike_multiplier=spike_mult,
                deterministic=not sim_active,
            )
            d = reading.to_dict()
            d["name"] = asset["name"]
            d["motor_class"] = asset["motor_class"]
            d["priority_tier"] = asset["priority_tier"]
            d["duty_state"] = asset["duty_state"]
            d["load_factor_pct"] = float(asset["load_factor_pct"])
            d["power_factor_nominal"] = float(asset["power_factor_nominal"])
            d["nominal_voltage_v"] = float(asset["nominal_voltage_v"])
            d["is_shed"] = bool(asset["is_shed"])
            d["rated_power_kw"] = float(asset["rated_power_kw"])
            d["hourly_cost_brl"] = round(reading.active_power_kw * energy_tariff, 2)
            vig_dev = vig_snap.get("devices", {}).get(asset["asset_id"])
            if vig_dev:
                d["vigilia"] = {
                    "online_state": vig_dev["online_state"],
                    "temperature_c": vig_dev["temperature_c"],
                    "vibration_mm_s": vig_dev["vibration_mm_s"],
                    "cycle_time_ms": vig_dev["cycle_time_ms"],
                }
            state.latest_readings[asset["asset_id"]] = d
            readings_list.append(d)

            total_p += reading.active_power_kw
            total_q_raw += reading.reactive_power_kvar
            weighted_thd_num += reading.thd_i_pct * reading.current_a
            weighted_thd_den += reading.current_a
            avg_v_num += reading.voltage_v
            if asset["is_shed"]:
                total_shed_kw += float(asset["rated_power_kw"]) * (float(asset["load_factor_pct"]) / 100.0)
            state.mqtt.publish_meter(asset["asset_id"], d)

        avg_voltage = (avg_v_num / len(assets)) if assets else 380.0
        thd_plant = (weighted_thd_num / weighted_thd_den) if weighted_thd_den > 0 else 0.0

        # Advance 15-min billing clock only while operating (live VIGILIA or explicit Simulation Mode)
        if operating:
            state.sim_elapsed_min += sim_dt_sec / 60.0
            state.accumulated_kwh += total_p * (sim_dt_sec / 3600.0)
            if total_p > state.peak_kw:
                state.peak_kw = total_p

        # Capacitor bank compensation math (Before vs After)
        s_raw = (total_p**2 + total_q_raw**2) ** 0.5
        pf_raw = (total_p / s_raw) if s_raw > 0 else 1.0
        pf_sizing = calculate_capacitor_bank_kvar(total_p, pf_raw, target_pf=target_pf)
        effective_cap_kvar = pf_sizing["required_kvar"] if cap_auto else cap_bank_kvar
        comp = apply_capacitor_compensation(
            active_kw=total_p,
            reactive_kvar=total_q_raw,
            injected_kvar=effective_cap_kvar,
            nominal_voltage_v=avg_voltage,
        )

        # Evaluate current 15-min window
        evaluation = evaluate_demand_window(
            window_id=state.sim_window_id,
            elapsed_minutes=min(15.0, state.sim_elapsed_min),
            accumulated_kwh=state.accumulated_kwh,
            instantaneous_kw=total_p,
            contract_limit_kw=contract_limit_kw,
            shed_threshold_ratio=shed_threshold_ratio,
            tolerance_pct=tolerance_pct,
            assets=assets,
        )

        penalty_info = calculate_demand_penalty_brl(
            measured_kw=evaluation.projected_demand_kw,
            contract_limit_kw=contract_limit_kw,
            demand_tariff_brl_kw=demand_tariff,
            tolerance_pct=tolerance_pct,
            overrun_multiplier=overrun_mult,
        )
        reactive_penalty_brl = calculate_reactive_penalty_brl(
            active_kw=total_p,
            power_factor=comp["pf_net"],
            target_min_pf=0.92,
            tariff_brl_per_kwh=energy_tariff,
        )

        # Close window when simulated elapsed hits 15 min
        closed_window = False
        if state.sim_elapsed_min >= 15.0:
            final_penalty = calculate_demand_penalty_brl(
                measured_kw=evaluation.avg_demand_kw,
                contract_limit_kw=contract_limit_kw,
                demand_tariff_brl_kw=demand_tariff,
                tolerance_pct=tolerance_pct,
                overrun_multiplier=overrun_mult,
            )
            database.record_demand_window(
                window_id=state.sim_window_id,
                contract_limit_kw=contract_limit_kw,
                avg_demand_kw=evaluation.avg_demand_kw,
                projected_demand_kw=evaluation.projected_demand_kw,
                peak_kw=state.peak_kw,
                penalty_risk=evaluation.penalty_risk,
                penalty_brl=final_penalty["overrun_penalty_brl"],
                status=evaluation.status,
                closed_at=database.utc_now_iso(),
                db_path=database.DEFAULT_ENERGY_DB,
            )
            state.sim_window_seq += 1
            state.reset_window(initial_kw=total_p, start_elapsed_min=0.4)
            closed_window = True

        # AUTO Load Shedding (cascade) & Auto-Restore with hysteresis
        auto_shed_event = None
        if operating and not closed_window and load_shed_mode == "AUTO":
            if evaluation.penalty_risk and evaluation.recommended_shed_asset:
                target_id = evaluation.recommended_shed_asset
                conn = database.get_energy_connection(database.DEFAULT_ENERGY_DB)
                try:
                    now_iso = database.utc_now_iso()
                    conn.execute(
                        "UPDATE energy_assets SET is_shed = 1, updated_at = ? WHERE asset_id = ?",
                        (now_iso, target_id),
                    )
                    relieved = float(state.latest_readings.get(target_id, {}).get("active_power_kw", 0.0))
                    conn.execute(
                        """
                        INSERT INTO shed_events (
                            ts_utc, window_id, asset_id, action, kw_relieved,
                            trigger_mode, triggered_by, reason
                        )
                        VALUES (?, ?, ?, 'SHED', ?, 'AUTO', 'VECTIS_AUTO', ?)
                        """,
                        (
                            now_iso,
                            state.sim_window_id,
                            target_id,
                            round(relieved, 2),
                            f"D_proj {evaluation.projected_demand_kw:.1f} kW >= {evaluation.threshold_kw:.1f} kW",
                        ),
                    )
                    conn.commit()
                    auto_shed_event = build_loadshed_payload(
                        window_id=state.sim_window_id,
                        asset_id=target_id,
                        action="SHED",
                        reason="PROJECTED_DEMAND_EXCEEDS_THRESHOLD",
                        projected_kw=evaluation.projected_demand_kw,
                        contract_limit_kw=contract_limit_kw,
                        kw_relieved=relieved,
                    )
                    state.mqtt.publish_loadshed(auto_shed_event)
                finally:
                    conn.close()
            elif not state.is_spike_active():
                # Hysteresis band: restore only when safely below (threshold - 10%)
                restore_band_kw = contract_limit_kw * max(0.50, shed_threshold_ratio - 0.10)
                if evaluation.projected_demand_kw <= restore_band_kw:
                    shed_candidates = [
                        a
                        for a in assets
                        if bool(a.get("is_shed", 0))
                        and str(a.get("priority_tier", "")).upper() == "SHEDDABLE"
                    ]
                    if shed_candidates:
                        shed_candidates.sort(key=lambda a: float(a.get("rated_power_kw", 0.0)))
                        cand = shed_candidates[0]
                        est_add_kw = float(cand["rated_power_kw"]) * (float(cand["load_factor_pct"]) / 100.0)
                        if (evaluation.projected_demand_kw + est_add_kw) < evaluation.threshold_kw:
                            target_id = str(cand["asset_id"])
                            conn = database.get_energy_connection(database.DEFAULT_ENERGY_DB)
                            try:
                                now_iso = database.utc_now_iso()
                                conn.execute(
                                    "UPDATE energy_assets SET is_shed = 0, updated_at = ? WHERE asset_id = ?",
                                    (now_iso, target_id),
                                )
                                conn.execute(
                                    """
                                    INSERT INTO shed_events (
                                        ts_utc, window_id, asset_id, action, kw_relieved,
                                        trigger_mode, triggered_by, reason
                                    )
                                    VALUES (?, ?, ?, 'RESTORE', 0.0, 'AUTO', 'VECTIS_AUTO', ?)
                                    """,
                                    (
                                        now_iso,
                                        state.sim_window_id,
                                        target_id,
                                        f"Stabilized: D_proj {evaluation.projected_demand_kw:.1f} kW <= {restore_band_kw:.1f} kW",
                                    ),
                                )
                                conn.commit()
                                auto_shed_event = build_loadshed_payload(
                                    window_id=state.sim_window_id,
                                    asset_id=target_id,
                                    action="RESTORE",
                                    reason="DEMAND_STABILIZED_HYSTERESIS",
                                    projected_kw=evaluation.projected_demand_kw,
                                    contract_limit_kw=contract_limit_kw,
                                    kw_relieved=0.0,
                                )
                                state.mqtt.publish_loadshed(auto_shed_event)
                            finally:
                                conn.close()

        # Build structured, i18n-friendly engineering advisor messages
        advice: list[dict[str, Any]] = []
        if evaluation.status == "EXCEEDED":
            advice.append(
                {
                    "level": "danger",
                    "code": "ADVISOR_EXCEEDED",
                    "params": {
                        "proj": round(evaluation.projected_demand_kw, 1),
                        "limit": round(contract_limit_kw, 1),
                        "penalty": round(penalty_info["overrun_penalty_brl"], 2),
                        "mode": load_shed_mode,
                        "asset": evaluation.recommended_shed_asset or "-",
                    },
                }
            )
        elif evaluation.status == "WARNING":
            advice.append(
                {
                    "level": "warn",
                    "code": "ADVISOR_WARNING",
                    "params": {
                        "proj": round(evaluation.projected_demand_kw, 1),
                        "threshold": round(evaluation.threshold_kw, 1),
                        "pct": round(shed_threshold_pct, 0),
                        "asset": evaluation.recommended_shed_asset or "-",
                    },
                }
            )
        if comp["pf_net"] < 0.92 and total_p > 1.0:
            advice.append(
                {
                    "level": "warn",
                    "code": "ADVISOR_LOW_PF",
                    "params": {
                        "pf": round(comp["pf_net"], 3),
                        "kvar": round(pf_sizing["required_kvar"], 1),
                        "cost": round(reactive_penalty_brl, 2),
                    },
                }
            )
        if not advice:
            advice.append(
                {
                    "level": "ok",
                    "code": "ADVISOR_OK",
                    "params": {
                        "proj": round(evaluation.projected_demand_kw, 1),
                        "limit": round(contract_limit_kw, 1),
                        "pf": round(comp["pf_net"], 3),
                    },
                }
            )

        # Record live point for chart
        point = {
            "ts_utc": database.utc_now_iso(),
            "elapsed_minutes": round(evaluation.elapsed_minutes, 2),
            "instantaneous_kw": round(total_p, 2),
            "avg_demand_kw": round(evaluation.avg_demand_kw, 2),
            "projected_demand_kw": round(evaluation.projected_demand_kw, 2),
            "contract_limit_kw": contract_limit_kw,
            "status": evaluation.status,
        }
        if not state.demand_history or abs(point["elapsed_minutes"] - state.demand_history[-1]["elapsed_minutes"]) >= 0.04:
            state.demand_history.append(point)
            if len(state.demand_history) > 80:
                state.demand_history = state.demand_history[-80:]

        est_hourly_cost = total_p * energy_tariff
        avoided_demand_brl = max(0.0, total_shed_kw * demand_tariff)

        return {
            "ts_utc": point["ts_utc"],
            "load_shed_mode": load_shed_mode,
            "spike_active": operating and state.is_spike_active(),
            "simulation_active": sim_active,
            "operating": operating,
            "vigilia": {
                "sync_enabled": vigilia_sync_on,
                "available": bool(vig_snap.get("available", False)),
                "live": vigilia_live,
                "online_count": int(vig_snap.get("online_count", 0)),
                "total_rows": int(vig_snap.get("total_rows", 0)),
                "db_path": vig_snap.get("db_path", ""),
                "devices": vig_snap.get("devices", {}),
                "mqtt_enabled": state.mqtt.enabled,
                "mqtt_connected": state.mqtt.connected,
            },
            "config": cfg,
            "totals": {
                "active_power_kw": round(total_p, 2),
                "reactive_raw_kvar": comp["q_raw_kvar"],
                "reactive_comp_kvar": comp["q_comp_kvar"],
                "reactive_power_kvar": comp["q_net_kvar"],
                "apparent_raw_kva": comp["s_raw_kva"],
                "apparent_power_kva": comp["s_net_kva"],
                "current_raw_a": comp["i_raw_a"],
                "current_net_a": comp["i_net_a"],
                "current_saved_a": comp["i_saved_a"],
                "s_saved_kva": comp["s_saved_kva"],
                "pf_raw": comp["pf_raw"],
                "power_factor": comp["pf_net"],
                "thd_i_pct": round(thd_plant, 2),
                "avg_voltage_v": round(avg_voltage, 1),
                "peak_kw": round(state.peak_kw, 2),
                "shed_relieved_kw": round(total_shed_kw, 2),
                "required_cap_kvar": pf_sizing["required_kvar"],
                "active_tariff_brl_kwh": round(energy_tariff, 2),
                "hourly_cost_brl": round(est_hourly_cost, 2),
            },
            "financial": {
                "base_demand_charge_brl": penalty_info["base_demand_charge_brl"],
                "overrun_penalty_brl": penalty_info["overrun_penalty_brl"],
                "reactive_penalty_brl": reactive_penalty_brl,
                "total_demand_bill_brl": penalty_info["total_demand_bill_brl"],
                "avoided_demand_brl": round(avoided_demand_brl, 2),
                "excess_kw": penalty_info["excess_kw"],
                "within_tolerance": penalty_info["within_tolerance"],
            },
            "demand_window": {
                **evaluation.to_dict(),
                "simulation_speed": sim_speed,
            },
            "demand_history": list(state.demand_history),
            "advice": advice,
            "assets": readings_list,
            "auto_shed_event": auto_shed_event,
        }


@asynccontextmanager
async def lifespan(_app: FastAPI):
    database.init_energy_db(database.DEFAULT_ENERGY_DB)
    auth.init_auth_db(auth.DEFAULT_AUTH_DB)
    state.mqtt.connect()
    try:
        yield
    finally:
        state.mqtt.disconnect()


app = FastAPI(title="VECTIS EMS", version="2.0.0", lifespan=lifespan)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response: Response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self';"
    )
    return response


def require_auth(
    vectis_session: str | None = Cookie(default=None, alias=auth.SESSION_COOKIE_NAME),
) -> dict[str, Any]:
    user = auth.get_session_user(vectis_session, auth.DEFAULT_AUTH_DB)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    return user


def require_control_role(user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    if user.get("role") not in auth.CONTROL_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role privileges.")
    return user


# --- Pydantic Schemas ---


class AuthCredentials(BaseModel):
    username: str = Field(..., min_length=3, max_length=64)
    password: str = Field(..., min_length=8, max_length=128)


class AssetCreateRequest(BaseModel):
    asset_id: str = Field(..., min_length=2, max_length=32)
    name: str = Field(..., min_length=2, max_length=80)
    rated_power_kw: float = Field(..., gt=0, le=5000)
    nominal_voltage_v: float = Field(default=380.0, gt=50, le=34500)
    motor_class: str = Field(default="IE3")
    priority_tier: str = Field(default="HIGH")
    duty_state: str = Field(default="RUN")
    load_factor_pct: float = Field(default=85.0, ge=0, le=125)
    power_factor_nominal: float = Field(default=0.88, ge=0.5, le=0.99)


class AssetUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    rated_power_kw: float | None = Field(default=None, gt=0, le=5000)
    nominal_voltage_v: float | None = Field(default=None, gt=50, le=34500)
    motor_class: str | None = None
    priority_tier: str | None = None
    duty_state: str | None = None
    load_factor_pct: float | None = Field(default=None, ge=0, le=125)
    power_factor_nominal: float | None = Field(default=None, ge=0.5, le=0.99)
    is_shed: int | None = Field(default=None, ge=0, le=1)


class PlantConfigUpdateRequest(BaseModel):
    company_name: str | None = Field(default=None, min_length=2, max_length=100)
    plant_id: str | None = Field(default=None, min_length=2, max_length=48)
    contract_limit_kw: float | None = Field(default=None, gt=10, le=50000)
    tariff_modality: str | None = Field(default=None, pattern="^(GREEN|BLUE|green|blue)$")
    simulated_period: str | None = Field(default=None, pattern="^(OFF_PEAK|PEAK|off_peak|peak)$")
    tariff_offpeak_brl_kwh: float | None = Field(default=None, ge=0.05, le=10.0)
    tariff_peak_brl_kwh: float | None = Field(default=None, ge=0.05, le=20.0)
    demand_tariff_brl_kw: float | None = Field(default=None, ge=1.0, le=500.0)
    overrun_multiplier: float | None = Field(default=None, ge=1.0, le=5.0)
    tolerance_pct: float | None = Field(default=None, ge=0.0, le=20.0)
    shed_threshold_pct: float | None = Field(default=None, ge=50.0, le=110.0)
    target_power_factor: float | None = Field(default=None, ge=0.80, le=0.99)
    capacitor_bank_kvar: float | None = Field(default=None, ge=0.0, le=5000.0)
    capacitor_auto: bool | None = None
    simulation_speed: float | None = Field(default=None, ge=1.0, le=60.0)
    load_shed_mode: str | None = Field(default=None, pattern="^(AUTO|ADVISORY|auto|advisory)$")
    vigilia_sync_enabled: bool | None = None
    simulation_mode: bool | None = None


class LoadShedRequest(BaseModel):
    action: str = Field(..., pattern="^(SHED|RESTORE|shed|restore)$")


class ModeRequest(BaseModel):
    mode: str = Field(..., pattern="^(AUTO|ADVISORY|auto|advisory)$")


class ScenarioRequest(BaseModel):
    scenario: str = Field(..., pattern="^(NORMAL|OVERLOAD|LOW_PF|NIGHT_IDLE|RESET_WINDOW)$")


class CapacitorRequest(BaseModel):
    kvar: float = Field(..., ge=0.0, le=5000.0)
    auto: bool = False


class MotorRoiRequest(BaseModel):
    asset_id: str | None = None
    rated_power_kw: float | None = Field(default=None, gt=0)
    current_class: str | None = None
    target_class: str = Field(default="IE4")
    annual_hours: float = Field(default=4000.0, gt=0, le=8760.0)


# --- Public & Auth Routes ---


@app.get("/")
def serve_index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        return JSONResponse({"message": "VECTIS API running. HUD not found."}, status_code=200)
    return FileResponse(str(index_file))


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/v1/auth/status")
def auth_status(
    vectis_session: str | None = Cookie(default=None, alias=auth.SESSION_COOKIE_NAME),
) -> dict[str, Any]:
    setup_needed = auth.needs_setup(auth.DEFAULT_AUTH_DB)
    user = auth.get_session_user(vectis_session, auth.DEFAULT_AUTH_DB)
    return {
        "needs_setup": setup_needed,
        "authenticated": user is not None,
        "username": user["username"] if user else None,
        "role": user["role"] if user else None,
    }


@app.post("/api/v1/auth/setup")
def auth_setup(payload: AuthCredentials, request: Request) -> dict[str, Any]:
    ip = _client_ip(request)
    try:
        created = auth.create_initial_admin(payload.username, payload.password, ip_address=ip, db_path=auth.DEFAULT_AUTH_DB)
        return {"status": "ok", "user": created}
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@app.post("/api/v1/auth/login")
def auth_login(payload: AuthCredentials, request: Request, response: Response) -> dict[str, Any]:
    ip = _client_ip(request)
    if not auth.check_rate_limit(ip, payload.username):
        auth.log_audit_event("LOGIN_RATE_LIMITED", payload.username, payload.username, ip, "Rate limit exceeded", auth.DEFAULT_AUTH_DB)
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many login attempts.")

    result = auth.authenticate_user(payload.username, payload.password, ip_address=ip, db_path=auth.DEFAULT_AUTH_DB)
    if result is None:
        auth.log_audit_event("LOGIN_FAILED", payload.username, payload.username, ip, "Invalid credentials", auth.DEFAULT_AUTH_DB)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials.")

    token, user = result
    response.set_cookie(
        key=auth.SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=auth.COOKIE_SECURE,
        max_age=auth.SESSION_TTL_HOURS * 3600,
    )
    return {"status": "ok", "user": user}


@app.post("/api/v1/auth/logout")
def auth_logout(
    request: Request,
    response: Response,
    vectis_session: str | None = Cookie(default=None, alias=auth.SESSION_COOKIE_NAME),
) -> dict[str, str]:
    auth.revoke_session(vectis_session, ip_address=_client_ip(request), db_path=auth.DEFAULT_AUTH_DB)
    response.delete_cookie(auth.SESSION_COOKIE_NAME)
    return {"status": "ok"}


# --- Energy Telemetry & Analytics Routes ---


@app.get("/api/v1/energy/overview")
def energy_overview(_user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    return _step_simulation()


@app.get("/api/v1/energy/demand")
def energy_demand(_user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    snapshot = _step_simulation()
    with state.lock:
        history = list(state.demand_history)
    return {
        "current_window": snapshot["demand_window"],
        "history": history,
    }


@app.get("/api/v1/energy/events")
def energy_events(_user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    conn = database.get_energy_connection(database.DEFAULT_ENERGY_DB)
    try:
        rows = conn.execute(
            """
            SELECT event_id, ts_utc, window_id, asset_id, action,
                   kw_relieved, trigger_mode, triggered_by, reason
            FROM shed_events
            ORDER BY event_id DESC
            LIMIT 30
            """
        ).fetchall()
        return {"events": [dict(row) for row in rows]}
    finally:
        conn.close()


@app.get("/api/v1/energy/windows")
def energy_windows(_user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    conn = database.get_energy_connection(database.DEFAULT_ENERGY_DB)
    try:
        rows = conn.execute(
            """
            SELECT window_id, contract_limit_kw, avg_demand_kw, projected_demand_kw,
                   peak_kw, penalty_risk, penalty_brl, status, closed_at
            FROM demand_windows
            ORDER BY closed_at DESC, window_id DESC
            LIMIT 25
            """
        ).fetchall()
        return {"windows": [dict(row) for row in rows]}
    finally:
        conn.close()


@app.get("/api/v1/audit")
def audit_logs(_user: dict[str, Any] = Depends(require_control_role)) -> dict[str, Any]:
    conn = auth.get_auth_connection(auth.DEFAULT_AUTH_DB)
    try:
        rows = conn.execute(
            """
            SELECT id, ts_utc, username, action, target, ip_address, detail
            FROM audit_logs
            ORDER BY id DESC
            LIMIT 40
            """
        ).fetchall()
        return {"logs": [dict(row) for row in rows]}
    finally:
        conn.close()


# --- Assets CRUD Routes ---


@app.get("/api/v1/assets")
def list_assets(_user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    assets = database.fetch_assets(database.DEFAULT_ENERGY_DB)
    return {"assets": assets}


@app.post("/api/v1/assets", status_code=status.HTTP_201_CREATED)
def create_asset_endpoint(
    payload: AssetCreateRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_control_role),
) -> dict[str, Any]:
    aid = payload.asset_id.strip().lower()
    if not ASSET_ID_RE.match(aid):
        raise HTTPException(status_code=400, detail="asset_id must use lowercase letters, numbers, '_' or '-'.")
    if payload.motor_class.upper() not in database.VALID_MOTOR_CLASSES:
        raise HTTPException(status_code=400, detail="Invalid motor_class.")
    if payload.priority_tier.upper() not in database.VALID_PRIORITY_TIERS:
        raise HTTPException(status_code=400, detail="Invalid priority_tier.")
    if payload.duty_state.upper() not in database.VALID_DUTY_STATES:
        raise HTTPException(status_code=400, detail="Invalid duty_state.")
    if database.get_asset(aid, database.DEFAULT_ENERGY_DB):
        raise HTTPException(status_code=409, detail="Asset ID already exists.")

    created = database.create_asset({**payload.model_dump(), "asset_id": aid}, database.DEFAULT_ENERGY_DB)
    auth.log_audit_event("ASSET_CREATE", user["username"], aid, _client_ip(request), f"{payload.rated_power_kw} kW {payload.priority_tier}", auth.DEFAULT_AUTH_DB)
    return {"status": "ok", "asset": created}


@app.put("/api/v1/assets/{asset_id}")
def update_asset_endpoint(
    asset_id: str,
    payload: AssetUpdateRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_control_role),
) -> dict[str, Any]:
    patch = payload.model_dump(exclude_none=True)
    if "motor_class" in patch and patch["motor_class"].upper() not in database.VALID_MOTOR_CLASSES:
        raise HTTPException(status_code=400, detail="Invalid motor_class.")
    if "priority_tier" in patch and patch["priority_tier"].upper() not in database.VALID_PRIORITY_TIERS:
        raise HTTPException(status_code=400, detail="Invalid priority_tier.")
    if "duty_state" in patch and patch["duty_state"].upper() not in database.VALID_DUTY_STATES:
        raise HTTPException(status_code=400, detail="Invalid duty_state.")

    updated = database.update_asset(asset_id, patch, database.DEFAULT_ENERGY_DB)
    if not updated:
        raise HTTPException(status_code=404, detail="Asset not found.")
    auth.log_audit_event("ASSET_UPDATE", user["username"], asset_id, _client_ip(request), str(patch), auth.DEFAULT_AUTH_DB)
    return {"status": "ok", "asset": updated}


@app.delete("/api/v1/assets/{asset_id}")
def delete_asset_endpoint(
    asset_id: str,
    request: Request,
    user: dict[str, Any] = Depends(require_control_role),
) -> dict[str, Any]:
    removed = database.delete_asset(asset_id, database.DEFAULT_ENERGY_DB)
    if not removed:
        raise HTTPException(status_code=404, detail="Asset not found.")
    auth.log_audit_event("ASSET_DELETE", user["username"], asset_id, _client_ip(request), "Removed asset", auth.DEFAULT_AUTH_DB)
    return {"status": "ok", "asset_id": asset_id}


# --- Plant Config, Tariffs & Simulation Control ---


@app.get("/api/v1/config")
def get_config(_user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    return {"config": database.get_plant_config(database.DEFAULT_ENERGY_DB)}


@app.put("/api/v1/config")
def put_config(
    payload: PlantConfigUpdateRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_control_role),
) -> dict[str, Any]:
    patch = payload.model_dump(exclude_none=True)
    prev_cfg = database.get_plant_config(database.DEFAULT_ENERGY_DB)
    updated = database.update_plant_config(patch, database.DEFAULT_ENERGY_DB)
    # When returning from Simulation Mode to real VIGILIA sync, restore nominal load factors (avoid leaking OVERLOAD 115%)
    if bool(prev_cfg.get("simulation_mode", 0)) and not bool(updated.get("simulation_mode", 0)):
        conn = database.get_energy_connection(database.DEFAULT_ENERGY_DB)
        try:
            conn.execute(
                "UPDATE energy_assets SET load_factor_pct = 85.0, is_shed = 0, updated_at = ? WHERE load_factor_pct > 100.0 OR is_shed = 1",
                (database.utc_now_iso(),),
            )
            conn.commit()
        finally:
            conn.close()
        with state.lock:
            state.spike_until = 0.0
    auth.log_audit_event("CONFIG_UPDATE", user["username"], "plant_config", _client_ip(request), str(patch), auth.DEFAULT_AUTH_DB)
    return {"status": "ok", "config": updated}


@app.get("/api/v1/integrations/vigilia")
def vigilia_status(_user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    cfg = database.get_plant_config(database.DEFAULT_ENERGY_DB)
    snap = get_vigilia_snapshot()
    return {
        "sync_enabled": bool(cfg.get("vigilia_sync_enabled", 0)),
        **snap,
    }


@app.post("/api/v1/integrations/vigilia/sync")
def vigilia_pull_now(
    request: Request,
    user: dict[str, Any] = Depends(require_control_role),
) -> dict[str, Any]:
    snap = get_vigilia_snapshot()
    if not snap["available"]:
        raise HTTPException(status_code=404, detail=snap["error"] or "VIGILIA historian unavailable.")
    synced: list[str] = []
    for did, dev in snap["devices"].items():
        if database.get_asset(did, database.DEFAULT_ENERGY_DB):
            database.update_asset(did, {"duty_state": dev["status"]}, database.DEFAULT_ENERGY_DB)
            synced.append(did)
    auth.log_audit_event("VIGILIA_SYNC", user["username"], "vigilia", _client_ip(request), f"Synced states for {synced}", auth.DEFAULT_AUTH_DB)
    return {"status": "ok", "synced_assets": synced, "devices": snap["devices"]}


@app.post("/api/v1/simulation/capacitor")
def set_capacitor_bank(
    payload: CapacitorRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_control_role),
) -> dict[str, Any]:
    updated = database.update_plant_config(
        {"capacitor_bank_kvar": payload.kvar, "capacitor_auto": payload.auto},
        database.DEFAULT_ENERGY_DB,
    )
    auth.log_audit_event("CAPACITOR_SET", user["username"], "capacitor_bank", _client_ip(request), f"{payload.kvar} kVAR auto={payload.auto}", auth.DEFAULT_AUTH_DB)
    return {"status": "ok", "config": updated}


def _require_simulation_mode() -> None:
    cfg = database.get_plant_config(database.DEFAULT_ENERGY_DB)
    vig_on = bool(cfg.get("vigilia_sync_enabled", 1))
    sim_on = bool(cfg.get("simulation_mode", 0))
    if vig_on or not sim_on:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Simulation is locked. Turn OFF VIGILIA Auto-Sync and turn ON Simulation Mode.",
        )


@app.post("/api/v1/simulation/scenario")
def apply_scenario(
    payload: ScenarioRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_control_role),
) -> dict[str, Any]:
    _require_simulation_mode()
    sc = payload.scenario.upper()
    conn = database.get_energy_connection(database.DEFAULT_ENERGY_DB)
    try:
        now_iso = database.utc_now_iso()
        if sc == "NORMAL":
            conn.execute("UPDATE energy_assets SET duty_state = 'RUN', load_factor_pct = 82.0, power_factor_nominal = 0.89, is_shed = 0, updated_at = ?", (now_iso,))
            conn.execute("UPDATE plant_config SET simulated_period = 'OFF_PEAK', updated_at = ? WHERE id = 1", (now_iso,))
            with state.lock:
                state.spike_until = 0.0
                state.reset_window(initial_kw=92.0, start_elapsed_min=1.0)
        elif sc == "OVERLOAD":
            conn.execute("UPDATE energy_assets SET duty_state = 'RUN', load_factor_pct = 115.0, is_shed = 0, updated_at = ?", (now_iso,))
            conn.execute("UPDATE plant_config SET simulated_period = 'PEAK', updated_at = ? WHERE id = 1", (now_iso,))
            with state.lock:
                state.spike_until = time.monotonic() + 30.0
                state.reset_window(initial_kw=138.0, start_elapsed_min=4.5)
        elif sc == "LOW_PF":
            conn.execute("UPDATE energy_assets SET duty_state = 'RUN', load_factor_pct = 90.0, power_factor_nominal = 0.72, is_shed = 0, updated_at = ?", (now_iso,))
            conn.execute("UPDATE plant_config SET capacitor_bank_kvar = 0.0, capacitor_auto = 0, updated_at = ? WHERE id = 1", (now_iso,))
        elif sc == "NIGHT_IDLE":
            conn.execute("UPDATE energy_assets SET duty_state = 'IDLE', load_factor_pct = 45.0, is_shed = 0, updated_at = ?", (now_iso,))
            conn.execute("UPDATE plant_config SET simulated_period = 'OFF_PEAK', updated_at = ? WHERE id = 1", (now_iso,))
            with state.lock:
                state.spike_until = 0.0
                state.reset_window(initial_kw=22.0, start_elapsed_min=1.0)
        elif sc == "RESET_WINDOW":
            with state.lock:
                state.sim_window_seq += 1
                state.spike_until = 0.0
                state.reset_window(initial_kw=85.0, start_elapsed_min=0.4)
        conn.commit()
    finally:
        conn.close()

    auth.log_audit_event("SCENARIO_APPLY", user["username"], sc, _client_ip(request), f"Applied scenario {sc}", auth.DEFAULT_AUTH_DB)
    return {"status": "ok", "scenario": sc}


# --- Load Shedding Control Routes ---


@app.post("/api/v1/loadshed/mode")
def set_loadshed_mode(
    payload: ModeRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_control_role),
) -> dict[str, str]:
    new_mode = payload.mode.upper()
    database.update_plant_config({"load_shed_mode": new_mode}, database.DEFAULT_ENERGY_DB)
    auth.log_audit_event("SET_LOADSHED_MODE", user["username"], "plant", _client_ip(request), f"Mode changed to {new_mode}", auth.DEFAULT_AUTH_DB)
    return {"status": "ok", "mode": new_mode}


@app.post("/api/v1/loadshed/spike")
def trigger_peak_spike(
    request: Request,
    user: dict[str, Any] = Depends(require_control_role),
) -> dict[str, Any]:
    cfg = database.get_plant_config(database.DEFAULT_ENERGY_DB)
    sim_active = (not bool(cfg.get("vigilia_sync_enabled", 1))) and bool(cfg.get("simulation_mode", 0))
    vig_live = bool(get_vigilia_snapshot().get("live", False))
    if not (sim_active or vig_live):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="VIGILIA is offline and Simulation Mode is OFF.",
        )
    state.trigger_spike(duration_seconds=25.0)
    auth.log_audit_event("TRIGGER_PEAK_SPIKE", user["username"], "plant", _client_ip(request), "Injected 25s peak surge", auth.DEFAULT_AUTH_DB)
    return {"status": "ok", "spike_active": True, "duration_seconds": 25}


@app.post("/api/v1/loadshed/{asset_id}")
def manual_loadshed(
    asset_id: str,
    payload: LoadShedRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_control_role),
) -> dict[str, Any]:
    action = payload.action.upper()
    is_shed_val = 1 if action == "SHED" else 0
    cfg = database.get_plant_config(database.DEFAULT_ENERGY_DB)

    conn = database.get_energy_connection(database.DEFAULT_ENERGY_DB)
    try:
        row = conn.execute("SELECT * FROM energy_assets WHERE asset_id = ?", (asset_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found.")
        now_iso = database.utc_now_iso()
        conn.execute(
            "UPDATE energy_assets SET is_shed = ?, updated_at = ? WHERE asset_id = ?",
            (is_shed_val, now_iso, asset_id),
        )
        relieved = float(row["rated_power_kw"]) * (float(row["load_factor_pct"]) / 100.0) if action == "SHED" else 0.0
        conn.execute(
            """
            INSERT INTO shed_events (
                ts_utc, window_id, asset_id, action, kw_relieved,
                trigger_mode, triggered_by, reason
            )
            VALUES (?, ?, ?, ?, ?, 'MANUAL', ?, ?)
            """,
            (now_iso, state.sim_window_id, asset_id, action, round(relieved, 2), user["username"], f"Manual {action} by {user['username']}"),
        )
        conn.commit()
    finally:
        conn.close()

    auth.log_audit_event(f"MANUAL_{action}", user["username"], asset_id, _client_ip(request), f"{action} executed on {asset_id}", auth.DEFAULT_AUTH_DB)
    event_payload = build_loadshed_payload(
        window_id=state.sim_window_id,
        asset_id=asset_id,
        action=action,
        reason="MANUAL_OPERATOR_ACTION",
        projected_kw=0.0,
        contract_limit_kw=float(cfg["contract_limit_kw"]),
        kw_relieved=relieved,
    )
    state.mqtt.publish_loadshed(event_payload)
    return {"status": "ok", "asset_id": asset_id, "action": action}


# --- ROI & Power Quality Routes ---


@app.post("/api/v1/roi/motor-upgrade")
def roi_motor_upgrade(
    payload: MotorRoiRequest,
    _user: dict[str, Any] = Depends(require_auth),
) -> dict[str, Any]:
    cfg = database.get_plant_config(database.DEFAULT_ENERGY_DB)
    rated_kw = payload.rated_power_kw
    cur_class = payload.current_class

    if payload.asset_id:
        asset = database.get_asset(payload.asset_id, database.DEFAULT_ENERGY_DB)
        if not asset:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found.")
        rated_kw = rated_kw or float(asset["rated_power_kw"])
        cur_class = cur_class or str(asset["motor_class"])

    if not rated_kw or not cur_class:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Provide asset_id or rated_power_kw and current_class.")

    try:
        return calculate_motor_upgrade_roi(
            rated_power_kw=rated_kw,
            current_class=cur_class,
            target_class=payload.target_class,
            annual_hours=payload.annual_hours,
            tariff_brl_per_kwh=float(cfg["tariff_offpeak_brl_kwh"]),
            co2_kg_per_kwh=float(cfg["co2_kg_kwh"]),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@app.get("/api/v1/power-quality/pf-correction")
def pf_correction(_user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    snapshot = _step_simulation()
    totals = snapshot["totals"]
    cfg = snapshot["config"]
    return calculate_capacitor_bank_kvar(
        active_power_kw=float(totals["active_power_kw"]),
        current_pf=float(totals["pf_raw"]),
        target_pf=float(cfg["target_power_factor"]),
    )


if __name__ == "__main__":
    import os
    import uvicorn

    host = os.getenv("VECTIS_HOST", "127.0.0.1")
    port = int(os.getenv("VECTIS_PORT", "8001"))
    uvicorn.run("dashboard.app:app", host=host, port=port, reload=True)
