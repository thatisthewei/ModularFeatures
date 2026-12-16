import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

import database
import main

from auth import hash_password

import pyotp
from cryptography.fernet import Fernet
from security import get_session, get_pending_login


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(
        database, "DB_PATH", tmp_path / "test.db"
    )
    monkeypatch.setenv("OTP_HMAC_KEY", "ab" * 32)

    database.init_db()

    database.create_user(
        "test@demo.com",
        hash_password("1234567890"),
    )

    sent_emails = []

    def fake_send_email(recipient, subject, body, html_body = None):
        sent_emails.append({
            "recipient": recipient,
            "subject": subject,
            "body": body,
            "html_body": html_body
        })

    monkeypatch.setattr(main, "send_email", fake_send_email)

    with TestClient(main.app) as test_client:
        yield test_client, sent_emails


def extract_csrf(html):
    match = re.search(
        r'name="csrf_token"\s+value="([^"]+)"',
        html,
    )
    assert match is not None
    return match.group(1)


def start_login(client):
    page = client.get("/login")
    csrf = extract_csrf(page.text)

    return client.post(
        "/login",
        data={
            "email": "test@demo.com",
            "password": "1234567890",
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )


def enable_test_totp(monkeypatch) -> pyotp.TOTP:
    """Enable TOTP in the isolated test database."""

    key = Fernet.generate_key()
    monkeypatch.setenv("TOTP_ENCRYPTION_KEY", key.decode("ascii"))

    secret = pyotp.random_base32()
    encrypted = Fernet(key).encrypt(secret.encode("utf-8")).decode("utf-8")

    user = database.get_user_by_email("test@demo.com")
    assert user is not None

    # First create the TOTP credential
    with database.get_connection() as connection:
        connection.execute("""
            INSERT INTO totp_credentials 
                (user_id, encrypted_secret, enabled, last_used_step)
            VALUES (?, ?, 1, NULL)
        """, (user["id"], encrypted))

    # Verify the database state
    with database.get_connection() as connection:
        row = connection.execute("""
            SELECT enabled, last_used_step
            FROM totp_credentials
            WHERE user_id = ?
        """, (user["id"],)).fetchone()

    assert row is not None
    assert row["enabled"] == 1
    assert row["last_used_step"] is None

    return pyotp.TOTP(secret)


def test_password_only_does_not_authenticate(client):
    browser, sent_emails = client

    response = start_login(browser)

    assert response.status_code == 303, (
        f"Login returned {response.status_code}. "
        f"Response: {response.text[:500]}"
    )
    assert response.headers["location"] == "/verify"
    assert len(sent_emails) == 1

    assert browser.cookies.get("demo_pending") is not None
    assert browser.cookies.get("demo_session") is None

    dashboard = browser.get(
        "/dashboard",
        follow_redirects=False,
    )

    assert dashboard.status_code == 303
    assert dashboard.headers["location"] == "/login"


def test_complete_two_step_login(client):
    browser, sent_emails = client

    start_login(browser)

    # Extract the code from the fake email.
    body = sent_emails[0]["body"]
    match = re.search(r"\b[0-9]{8}\b", body)

    assert match is not None
    code = match.group(0)

    verify_page = browser.get("/verify")
    csrf = extract_csrf(verify_page.text)

    response = browser.post(
        "/verify",
        data={
            "code": code,
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/dashboard"

    assert browser.cookies.get("demo_pending") is None
    assert browser.cookies.get("demo_session") is not None

    dashboard = browser.get("/dashboard")

    assert dashboard.status_code == 200
    assert "test@demo.com" in dashboard.text


def test_wrong_code_does_not_authenticate(client):
    browser, sent_emails = client

    start_login(browser)

    verify_page = browser.get("/verify")
    csrf = extract_csrf(verify_page.text)

    response = browser.post(
        "/verify",
        data={
            "code": "invalid-code",
            "csrf_token": csrf,
        },
    )

    assert response.status_code == 200
    assert "Invalid or expired verification code." in response.text

    assert browser.cookies.get("demo_session") is None


def test_verification_requires_csrf(client):
    browser, _ = client

    start_login(browser)

    response = browser.post(
        "/verify",
        data={
            "code": "12345678",
            "csrf_token": "invalid",
        },
    )

    assert response.status_code == 403


def test_expired_code_is_rejected(client):
    browser, sent_emails = client

    start_login(browser)

    body = sent_emails[0]["body"]
    code = re.search(r"\b[0-9]{8}\b", body).group(0)

    # Expire the challenge while keeping the pending session valid.
    with sqlite3.connect(database.DB_PATH) as connection:
        connection.execute(
            "UPDATE login_challenges SET expires_at = 0"
        )

    page = browser.get("/verify")
    csrf = extract_csrf(page.text)

    response = browser.post(
        "/verify",
        data={"code": code, "csrf_token": csrf},
    )

    assert "Invalid or expired verification code." in response.text
    assert browser.cookies.get("demo_session") is None


def test_email_failure_does_not_authenticate(client, monkeypatch):
    browser, _ = client

    def fail_delivery(*args, **kwargs):
        raise OSError("Simulated SMTP failure")

    monkeypatch.setattr(main, "send_email", fail_delivery)

    response = start_login(browser)

    assert response.status_code == 200
    assert "Verification email could not be sent." in response.text

    assert browser.cookies.get("demo_pending") is None

    dashboard = browser.get(
        "/dashboard",
        follow_redirects=False,
    )

    assert dashboard.status_code == 303


def test_email_then_totp_login(client, monkeypatch):
    browser, sent_emails = client

    totp = enable_test_totp(monkeypatch)

    # Step 1: Password verification
    response = start_login(browser)

    assert response.status_code == 303
    assert response.headers["location"] == "/verify"
    assert len(sent_emails) == 1

    # Step 2: Email OTP verification.
    email_code = re.search(r"\b[0-9]{8}\b", sent_emails[0]["body"]).group(0)

    page = browser.get("/verify")
    csrf = extract_csrf(page.text)
    # print("CSRF:", csrf)

    response = browser.post(
        "/verify",
        data={"code": email_code, "csrf_token": csrf},
        follow_redirects=False
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/verify/totp"

    # No authenticated session yet.
    session_token = browser.cookies.get("demo_session")
    session = get_session(session_token)

    assert session is None or session["user_id"] is None


    dashboard = browser.get("/dashboard", follow_redirects=False)

    assert dashboard.status_code == 303
    assert dashboard.headers["location"] == "/login"

    # Step 3: Authenticator verification
    page = browser.get("/verify/totp")
    assert page.status_code == 200

    csrf = extract_csrf(page.text)

    response = browser.post(
        "/verify/totp",
        data={"code": totp.now(), "csrf_token": csrf},
        follow_redirects=False
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/dashboard"

    assert browser.cookies.get("demo_pending") is None
    assert browser.cookies.get("demo_session") is not None

    assert browser.get("/dashboard").status_code == 200


def test_totp_cannot_skip_email(client, monkeypatch):
    browser, _ = client

    totp = enable_test_totp(monkeypatch)

    # A password has not been verified
    response = browser.post(
        "/verify/totp",
        data={"code": totp.now(), "csrf_token": "invalid"}
    )

    assert response.status_code == 403
    assert browser.cookies.get("demo_session") is None


def test_totp_replay_is_rejected(client, monkeypatch):
    browser, sent_emails = client
    totp = enable_test_totp(monkeypatch)

    assert totp.verify(totp.now())

    start_login(browser)

    email_code = re.search(r"\b[0-9]{8}\b", sent_emails[0]["body"]).group(0)

    csrf = extract_csrf(browser.get("/verify").text)

    browser.post(
        "/verify",
        data={"code": email_code, "csrf_token": csrf},
        follow_redirects=False
    )

    csrf = extract_csrf(browser.get("/verify/totp").text)

    code = totp.now()

    pending_token = browser.cookies.get("demo_pending")
    pending = get_pending_login(pending_token)

    assert pending is not None
    assert pending["stage"] == "totp"
    assert pending["totp_attempts"] == 0

    response = browser.post(
        "/verify/totp",
        data={"code": code, "csrf_token": csrf},
        follow_redirects=False
    )

    assert response.status_code == 303, (
        f"Expected successful TOTP verification, "
        f"got {response.status_code}. "
        f"Response: {response.text[-500:]}"
    )

    # The pending session was consumed
    replay = browser.post(
        "/verify/totp",
        data={"code": code, "csrf_token": csrf}
    )

    assert replay.status_code == 403

