import base64
import io
import os
import time
import hashlib
import hmac
import secrets

from contextlib import closing
from pathlib import Path

import pyotp
import qrcode

from cryptography.fernet import Fernet
from dotenv import load_dotenv

from database import get_connection
from security import hash_token, SESSION_DURATION


BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"

ISSUER_NAME = "ModularFeatures"
ENROLLMENT_DURATION = 10 * 60
MAX_ENROLLMENT_ATTEMPTS = 5
MAX_LOGIN_TOTP_ATTEMPTS = 5


def get_cipher() -> Fernet:
    """Load the encryption key for TOTP secrets."""
    load_dotenv(dotenv_path=ENV_PATH)

    key = os.environ["TOTP_ENCRYPTION_KEY"]
    return Fernet(key.encode("utf-8"))


def get_enrollment_status(user_id: int) -> bool:
    """Check whether TOTP is already enabled.

    :param user_id:     User ID

    :return bool:       True if enabled, False otherwise
    """

    with closing(get_connection()) as connection:
        row = connection.execute("""
            SELECT enabled
            FROM totp_credentials
            WHERE user_id = ?
        """, (user_id,)).fetchone()

    return bool(row and row["enabled"])


def create_totp_setup(user_id: int, email: str) -> str:
    """Create an encrypted, inactive TOTP enrollment.

    :param user_id:     User ID
    :param email:       Email associated with the user id

    :return:            Returns the provisioning URI for the OTP.
                        This can then be encoded in a QR Code and used to provision an OTP app
                        like Google Authenticator. See pyotp.TOTP for details.
    :rtype:             str
    """

    secret = pyotp.random_base32()
    encrypted_secret = get_cipher().encrypt(secret.encode("utf-8")).decode("utf-8")

    expires_at = int(time.time()) + ENROLLMENT_DURATION

    with closing(get_connection()) as connection:
        with connection:
            cursor = connection.execute("""
                INSERT INTO totp_credentials (user_id, encrypted_secret, enabled, enrollment_expires_at)
                VALUES (?, ?, 0, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    encrypted_secret = excluded.encrypted_secret,
                    enrollment_expires_at = excluded.enrollment_expires_at,
                    enrollment_attempts = 0,
                    last_used_step = NULL
                WHERE totp_credentials.enabled = 0
            """, (user_id, encrypted_secret, expires_at))

            if cursor.rowcount != 1:
                raise ValueError("TOTP is already enabled.")

        # URI contains the secret -> NEVER LOG IT
        return pyotp.TOTP(secret).provisioning_uri(
            name=email,
            issuer_name=ISSUER_NAME
        )


def build_qr_code(provisioning_uri: str) -> str:
    """Generate a QR code as an in-memory PNG data URI."""

    image = qrcode.make(provisioning_uri)

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")

    encoded_image = base64.b64encode(buffer.getvalue()).decode("ascii")

    return f"data:image/png;base64,{encoded_image}"


def get_pending_setup_uri(user_id: int, email: str) -> str | None:
    """Return the URI of an active, unconfirmed enrollment."""

    with closing(get_connection()) as connection:

        row = connection.execute("""
            SELECT encrypted_secret, enabled, enrollment_expires_at, enrollment_attempts
            FROM totp_credentials
            WHERE user_id = ?
        """, (user_id,)).fetchone()

        if (
            row is None
            or row["enabled"]
            or row["enrollment_expires_at"] is None
            or row["enrollment_expires_at"] <= int(time.time())
            or row["enrollment_attempts"] >= MAX_ENROLLMENT_ATTEMPTS
        ):
            return None

        secret = get_cipher().decrypt(
            row["encrypted_secret"].encode("utf-8")
        ).decode("utf-8")

        return pyotp.TOTP(secret).provisioning_uri(
            name=email,
            issuer_name=ISSUER_NAME,
        )


