import hashlib
import hmac
import os
import secrets
import time

from contextlib import closing

from dotenv import load_dotenv

from database import get_connection

CODE_DURATION = 5 * 60  # in minutes
MAX_ATTEMPTS = 5


def get_hmac_key() -> bytes:
    """Load the secret key for OTP verification."""
    load_dotenv()

    key_hex = os.environ["OTP_HMAC_KEY"]
    key = bytes.fromhex(key_hex)

    if len(key) != 32:
        raise ValueError("Invalid OTP secret configuration.")

    return key


def hash_code(challenge_id: str, code: str) -> str:
    """Create a keyed verification value for an OTP."""
    message = f"{challenge_id}:{code}".encode("utf-8")

    return hmac.new(get_hmac_key(), message, hashlib.sha256).hexdigest()


def create_challenge(user_id: int) -> tuple[str, str]:
    """Create a new login verification challenge."""
    challenge_id = secrets.token_urlsafe(32)
    code = f"{secrets.randbelow(100_000_000):08d}"
    now = int(time.time())

    with closing(get_connection()) as connection:
        connection.execute("BEGIN IMMEDIATE")

        try:
            # Invalidate older challenged for this user
            connection.execute("""
                UPDATE login_challenges
                SET consumed_at = ?
                WHERE user_id = ? AND consumed_at IS NULL
            """, (now, user_id))

            connection.execute("""
                INSERT INTO login_challenges (id, user_id, code_hash, expires_at)
                VALUES (?, ?, ?, ?)
            """, (challenge_id, user_id, hash_code(challenge_id, code), now + CODE_DURATION))

            connection.commit()

        except Exception:
            connection.rollback()
            raise

    return challenge_id, code


def verify_challenge(user_id: int, challenge_id: str, code: str) -> bool:
    """Atomically verify and consume a login challenge."""
    now = int(time.time())

    with closing(get_connection()) as connection:
        # Serialize concurrent verification attempts
        connection.execute("BEGIN IMMEDIATE")

        try:
            row = connection.execute("""
                    SELECT code_hash, attempts, expires_at, consumed_at
                    FROM login_challenges
                    WHERE id = ? AND user_id = ?
                """, (challenge_id, user_id)).fetchone()

            if (
                    row is None
                    or row["consumed_at"] is not None
                    or row["expires_at"] <= now
                    or row["attempts"] >= MAX_ATTEMPTS
            ):
                connection.commit()
                return False

            valid_format = len(code) == 8 and code.isascii() and code.isdecimal()

            valid_code = valid_format and hmac.compare_digest(row["code_hash"], hash_code(challenge_id, code))

            if valid_code:
                connection.execute("""
                    UPDATE login_challenges
                    SET consumed_at = ?
                    WHERE id = ?
                """, (now, challenge_id))
            else:
                connection.execute("""
                    UPDATE login_challenges
                    SET attempts = attempts + 1
                    WHERE id = ?
                """, (challenge_id,))

            connection.commit()
            return valid_code

        except Exception:
            connection.rollback()
            raise


def invalidate_challenge(challenge_id: str) -> None:
    """Invalidate an OTP challenge without verifying it."""

    with closing(get_connection()) as connection:
        with connection:
            connection.execute("""
                UPDATE login_challenges
                SET consumed_at = ?
                WHERE id = ? AND consumed_at IS NULL
            """, (int(time.time()), challenge_id))