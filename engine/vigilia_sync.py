"""Read-only integration bridge from VIGILIA historian (SQLite) into VECTIS EMS.

Reads the latest operational state (RUN / IDLE / FAULT) and OT sensor context
(temperature_c, vibration_mm_s, cycle_time_ms) from Viraldi's VIGILIA plant historian
without modifying VIGILIA's database.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VIGILIA_DB = Path(
    os.getenv(
        "VECTIS_VIGILIA_DB",
        str(_PROJECT_ROOT.parent / "VIGILIA" / "vigilia_historian.db"),
    )
)
STALE_SECONDS = float(os.getenv("VECTIS_VIGILIA_STALE_SEC", "30"))


def _is_stale(ts_utc: str | None, max_age_sec: float) -> bool:
    """Return True if an ISO-8601 UTC timestamp is missing or older than max_age_sec."""
    if not ts_utc:
        return True
    try:
        dt = datetime.fromisoformat(str(ts_utc).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - dt).total_seconds()
        return age > max_age_sec
    except ValueError:
        return True


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    return conn


def get_vigilia_snapshot(
    db_path: str | Path | None = None,
    max_age_sec: float = STALE_SECONDS,
) -> dict[str, Any]:
    """Read latest per-asset operational telemetry from VIGILIA's historian."""
    path = Path(db_path) if db_path else DEFAULT_VIGILIA_DB
    if not path.exists():
        return {
            "available": False,
            "live": False,
            "online_count": 0,
            "db_path": str(path),
            "devices": {},
            "total_rows": 0,
            "error": "VIGILIA historian database not found.",
        }

    try:
        conn = _open_readonly(path)
        try:
            total_rows = conn.execute("SELECT COUNT(*) FROM telemetry").fetchone()[0]
            device_ids = [
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT device_id FROM telemetry ORDER BY device_id"
                ).fetchall()
            ]
            devices: dict[str, dict[str, Any]] = {}
            for did in device_ids:
                row = conn.execute(
                    """
                    SELECT ts_utc, status, temperature_c, vibration_mm_s, cycle_time_ms, good_parts, bad_parts
                    FROM telemetry
                    WHERE device_id = ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (did,),
                ).fetchone()
                if not row:
                    continue
                ev = conn.execute(
                    """
                    SELECT state, event_type, ts_utc
                    FROM asset_events
                    WHERE device_id = ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (did,),
                ).fetchone()
                event_online_state = str(ev["state"]).upper() if ev and ev["state"] else "ONLINE"
                stale = _is_stale(row["ts_utc"], max_age_sec) if max_age_sec > 0 else False
                online_state = "OFFLINE" if (event_online_state == "OFFLINE" or stale) else "ONLINE"
                raw_status = str(row["status"] or "RUN").upper()
                telemetry_status = raw_status if raw_status in {"RUN", "IDLE", "FAULT"} else "RUN"
                effective_status = "OFFLINE" if online_state == "OFFLINE" else telemetry_status
                devices[did] = {
                    "device_id": did,
                    "status": effective_status,
                    "telemetry_status": telemetry_status,
                    "online_state": online_state,
                    "stale": stale,
                    "last_ts_utc": row["ts_utc"],
                    "temperature_c": row["temperature_c"],
                    "vibration_mm_s": row["vibration_mm_s"],
                    "cycle_time_ms": row["cycle_time_ms"],
                    "good_parts": row["good_parts"],
                    "bad_parts": row["bad_parts"],
                }
            online_count = sum(1 for d in devices.values() if d["online_state"] == "ONLINE")
            return {
                "available": True,
                "live": online_count > 0,
                "online_count": online_count,
                "db_path": str(path),
                "devices": devices,
                "total_rows": total_rows,
                "error": None,
            }
        finally:
            conn.close()
    except Exception as exc:
        return {
            "available": False,
            "live": False,
            "online_count": 0,
            "db_path": str(path),
            "devices": {},
            "total_rows": 0,
            "error": str(exc),
        }
