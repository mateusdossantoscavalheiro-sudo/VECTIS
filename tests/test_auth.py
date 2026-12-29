"""Unit tests for authentication, Argon2id/PBKDF2 hashing, atomic setup, and rate limiting."""

from pathlib import Path

import pytest

from dashboard import auth


def test_atomic_initial_admin_and_session(tmp_path: Path) -> None:
    db_file = tmp_path / "test_auth.db"
    auth.init_auth_db(db_file)
    auth.reset_rate_limits()

    assert auth.needs_setup(db_file) is True
    created = auth.create_initial_admin("admin", "StrongPass!123", ip_address="127.0.0.1", db_path=db_file)
    assert created["username"] == "admin"
    assert created["role"] == "admin"
    assert auth.needs_setup(db_file) is False

    # Second setup attempt must fail
    with pytest.raises(RuntimeError):
        auth.create_initial_admin("admin2", "StrongPass!123", db_path=db_file)

    # Wrong password rejected
    assert auth.authenticate_user("admin", "wrong-password", db_path=db_file) is None

    # Correct password issues opaque session
    result = auth.authenticate_user("admin", "StrongPass!123", ip_address="127.0.0.1", db_path=db_file)
    assert result is not None
    token, user = result
    assert user["username"] == "admin"
    assert auth.get_session_user(token, db_path=db_file) is not None

    # Revoke invalidates session
    auth.revoke_session(token, ip_address="127.0.0.1", db_path=db_file)
    assert auth.get_session_user(token, db_path=db_file) is None


def test_rate_limiting_blocks_after_five_attempts() -> None:
    auth.reset_rate_limits()
    for _ in range(5):
        assert auth.check_rate_limit("10.0.0.5", "admin") is True
    assert auth.check_rate_limit("10.0.0.5", "admin") is False
    # Different IP is unaffected
    assert auth.check_rate_limit("10.0.0.6", "admin") is True
