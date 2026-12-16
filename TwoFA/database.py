import sqlite3
from pathlib import Path

from contextlib import closing

DB_PATH = Path(__file__).resolve().parent / "demo.db"


def get_connection():
    """ Open a connection to the local SQLite database."""

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    """ Create the users, sessions and login tables if it does not exist. """

    with get_connection() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER,
                csrf_token TEXT NOT NULL,
                expires_At INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS login_attempts (
                identifier TEXT PRIMARY KEY,
                 attempts INTEGER NOT NULL,
                 first_attempt_at INTEGER NOT NULL
            )
        """)

        # table for login challenges after login (2FA / OTP)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS login_challenges (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                code_hash TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                expires_at INTEGER NOT NULL,
                consumed_at INTEGER,
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """)

        # table to store temporary login attempts
        connection.execute("""
            CREATE TABLE IF NOT EXISTS pending_logins (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                challenge_id TEXT NOT NULL,
                csrf_token TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                stage TEXT NOT NULL DEFAULT 'email',
                totp_attempts INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """)

        columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(pending_logins)"
            )
        }

        if "stage" not in columns:
            connection.execute("""
                ALTER TABLE pending_logins
                ADD COLUMN stage TEXT NOT NULL DEFAULT 'email'
            """)

        if "totp_attempts" not in columns:
            connection.execute("""
                ALTER TABLE pending_logins
                ADD COLUMN totp_attempts INTEGER NOT NULL DEFAULT 0
            """)

        # table to limit email code sending for a user
        connection.execute("""
            CREATE TABLE IF NOT EXISTS otp_send_limits (
                user_id INTEGER PRIMARY KEY,
                window_start INTEGER NOT NULL,
                send_count INTEGER NOT NULL,
                last_sent_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """)

        # table for totp
        connection.execute("""
            CREATE TABLE IF NOT EXISTS totp_credentials (
                user_id INTEGER PRIMARY KEY,
                encrypted_secret TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled in (0, 1)),
                enrollment_expires_at INTEGER,
                enrollment_attempts INTEGER NOT NULL DEFAULT 0,
                last_used_step INTEGER,
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """)




def create_user(email: str, password_hash: str):
    """ Store a new user with a hashed password. """

    with get_connection() as connection:
        connection.execute("""
            INSERT INTO users (email, password_hash)
            VALUES (?, ?)
        """, (email, password_hash))


def get_user_by_email(email: str):
    """ Find a user by email address. """
    with get_connection() as connection:
        row = connection.execute("""
            SELECT id, email, password_hash, is_active
            FROM users
            WHERE email = ?
            """, (email,)).fetchone()

    return dict(row) if row else None


def get_user_by_id(user_id: int):
    """Fina an active user by ID."""

    with closing(get_connection()) as connection:
        row = connection.execute("""
            SELECT id, email, is_active
            FROM users
            WHERE id = ? AND is_active = 1
        """, (user_id,)).fetchone()

    return dict(row) if row else None