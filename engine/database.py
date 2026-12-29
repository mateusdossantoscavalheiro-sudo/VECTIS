"""SQLite WAL database initialization, CRUD helpers, and plant configuration for vectis_energy.db."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_ENERGY_DB = os.getenv("VECTIS_ENERGY_DB", "vectis_energy.db")

SEED_ASSETS: list[dict[str, Any]] = [
    {
        "asset_id": "press_01",
        "name": "Hydraulic Press 01",
        "rated_power_kw": 75.0,
        "nominal_voltage_v": 380.0,
        "motor_class": "IE2",
        "priority_tier": "CRITICAL",
        "duty_state": "RUN",
        "load_factor_pct": 88.0,
        "power_factor_nominal": 0.84,
    },
    {
        "asset_id": "cnc_01",
        "name": "CNC Machining Center 01",
        "rated_power_kw": 37.0,
        "nominal_voltage_v": 380.0,
        "motor_class": "IE4",
        "priority_tier": "HIGH",
        "duty_state": "RUN",
        "load_factor_pct": 82.0,
        "power_factor_nominal": 0.92,
    },
    {
        "asset_id": "conveyor_01",
        "name": "Conveyor Line 01",
        "rated_power_kw": 11.0,
        "nominal_voltage_v": 380.0,
        "motor_class": "IE3",
        "priority_tier": "SHEDDABLE",
        "duty_state": "RUN",
        "load_factor_pct": 85.0,
        "power_factor_nominal": 0.87,
    },
    {
        "asset_id": "robot_01",
        "name": "Articulated Robot 01",
        "rated_power_kw": 18.0,
        "nominal_voltage_v": 380.0,
        "motor_class": "IE4",
        "priority_tier": "HIGH",
        "duty_state": "RUN",
        "load_factor_pct": 80.0,
        "power_factor_nominal": 0.93,
    },
]

DEFAULT_PLANT_CONFIG: dict[str, Any] = {
    "id": 1,
    "company_name": "Viraldi Industrial Stamping",
    "plant_id": "viraldi_stamping",
    "contract_limit_kw": float(os.getenv("VECTIS_CONTRACT_LIMIT_KW", "130.0")),
    "tariff_modality": "GREEN",  # 'GREEN' or 'BLUE'
    "simulated_period": "OFF_PEAK",  # 'OFF_PEAK' or 'PEAK'
    "tariff_offpeak_brl_kwh": float(os.getenv("VECTIS_ENERGY_TARIFF_BRL_KWH", "0.52")),
    "tariff_peak_brl_kwh": 1.48,
    "demand_tariff_brl_kw": 28.50,
    "overrun_multiplier": 2.0,  # ANEEL REN 1000/2021
    "tolerance_pct": 5.0,  # ANEEL REN 1000/2021 Group A tolerance
    "shed_threshold_pct": float(os.getenv("VECTIS_SHED_THRESHOLD_RATIO", "0.92")) * 100.0,
    "target_power_factor": float(os.getenv("VECTIS_TARGET_POWER_FACTOR", "0.96")),
    "co2_kg_kwh": float(os.getenv("VECTIS_CO2_FACTOR_KG_KWH", "0.0817")),
    "capacitor_bank_kvar": 0.0,
    "capacitor_auto": 0,
    "simulation_speed": 10.0,  # 10x speeds up a 15-min billing window to 90s for live demos
    "load_shed_mode": "AUTO",  # 'AUTO' or 'ADVISORY'
    "vigilia_sync_enabled": 1,
    "simulation_mode": 0,
}

VALID_MOTOR_CLASSES = {"IE1", "IE2", "IE3", "IE4", "IE5"}
VALID_PRIORITY_TIERS = {"CRITICAL", "HIGH", "SHEDDABLE"}
VALID_DUTY_STATES = {"RUN", "IDLE", "FAULT", "OFFLINE"}


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def get_energy_connection(db_path: str | Path = DEFAULT_ENERGY_DB) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode and Row factory."""
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    """Safely migrate an existing SQLite table by adding a missing column."""
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_energy_db(db_path: str | Path = DEFAULT_ENERGY_DB) -> None:
    """Create schema tables for vectis_energy.db, migrate older DBs, and seed defaults."""
    conn = get_energy_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS energy_assets (
                asset_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                rated_power_kw REAL NOT NULL,
                nominal_voltage_v REAL NOT NULL DEFAULT 380.0,
                motor_class TEXT NOT NULL DEFAULT 'IE2',
                priority_tier TEXT NOT NULL,
                duty_state TEXT NOT NULL DEFAULT 'RUN',
                load_factor_pct REAL NOT NULL DEFAULT 85.0,
                power_factor_nominal REAL NOT NULL DEFAULT 0.86,
                is_shed INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS plant_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                company_name TEXT NOT NULL DEFAULT 'Viraldi Industrial Stamping',
                plant_id TEXT NOT NULL DEFAULT 'viraldi_stamping',
                contract_limit_kw REAL NOT NULL DEFAULT 130.0,
                tariff_modality TEXT NOT NULL DEFAULT 'GREEN',
                simulated_period TEXT NOT NULL DEFAULT 'OFF_PEAK',
                tariff_offpeak_brl_kwh REAL NOT NULL DEFAULT 0.52,
                tariff_peak_brl_kwh REAL NOT NULL DEFAULT 1.48,
                demand_tariff_brl_kw REAL NOT NULL DEFAULT 28.50,
                overrun_multiplier REAL NOT NULL DEFAULT 2.0,
                tolerance_pct REAL NOT NULL DEFAULT 5.0,
                shed_threshold_pct REAL NOT NULL DEFAULT 92.0,
                target_power_factor REAL NOT NULL DEFAULT 0.96,
                co2_kg_kwh REAL NOT NULL DEFAULT 0.0817,
                capacitor_bank_kvar REAL NOT NULL DEFAULT 0.0,
                capacitor_auto INTEGER NOT NULL DEFAULT 0,
                simulation_speed REAL NOT NULL DEFAULT 10.0,
                load_shed_mode TEXT NOT NULL DEFAULT 'AUTO',
                vigilia_sync_enabled INTEGER NOT NULL DEFAULT 1,
                simulation_mode INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS power_telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_utc TEXT NOT NULL,
                asset_id TEXT NOT NULL,
                voltage_v REAL NOT NULL,
                current_a REAL NOT NULL,
                active_power_kw REAL NOT NULL,
                reactive_power_kvar REAL NOT NULL,
                apparent_power_kva REAL NOT NULL,
                power_factor REAL NOT NULL,
                thd_i_pct REAL NOT NULL,
                energy_delta_kwh REAL NOT NULL,
                FOREIGN KEY (asset_id) REFERENCES energy_assets(asset_id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_power_telemetry_ts
                ON power_telemetry (ts_utc DESC);
            CREATE INDEX IF NOT EXISTS idx_power_telemetry_asset_ts
                ON power_telemetry (asset_id, ts_utc DESC);

            CREATE TABLE IF NOT EXISTS demand_windows (
                window_id TEXT PRIMARY KEY,
                contract_limit_kw REAL NOT NULL,
                avg_demand_kw REAL NOT NULL,
                projected_demand_kw REAL NOT NULL,
                peak_kw REAL NOT NULL,
                penalty_risk INTEGER NOT NULL DEFAULT 0,
                penalty_brl REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL,
                closed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS shed_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_utc TEXT NOT NULL,
                window_id TEXT NOT NULL,
                asset_id TEXT NOT NULL,
                action TEXT NOT NULL,
                kw_relieved REAL NOT NULL,
                trigger_mode TEXT NOT NULL,
                triggered_by TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT ''
            );
            """
        )

        # Safe incremental migrations for existing databases created in earlier phases
        _ensure_column(conn, "energy_assets", "duty_state", "TEXT NOT NULL DEFAULT 'RUN'")
        _ensure_column(conn, "energy_assets", "load_factor_pct", "REAL NOT NULL DEFAULT 85.0")
        _ensure_column(conn, "energy_assets", "power_factor_nominal", "REAL NOT NULL DEFAULT 0.86")
        _ensure_column(conn, "demand_windows", "penalty_brl", "REAL NOT NULL DEFAULT 0.0")
        _ensure_column(conn, "demand_windows", "closed_at", "TEXT")
        _ensure_column(conn, "shed_events", "reason", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "plant_config", "company_name", "TEXT NOT NULL DEFAULT 'Viraldi Industrial Stamping'")
        _ensure_column(conn, "plant_config", "plant_id", "TEXT NOT NULL DEFAULT 'viraldi_stamping'")
        _ensure_column(conn, "plant_config", "vigilia_sync_enabled", "INTEGER NOT NULL DEFAULT 1")
        _ensure_column(conn, "plant_config", "simulation_mode", "INTEGER NOT NULL DEFAULT 0")

        now = utc_now_iso()

        # Seed default plant_config if absent
        cfg_exists = conn.execute("SELECT COUNT(*) AS cnt FROM plant_config WHERE id = 1").fetchone()["cnt"]
        if cfg_exists == 0:
            conn.execute(
                """
                INSERT INTO plant_config (
                    id, contract_limit_kw, tariff_modality, simulated_period,
                    tariff_offpeak_brl_kwh, tariff_peak_brl_kwh, demand_tariff_brl_kw,
                    overrun_multiplier, tolerance_pct, shed_threshold_pct,
                    target_power_factor, co2_kg_kwh, capacitor_bank_kvar,
                    capacitor_auto, simulation_speed, load_shed_mode, updated_at
                )
                VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    DEFAULT_PLANT_CONFIG["contract_limit_kw"],
                    DEFAULT_PLANT_CONFIG["tariff_modality"],
                    DEFAULT_PLANT_CONFIG["simulated_period"],
                    DEFAULT_PLANT_CONFIG["tariff_offpeak_brl_kwh"],
                    DEFAULT_PLANT_CONFIG["tariff_peak_brl_kwh"],
                    DEFAULT_PLANT_CONFIG["demand_tariff_brl_kw"],
                    DEFAULT_PLANT_CONFIG["overrun_multiplier"],
                    DEFAULT_PLANT_CONFIG["tolerance_pct"],
                    DEFAULT_PLANT_CONFIG["shed_threshold_pct"],
                    DEFAULT_PLANT_CONFIG["target_power_factor"],
                    DEFAULT_PLANT_CONFIG["co2_kg_kwh"],
                    DEFAULT_PLANT_CONFIG["capacitor_bank_kvar"],
                    DEFAULT_PLANT_CONFIG["capacitor_auto"],
                    DEFAULT_PLANT_CONFIG["simulation_speed"],
                    DEFAULT_PLANT_CONFIG["load_shed_mode"],
                    now,
                ),
            )

        # Seed default assets only if the table is completely empty
        asset_count = conn.execute("SELECT COUNT(*) AS cnt FROM energy_assets").fetchone()["cnt"]
        if asset_count == 0:
            for asset in SEED_ASSETS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO energy_assets (
                        asset_id, name, rated_power_kw, nominal_voltage_v,
                        motor_class, priority_tier, duty_state, load_factor_pct,
                        power_factor_nominal, is_shed, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        asset["asset_id"],
                        asset["name"],
                        asset["rated_power_kw"],
                        asset["nominal_voltage_v"],
                        asset["motor_class"],
                        asset["priority_tier"],
                        asset["duty_state"],
                        asset["load_factor_pct"],
                        asset["power_factor_nominal"],
                        now,
                    ),
                )
        conn.commit()
    finally:
        conn.close()


