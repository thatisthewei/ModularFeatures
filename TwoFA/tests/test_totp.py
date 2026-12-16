from contextlib import closing

import pyotp
import pytest

from cryptography.fernet import Fernet

import database
import sqlite3
from totp import create_totp_setup, get_enrollment_status, confirm_totp_setup, get_pending_setup_uri


@pytest.fixture
def totp_database(tmp_path, monkeypatch):
    monkeypatch.setattr(
        database,
        "DB_PATH",
        tmp_path / "test.db",
    )

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("TOTP_ENCRYPTION_KEY", key)

    database.init_db()

    database.create_user(
        "test@demo.com",
        "dummy-password-hash",
    )

    user = database.get_user_by_email("test@demo.com")

    return user["id"], key


def test_totp_enrollment(totp_database):
    user_id, key = totp_database

    uri = create_totp_setup(
        user_id,
        "test@demo.com",
    )

    assert uri.startswith("otpauth://totp/")
    assert "secret=" in uri
    assert "ModularFeatures" in uri
    assert not get_enrollment_status(user_id)

    with closing(database.get_connection()) as connection:
        row = connection.execute(
            """
            SELECT encrypted_secret, enabled
            FROM totp_credentials
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    assert row["enabled"] == 0

    secret = Fernet(key.encode()).decrypt(
        row["encrypted_secret"].encode()
    ).decode()

    # The URI contains the same secret as the encrypted
    # database record.
    parsed = pyotp.parse_uri(uri)

    assert parsed.secret == secret


def test_new_pending_setup_replaces_old(totp_database):
    user_id, _ = totp_database

    first_uri = create_totp_setup(user_id, "test@demo.com")
    second_uri = create_totp_setup(user_id, "test@demo.com")

    first_secret = pyotp.parse_uri(first_uri).secret
    second_secret = pyotp.parse_uri(second_uri).secret

    assert first_secret != second_secret


def test_enabled_setup_cannot_be_replaced(totp_database):
    user_id, _ = totp_database

    create_totp_setup(user_id, "test@demo.com")

    with closing(database.get_connection()) as connection:
        with connection:
            connection.execute(
                """
                UPDATE totp_credentials
                SET enabled = 1
                WHERE user_id = ?
                """,
                (user_id,),
            )

    with pytest.raises(ValueError):
        create_totp_setup(user_id, "test@demo.com")


def test_valid_code_activates(totp_database):

    user_id, _ = totp_database

    uri = create_totp_setup(user_id, "test@demo.com")

    totp = pyotp.parse_uri(uri)
    code = totp.now()

    assert confirm_totp_setup(user_id, code)
    assert get_enrollment_status(user_id)

    # A completed enrollment cannot be confirmed again.
    assert not confirm_totp_setup(user_id, code)


def test_wrong_code_does_not_activate(totp_database):

    user_id, _ = totp_database

    uri = create_totp_setup(user_id, "test@demo.com")

    actual_code = pyotp.parse_uri(uri).now()

    wrong_code = "000000" if actual_code != "000000" else "111111"

    assert not confirm_totp_setup(user_id, wrong_code)
    assert not get_enrollment_status(user_id)


def test_five_wrong_attempts_block_enrollment(totp_database):

    user_id, _ = totp_database

    uri = create_totp_setup(user_id, "test@demo.com")

    totp = pyotp.parse_uri(uri)
    valid_code = totp.now()

    wrong_code = "000000" if valid_code != "000000" else "111111"

    for _ in range(5):
        assert not confirm_totp_setup(user_id, wrong_code)

    assert not confirm_totp_setup(user_id, totp.now())
    assert not get_enrollment_status(user_id)


def test_expired_enrollment_is_rejected(totp_database):

    user_id, _ = totp_database

    uri = create_totp_setup(user_id, "test@demo.com")

    code = pyotp.parse_uri(uri).now()

    with sqlite3.connect(database.DB_PATH) as connection:
        connection.execute("""
            UPDATE totp_credentials
            SET enrollment_expires_at = 0
            WHERE user_id = ?
        """, (user_id,))

    assert not confirm_totp_setup(user_id, code)
    assert not get_enrollment_status(user_id)

    assert get_pending_setup_uri(user_id, "test@demo.com") is None


def test_pending_enrollment_survives_page_reload(totp_database):

    user_id, _ = totp_database

    original_uri = create_totp_setup(user_id, "test@demo.com")

    recovered_uri = get_pending_setup_uri(user_id, "test@demo.com")

    assert recovered_uri == original_uri