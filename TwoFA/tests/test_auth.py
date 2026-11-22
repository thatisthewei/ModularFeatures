import pytest

import database
from auth import hash_password, verify_password, authenticate_user

@pytest.fixture
def test_database(tmp_path, monkeypatch):
    """Create an isolated SQL database for each test."""
    db_path = tmp_path / "test.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    database.init_db()
    return db_path


def test_password_hashing():
    password = "ExamplePassword123!"

    password_hash = hash_password(password)

    assert password_hash != password
    assert password_hash.startswith("$argon2id$")
    assert verify_password(password, password_hash)


def test_wrong_password():
    password_hash = hash_password("CorrectPassword123!")

    assert not verify_password("WrongPassword123!", password_hash)


def test_successful_authentication(test_database):
    email = "test@email.com"
    password = "1234567890"

    database.create_user(email, hash_password(password))

    user = authenticate_user(email, password)

    assert user is not None
    assert user["email"] == email


def test_unknown_user(test_database):
    user = authenticate_user(
        "not.correct@email.com",
        "1234567890"
    )

    assert user is None


def test_duplicate_user(test_database):
    import sqlite3

    email = "test@email.com"
    password_hash = hash_password("1234567890")

    database.create_user(email, password_hash)

    with pytest.raises(sqlite3.IntegrityError):
        database.create_user(email, password_hash)