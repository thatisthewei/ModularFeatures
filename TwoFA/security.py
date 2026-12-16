import os
from pathlib import Path
from dotenv import load_dotenv

import hashlib
import hmac
import secrets
import time

from contextlib import closing
from database import get_connection

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(dotenv_path=BASE_DIR / ".env")

PENDING_DURATION = 5 * 60  # in minutes

#OTP_SEND_WINDOW = 15 * 60  # in minutes
#OTP_SEND_COOLDOWN = 60
#OTP_MAX_SENDS = 3

OTP_SEND_WINDOW = int(os.getenv("OTP_SEND_WINDOW", "900"))
OTP_SEND_COOLDOWN = int(os.getenv("OTP_SEND_COOLDOWN", "60"))
OTP_MAX_SENDS = int(os.getenv("OTP_MAX_SENDS", "3"))

SESSION_DURATION = 30 * 60  # in minutes
ANONYMOUS_DURATION = 10 * 60  # in minutes

MAX_ATTEMPTS = 5
ATTEMPT_WINDOW = 15 * 60  # in minutes


def hash_token(token: str) -> str:
    """Hash a randomly generated session token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user_id: int | None = None) -> tuple[str, str]:
    """Create an anonymous or authenticated session."""

    # create cryptic secure token
    token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)

    duration = (
        SESSION_DURATION
        if user_id is not None
        else ANONYMOUS_DURATION
    )

    expires_at = int(time.time()) + duration

    with closing(get_connection()) as connection:
        with connection:
            connection.execute("""
                INSERT INTO sessions 
                    (token_hash, user_id, csrf_token, expires_at)
                VALUES (?, ?, ?, ?)
            """, (hash_token(token), user_id, csrf_token, expires_at))

    return token, csrf_token


# Checking on the serverside, whether the token exists and is valid
# Ideally, we delete the token after a logout
def get_session(token: str | None):
    """Return a valid sessions or None."""
    if not token:
        return None

    with closing(get_connection()) as connection:
        row = connection.execute("""
            SELECT token_hash, user_id, csrf_token
            FROM sessions
            WHERE token_hash = ? AND expires_at > ?
        """, (hash_token(token), int(time.time()))).fetchone()

    return dict(row) if row else None


def delete_session(token: str | None) -> None:
    """Invalidate a session."""
    if not token:
        return

    with closing(get_connection()) as connection:
        with connection:
            connection.execute("""
                DELETE FROM sessions
                WHERE token_hash = ?
            """, (hash_token(token),))


def valid_csrf(session: dict | None, submitted: str) -> bool:
    """Check a submitted CSRF token."""
    if not session:
        return False

    return hmac.compare_digest(session["csrf_token"], submitted)


def is_rate_limited(identifier: str) -> bool:
    """Check whether an identifier exceeded its login limit."""
    now = int(time.time())

    with closing(get_connection()) as connection:
        row = connection.execute("""
            SELECT attempts, first_attempt_at
            FROM login_attempts
            WHERE identifier = ?
        """, (identifier,)).fetchone()

    if row is None:
        return False
    if now - row["first_attempt_at"] > ATTEMPT_WINDOW:
        return False

    return row["attempts"] >= MAX_ATTEMPTS


def record_failed_attempt(identifier:str) -> None:
    """Record a failed authentication attempt."""
    now = int(time.time())

    with closing(get_connection()) as connection:
        with connection:
            connection.execute("""
                INSERT INTO login_attempts (identifier, attempts, first_attempt_at)
                VALUES (?, 1, ?)
                ON CONFLICT (identifier) DO UPDATE SET
                    attempts = CASE
                        WHEN excluded.first_attempt_at - first_attempt_at >= ?
                        THEN 1
                        ELSE attempts + 1
                    END,
                    first_attempt_at = CASE
                        WHEN excluded.first_attempt_at - first_attempt_at >= ?
                        THEN excluded.first_attempt_at
                        ELSE first_attempt_at
                    END 
            """, (identifier, now, ATTEMPT_WINDOW, ATTEMPT_WINDOW))


def clear_failed_attempts(identifier: str) -> None:
    """Clear an identifier's failed attempts."""

    with closing(get_connection()) as connection:
        with connection:
            connection.execute("""
                DELETE FROM login_attempts
                WHERE identifier = ?
            """, (identifier,))