def fetch_assets(db_path: str | Path = DEFAULT_ENERGY_DB) -> list[dict[str, Any]]:
    """Return all configured energy assets ordered by rated power descending."""
    conn = get_energy_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM energy_assets ORDER BY rated_power_kw DESC, asset_id ASC"
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_asset(asset_id: str, db_path: str | Path = DEFAULT_ENERGY_DB) -> dict[str, Any] | None:
    """Return a single asset dictionary or None if missing."""
    conn = get_energy_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM energy_assets WHERE asset_id = ?", (asset_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def create_asset(data: dict[str, Any], db_path: str | Path = DEFAULT_ENERGY_DB) -> dict[str, Any]:
    """Insert a new plant electrical asset into energy_assets."""
    conn = get_energy_connection(db_path)
    try:
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO energy_assets (
                asset_id, name, rated_power_kw, nominal_voltage_v,
                motor_class, priority_tier, duty_state, load_factor_pct,
                power_factor_nominal, is_shed, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                data["asset_id"],
                data["name"],
                float(data["rated_power_kw"]),
                float(data.get("nominal_voltage_v", 380.0)),
                data.get("motor_class", "IE3").upper(),
                data.get("priority_tier", "HIGH").upper(),
                data.get("duty_state", "RUN").upper(),
                float(data.get("load_factor_pct", 85.0)),
                float(data.get("power_factor_nominal", 0.88)),
                now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM energy_assets WHERE asset_id = ?", (data["asset_id"],)).fetchone()
        return dict(row)
    finally:
        conn.close()


def update_asset(asset_id: str, patch: dict[str, Any], db_path: str | Path = DEFAULT_ENERGY_DB) -> dict[str, Any] | None:
    """Update editable fields of an existing asset."""
    allowed = {
        "name",
        "rated_power_kw",
        "nominal_voltage_v",
        "motor_class",
        "priority_tier",
        "duty_state",
        "load_factor_pct",
        "power_factor_nominal",
        "is_shed",
    }
    updates = {k: v for k, v in patch.items() if k in allowed and v is not None}
    if not updates:
        return get_asset(asset_id, db_path)

    if "motor_class" in updates:
        updates["motor_class"] = str(updates["motor_class"]).upper()
    if "priority_tier" in updates:
        updates["priority_tier"] = str(updates["priority_tier"]).upper()
    if "duty_state" in updates:
        updates["duty_state"] = str(updates["duty_state"]).upper()
    updates["updated_at"] = utc_now_iso()

    set_clause = ", ".join(f"{col} = ?" for col in updates)
    values = list(updates.values()) + [asset_id]

    conn = get_energy_connection(db_path)
    try:
        cur = conn.execute(f"UPDATE energy_assets SET {set_clause} WHERE asset_id = ?", values)
        if cur.rowcount == 0:
            return None
        conn.commit()
        row = conn.execute("SELECT * FROM energy_assets WHERE asset_id = ?", (asset_id,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def delete_asset(asset_id: str, db_path: str | Path = DEFAULT_ENERGY_DB) -> bool:
    """Delete an asset from energy_assets. Returns True if removed."""
    conn = get_energy_connection(db_path)
    try:
        cur = conn.execute("DELETE FROM energy_assets WHERE asset_id = ?", (asset_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def get_plant_config(db_path: str | Path = DEFAULT_ENERGY_DB) -> dict[str, Any]:
    """Fetch singleton plant configuration row."""
    conn = get_energy_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM plant_config WHERE id = 1").fetchone()
        if not row:
            return dict(DEFAULT_PLANT_CONFIG)
        return dict(row)
    finally:
        conn.close()


def update_plant_config(patch: dict[str, Any], db_path: str | Path = DEFAULT_ENERGY_DB) -> dict[str, Any]:
    """Update singleton plant configuration row."""
    allowed = {
        "company_name",
        "plant_id",
        "contract_limit_kw",
        "tariff_modality",
        "simulated_period",
        "tariff_offpeak_brl_kwh",
        "tariff_peak_brl_kwh",
        "demand_tariff_brl_kw",
        "overrun_multiplier",
        "tolerance_pct",
        "shed_threshold_pct",
        "target_power_factor",
        "co2_kg_kwh",
        "capacitor_bank_kvar",
        "capacitor_auto",
        "simulation_speed",
        "load_shed_mode",
        "vigilia_sync_enabled",
        "simulation_mode",
    }
    updates = {k: v for k, v in patch.items() if k in allowed and v is not None}
    if "tariff_modality" in updates:
        updates["tariff_modality"] = str(updates["tariff_modality"]).upper()
    if "simulated_period" in updates:
        updates["simulated_period"] = str(updates["simulated_period"]).upper()
    if "load_shed_mode" in updates:
        updates["load_shed_mode"] = str(updates["load_shed_mode"]).upper()
    if "capacitor_auto" in updates:
        updates["capacitor_auto"] = 1 if updates["capacitor_auto"] else 0
    if "vigilia_sync_enabled" in updates:
        updates["vigilia_sync_enabled"] = 1 if updates["vigilia_sync_enabled"] else 0
    if "simulation_mode" in updates:
        updates["simulation_mode"] = 1 if updates["simulation_mode"] else 0
    # Enforce mutual exclusion: VIGILIA sync ON disables simulation_mode, and vice-versa
    if updates.get("vigilia_sync_enabled") == 1:
        updates["simulation_mode"] = 0
    elif updates.get("simulation_mode") == 1:
        updates["vigilia_sync_enabled"] = 0

    if not updates:
        return get_plant_config(db_path)

    updates["updated_at"] = utc_now_iso()
    set_clause = ", ".join(f"{col} = ?" for col in updates)
    values = list(updates.values())

    conn = get_energy_connection(db_path)
    try:
        conn.execute(f"UPDATE plant_config SET {set_clause} WHERE id = 1", values)
        conn.commit()
        row = conn.execute("SELECT * FROM plant_config WHERE id = 1").fetchone()
        return dict(row)
    finally:
        conn.close()


def record_demand_window(
    window_id: str,
    contract_limit_kw: float,
    avg_demand_kw: float,
    projected_demand_kw: float,
    peak_kw: float,
    penalty_risk: bool,
    penalty_brl: float,
    status: str,
    closed_at: str | None = None,
    db_path: str | Path = DEFAULT_ENERGY_DB,
) -> None:
    """Upsert a 15-minute billing window summary."""
    conn = get_energy_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO demand_windows (
                window_id, contract_limit_kw, avg_demand_kw, projected_demand_kw,
                peak_kw, penalty_risk, penalty_brl, status, closed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(window_id) DO UPDATE SET
                contract_limit_kw = excluded.contract_limit_kw,
                avg_demand_kw = excluded.avg_demand_kw,
                projected_demand_kw = excluded.projected_demand_kw,
                peak_kw = excluded.peak_kw,
                penalty_risk = excluded.penalty_risk,
                penalty_brl = excluded.penalty_brl,
                status = excluded.status,
                closed_at = COALESCE(excluded.closed_at, demand_windows.closed_at)
            """,
            (
                window_id,
                round(contract_limit_kw, 2),
                round(avg_demand_kw, 2),
                round(projected_demand_kw, 2),
                round(peak_kw, 2),
                1 if penalty_risk else 0,
                round(penalty_brl, 2),
                status,
                closed_at,
            ),
        )
        conn.commit()
    finally:
        conn.close()
