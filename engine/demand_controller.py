"""15-minute utility demand window forecaster and cascade load shedding controller."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


def get_window_id(dt: datetime | None = None) -> tuple[str, float]:
    """Return (window_id ISO string floored to 15-min mark, elapsed_minutes in (0, 15])."""
    now = dt or datetime.now(timezone.utc)
    floored_min = (now.minute // 15) * 15
    window_start = now.replace(minute=floored_min, second=0, microsecond=0)
    elapsed_sec = (now - window_start).total_seconds()
    elapsed_min = max(0.1, min(15.0, elapsed_sec / 60.0))
    return window_start.strftime("%Y-%m-%dT%H:%MZ"), elapsed_min


def project_demand_kw(
    accumulated_kwh: float,
    instantaneous_kw: float,
    elapsed_minutes: float,
) -> float:
    """Project end-of-window 15-minute demand [kW].

    Formula: D_proj = 4 * (E(t) + P_inst * (15 - t) / 60)
    """
    t = max(0.0, min(15.0, elapsed_minutes))
    remaining_hours = (15.0 - t) / 60.0
    projected_kwh = max(0.0, accumulated_kwh) + max(0.0, instantaneous_kw) * remaining_hours
    return 4.0 * projected_kwh


def average_demand_kw(accumulated_kwh: float, elapsed_minutes: float) -> float:
    """Compute average demand [kW] over the elapsed portion of the 15-min window."""
    t = max(0.1, min(15.0, elapsed_minutes))
    return max(0.0, accumulated_kwh) / (t / 60.0)


@dataclass
class DemandEvaluation:
    """Evaluation result for the active 15-minute billing window."""

    window_id: str
    elapsed_minutes: float
    contract_limit_kw: float
    tolerance_limit_kw: float
    threshold_kw: float
    accumulated_kwh: float
    instantaneous_kw: float
    avg_demand_kw: float
    projected_demand_kw: float
    penalty_risk: bool
    status: str  # 'OK', 'WARNING', 'EXCEEDED'
    recommended_shed_asset: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "window_id": self.window_id,
            "elapsed_minutes": round(self.elapsed_minutes, 2),
            "contract_limit_kw": round(self.contract_limit_kw, 2),
            "tolerance_limit_kw": round(self.tolerance_limit_kw, 2),
            "threshold_kw": round(self.threshold_kw, 2),
            "accumulated_kwh": round(self.accumulated_kwh, 4),
            "instantaneous_kw": round(self.instantaneous_kw, 2),
            "avg_demand_kw": round(self.avg_demand_kw, 2),
            "projected_demand_kw": round(self.projected_demand_kw, 2),
            "utilization_pct": round((self.projected_demand_kw / self.contract_limit_kw) * 100.0, 1)
            if self.contract_limit_kw > 0
            else 0.0,
            "penalty_risk": self.penalty_risk,
            "status": self.status,
            "recommended_shed_asset": self.recommended_shed_asset,
        }


def evaluate_demand_window(
    window_id: str,
    elapsed_minutes: float,
    accumulated_kwh: float,
    instantaneous_kw: float,
    contract_limit_kw: float,
    shed_threshold_ratio: float = 0.92,
    tolerance_pct: float = 5.0,
    assets: list[dict[str, Any]] | None = None,
) -> DemandEvaluation:
    """Evaluate demand window risk and identify the best SHEDDABLE asset if needed."""
    threshold_kw = contract_limit_kw * shed_threshold_ratio
    tolerance_limit_kw = contract_limit_kw * (1.0 + max(0.0, tolerance_pct) / 100.0)
    d_avg = average_demand_kw(accumulated_kwh, elapsed_minutes)
    d_proj = project_demand_kw(accumulated_kwh, instantaneous_kw, elapsed_minutes)

    if d_proj > contract_limit_kw:
        status = "EXCEEDED"
        penalty_risk = True
    elif d_proj >= threshold_kw:
        status = "WARNING"
        penalty_risk = True
    else:
        status = "OK"
        penalty_risk = False

    recommended: str | None = None
    if penalty_risk and assets:
        candidates = [
            a
            for a in assets
            if str(a.get("priority_tier", "")).upper() == "SHEDDABLE"
            and not bool(a.get("is_shed", 0))
            and str(a.get("duty_state", "RUN")).upper() == "RUN"
        ]
        if candidates:
            candidates.sort(key=lambda a: float(a.get("rated_power_kw", 0.0)), reverse=True)
            recommended = str(candidates[0]["asset_id"])

    return DemandEvaluation(
        window_id=window_id,
        elapsed_minutes=elapsed_minutes,
        contract_limit_kw=contract_limit_kw,
        tolerance_limit_kw=tolerance_limit_kw,
        threshold_kw=threshold_kw,
        accumulated_kwh=accumulated_kwh,
        instantaneous_kw=instantaneous_kw,
        avg_demand_kw=d_avg,
        projected_demand_kw=d_proj,
        penalty_risk=penalty_risk,
        status=status,
        recommended_shed_asset=recommended,
    )