#############
# OTP STUFF #
#############

def create_pending_login(user_id: int, challenge_id: str) -> tuple[str, str]:
    """Create a restricted session for OTP verification."""

    token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    expires_at = int(time.time()) + PENDING_DURATION

    with closing(get_connection()) as connection:
        with connection:
            connection.execute("""
                INSERT INTO pending_logins (token_hash, user_id, challenge_id, csrf_token, expires_at)
                VALUES (?, ?, ?, ?, ?)
            """, (hash_token(token), user_id, challenge_id, csrf_token, expires_at))

    return token, csrf_token


def get_pending_login(token: str | None):
    """Return a valid pending login or None."""

    if not token:
        return None

    with closing(get_connection()) as connection:
        row = connection.execute("""
            SELECT user_id, challenge_id, csrf_token, stage, totp_attempts
            FROM pending_logins
            WHERE token_hash = ? AND expires_at > ?
        """, (hash_token(token), int(time.time()))
        ).fetchone()

    return dict(row) if row else None


def delete_pending_login(token: str | None) -> None:
    """Invalidate a pending login."""

    if not token:
        return

    with closing(get_connection()) as connection:
        with connection:
            connection.execute("""
                DELETE FROM pending_logins
                WHERE token_hash = ?
            """, (hash_token(token),))


def reserve_otp_send(user_id: int) -> bool:
    """Atomically enforce OPT email issuance limits."""

    now = int(time.time())

    with closing(get_connection()) as connection:
        connection.execute("BEGIN IMMEDIATE")

        try:
            row = connection.execute("""
                SELECT window_start, send_count, last_sent_at
                FROM otp_send_limits
                WHERE user_id = ?
            """, (user_id,)).fetchone()

            # No entry for user_id -> create one
            if row is None:
                connection.execute("""
                    INSERT INTO otp_send_limits (user_id, window_start, send_count, last_sent_at)
                    VALUES (?, ?, 1, ?)
                """, (user_id, now, now))

            else:
                new_window = (now - row["window_start"] >= OTP_SEND_WINDOW)

                if now - row["last_sent_at"] < OTP_SEND_COOLDOWN:
                    connection.commit()
                    return False

                if not new_window and row["send_count"] >= OTP_MAX_SENDS:
                    connection.commit()
                    return False

                connection.execute("""
                    UPDATE otp_send_limits
                    SET window_start = ?, send_count = ?, last_sent_at = ?
                    WHERE user_id = ?
                """, (now if new_window else row["window_start"], 1 if new_window else row["send_count"] + 1, now, user_id))

            connection.commit()
            return True

        except Exception:
            connection.rollback()
            return False


def advance_pending_to_totp(token: str) -> str | None:
    """
    Move a verified email login to the TOTP stage. User has 5 minutes for entering authenticator code.

    :param token:
    :return:
    """

    new_token = secrets.token_urlsafe(32)
    new_csrf = secrets.token_urlsafe(32)
    now = int(time.time())

    with closing(get_connection()) as connection:
        connection.execute("BEGIN IMMEDIATE")

        try:
            cursor = connection.execute("""
                UPDATE pending_logins
                SET token_hash = ?,
                    csrf_token = ?,
                    stage = 'totp',
                    totp_attempts = 0,
                    expires_at = ?
                WHERE token_hash = ? AND stage = 'email' and expires_at > ?
            """, (hash_token(new_token), new_csrf, now + 5 * 60,
                  hash_token(token), now))

            connection.commit()

            if cursor.rowcount != 1:
                return None

            return new_token

        except Exception:
            connection.rollback()
            raise