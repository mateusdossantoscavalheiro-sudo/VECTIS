"""Unit tests for the read-only VIGILIA -> VECTIS historian state sync."""

import sqlite3
from pathlib import Path

from datetime import datetime, timezone

from engine.vigilia_sync import get_vigilia_snapshot


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def test_vigilia_snapshot_missing_db(tmp_path: Path) -> None:
    snap = get_vigilia_snapshot(tmp_path / "does_not_exist.db")
    assert snap["available"] is False
    assert snap["devices"] == {}


def test_vigilia_snapshot_reads_latest_states(tmp_path: Path) -> None:
    db_file = tmp_path / "vigilia_historian.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE telemetry (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_utc TEXT,
            device_id TEXT,
            status TEXT,
            temperature_c REAL,
            vibration_mm_s REAL,
            cycle_time_ms INTEGER,
            good_parts INTEGER,
            bad_parts INTEGER
        );
        CREATE TABLE asset_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_utc TEXT,
            device_id TEXT,
            event_type TEXT,
            state TEXT
        );
        INSERT INTO telemetry (ts_utc, device_id, status, temperature_c, vibration_mm_s, cycle_time_ms, good_parts, bad_parts)
        VALUES ('{now}', 'press_01', 'RUN', 48.5, 2.3, 1800, 10, 0);
        INSERT INTO telemetry (ts_utc, device_id, status, temperature_c, vibration_mm_s, cycle_time_ms, good_parts, bad_parts)
        VALUES ('{now}', 'press_01', 'FAULT', 61.2, 5.4, 0, 10, 1);
        INSERT INTO asset_events (ts_utc, device_id, event_type, state)
        VALUES ('{now}', 'press_01', 'DDATA', 'ONLINE');
        """.format(now=_now_iso())
    )
    conn.commit()
    conn.close()

    snap = get_vigilia_snapshot(db_file)
    assert snap["available"] is True
    assert snap["total_rows"] == 2
    assert snap["devices"]["press_01"]["status"] == "FAULT"
    assert snap["devices"]["press_01"]["online_state"] == "ONLINE"
    assert snap["devices"]["press_01"]["temperature_c"] == 61.2


def test_vigilia_offline_overrides_telemetry_status(tmp_path: Path) -> None:
    db_file = tmp_path / "vigilia_offline.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE telemetry (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_utc TEXT,
            device_id TEXT,
            status TEXT,
            temperature_c REAL,
            vibration_mm_s REAL,
            cycle_time_ms INTEGER,
            good_parts INTEGER,
            bad_parts INTEGER
        );
        CREATE TABLE asset_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_utc TEXT,
            device_id TEXT,
            event_type TEXT,
            state TEXT
        );
        INSERT INTO telemetry (ts_utc, device_id, status, temperature_c, vibration_mm_s, cycle_time_ms, good_parts, bad_parts)
        VALUES ('2026-12-28T20:00:00Z', 'cnc_01', 'RUN', 55.0, 1.8, 2600, 20, 0);
        INSERT INTO asset_events (ts_utc, device_id, event_type, state)
        VALUES ('2026-12-28T20:02:00Z', 'cnc_01', 'DDEATH', 'OFFLINE');
        """
    )
    conn.commit()
    conn.close()

    snap = get_vigilia_snapshot(db_file)
    assert snap["devices"]["cnc_01"]["online_state"] == "OFFLINE"
    assert snap["devices"]["cnc_01"]["telemetry_status"] == "RUN"
    assert snap["devices"]["cnc_01"]["status"] == "OFFLINE"


def test_vigilia_stale_telemetry_forces_offline(tmp_path: Path) -> None:
    db_file = tmp_path / "vigilia_stale.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE telemetry (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_utc TEXT,
            device_id TEXT,
            status TEXT,
            temperature_c REAL,
            vibration_mm_s REAL,
            cycle_time_ms INTEGER,
            good_parts INTEGER,
            bad_parts INTEGER
        );
        CREATE TABLE asset_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_utc TEXT,
            device_id TEXT,
            event_type TEXT,
            state TEXT
        );
        INSERT INTO telemetry (ts_utc, device_id, status, temperature_c, vibration_mm_s, cycle_time_ms, good_parts, bad_parts)
        VALUES ('2020-01-01T00:00:00Z', 'press_01', 'RUN', 48.0, 2.0, 1800, 10, 0);
        INSERT INTO asset_events (ts_utc, device_id, event_type, state)
        VALUES ('2020-01-01T00:00:00Z', 'press_01', 'DDATA', 'ONLINE');
        """
    )
    conn.commit()
    conn.close()

    snap = get_vigilia_snapshot(db_file, max_age_sec=30)
    assert snap["live"] is False
    assert snap["online_count"] == 0
    assert snap["devices"]["press_01"]["online_state"] == "OFFLINE"
    assert snap["devices"]["press_01"]["stale"] is True
    assert snap["devices"]["press_01"]["status"] == "OFFLINE"
