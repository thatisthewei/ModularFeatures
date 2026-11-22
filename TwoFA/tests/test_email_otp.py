
import pytest

import database
from email_otp import create_challenge, verify_challenge


@pytest.fixture
def otp_database(tmp_path, monkeypatch):
    monkeypatch.setattr(
        database,
        "DB_PATH",
        tmp_path / "test.db",
    )

    monkeypatch.setenv("OTP_HMAC_KEY", "a1" * 32)

    database.init_db()
    database.create_user(
        "test@demo.com",
        "demo-hash-not-used-in-these-tests",
    )

    return database.get_user_by_email("test@demo.com")["id"]


def test_valid_code(otp_database):
    challenge_id, code = create_challenge(otp_database)

    assert len(code) == 8
    assert code.isascii() and code.isdecimal()
    assert verify_challenge(otp_database, challenge_id, code)


def test_code_cannot_be_reused(otp_database):
    challenge_id, code = create_challenge(otp_database)

    assert verify_challenge(otp_database, challenge_id, code)
    assert not verify_challenge(otp_database, challenge_id, code)


def test_wrong_code(otp_database):
    challenge_id, code = create_challenge(otp_database)

    wrong_code = (
        "00000000" if code != "00000000" else "11111111"
    )

    assert not verify_challenge(
        otp_database,
        challenge_id,
        wrong_code,
    )


def test_attempt_limit(otp_database):
    challenge_id, code = create_challenge(otp_database)

    wrong_code = (
        "00000000" if code != "00000000" else "11111111"
    )

    for _ in range(5):
        assert not verify_challenge(
            otp_database, challenge_id, wrong_code
        )

    assert not verify_challenge(
        otp_database, challenge_id, code
    )


def test_new_challenge_invalidates_old(otp_database):
    old_id, old_code = create_challenge(otp_database)
    new_id, new_code = create_challenge(otp_database)

    assert not verify_challenge(
        otp_database, old_id, old_code
    )
    assert verify_challenge(
        otp_database, new_id, new_code
    )