def confirm_totp_setup(user_id: int, code: str) -> bool:
    """Verify an enrollment code and enable TOTP once.

    :param user_id:     User ID
    :param code:        Enrollment code

    :rtype:             bool
    :return:            Verify an enrollment code and enable TOTP once.
                        Returns a bool whether setup was valid.
    """

    now = int(time.time())

    if not (
        len(code) == 6
        and code.isascii()
        and code.isdecimal()
    ):
        valid_format = False
    else:
        valid_format = True

    with closing(get_connection()) as connection:
        # Serialize concurrent verification attempts
        connection.execute("BEGIN IMMEDIATE")

        try:
            row = connection.execute("""
                SELECT encrypted_secret, enabled, enrollment_expires_at, enrollment_attempts, last_used_step
                FROM totp_credentials
                WHERE user_id = ?
            """, (user_id,)).fetchone()

            if (
                row is None
                or row["enabled"]
                or row["enrollment_expires_at"] is None
                or row["enrollment_expires_at"] <= now
                or row["enrollment_attempts"] >= MAX_ENROLLMENT_ATTEMPTS
            ):
                connection.commit()
                return False

            secret = get_cipher().decrypt(
                row["encrypted_secret"].encode("utf-8")
            ).decode("utf-8")

            totp = pyotp.TOTP(secret)
            current_step = now // totp.interval

            matched_step = None

            if valid_format:
                # Accept the current 30-second step and one
                # neighboring step in either direction
                for step in (current_step, current_step - 1, current_step + 1):

                    if step < 0:
                        continue

                    expected = totp.at(step * totp.interval)

                    if hmac.compare_digest(expected, code):
                        matched_step = step
                        break

                previous_step = row["last_used_step"]

                is_valid = (
                    matched_step is not None
                    and (previous_step is None or matched_step > previous_step)
                )

                if is_valid:
                    connection.execute("""
                        UPDATE totp_credentials
                        SET enabled = 1,
                            last_used_step = ?,
                            enrollment_expires_at = NULL
                        WHERE user_id = ?
                    """, (matched_step, user_id))
                else:
                    connection.execute("""
                        UPDATE totp_credentials
                        SET enrollment_attempts = enrollment_attempts + 1
                        WHERE user_id = ?
                    """, (user_id,))

                connection.commit()
                return is_valid

        except Exception:
            connection.rollback()
            raise


def complete_totp_login(pending_token: str, code: str) -> str | None:
    """
    Verify TOTP and atomically create an authenticated session.

    :param pending_token:   token of the pending login
    :param code:            TOTP code of authenticator app
    :return:                return the new session token on success, otherwise None
    """

    now = int(time.time())

    valid_format = (len(code) == 6 and code.isascii() and code.isdecimal())

    with closing(get_connection()) as connection:
        connection.execute("BEGIN IMMEDIATE")

        try:
            row = connection.execute("""
                SELECT  p.user_id, p.totp_attempts,
                        t.encrypted_secret, t.last_used_step
                FROM pending_logins AS p
                JOIN users AS u
                    ON u.id = p.user_id AND u.is_active = 1
                JOIN totp_credentials AS t
                    ON t.user_id = p.user_id AND t.enabled = 1
                WHERE p.token_hash = ?
                    AND p.stage = 'totp'
                    AND p.expires_at > ?
            """, (hash_token(pending_token), now)).fetchone()

            if row is None or row["totp_attempts"] >= MAX_LOGIN_TOTP_ATTEMPTS:
                connection.commit()
                return None

            # if login should continue

            # get secret
            secret = get_cipher().decrypt(
                row["encrypted_secret"].encode("utf-8")
            ).decode("utf-8")

            totp = pyotp.TOTP(secret)
            current_step = now // totp.interval

            matched_step = None

            if valid_format:
                # narrow tolerance for clock differences
                for step in (current_step + 1, current_step, current_step - 1):
                    if step < 0:
                        continue

                    expected = totp.at(step * totp.interval)

                    # compare expected vs. given code
                    if hmac.compare_digest(expected, code):
                        matched_step = step
                        break

            previous_step = row["last_used_step"]

            valid = (matched_step is not None
                     and (previous_step is None or matched_step > previous_step))

            if not valid:
                connection.execute("""
                    UPDATE pending_logins
                    SET totp_attempts = totp_attempts + 1
                    WHERE token_hash = ?
                """, (hash_token(pending_token),))

                connection.commit()
                return None

            # record the accepted time step to prevent replay
            connection.execute("""
                UPDATE totp_credentials
                SET last_used_step = ?
                WHERE user_id = ?
            """, (matched_step, row["user_id"]))

            connection.execute("""
                DELETE FROM pending_logins
                WHERE token_hash = ?
            """, (hash_token(pending_token),))

            # create an authenticated session in the same transaction
            session_token = secrets.token_urlsafe(32)
            csrf_token = secrets.token_urlsafe(32)

            connection.execute("""
                INSERT INTO sessions (token_hash, user_id, csrf_token, expires_at)
                VALUES (?, ?, ?, ?)
            """, (hash_token(session_token), row["user_id"], csrf_token, now + SESSION_DURATION))

            connection.commit()

            return session_token

        except Exception:
            connection.rollback()
            raise