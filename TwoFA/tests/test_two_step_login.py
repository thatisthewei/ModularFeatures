import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

import database
import main

from auth import hash_password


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

    def fake_send_email(recipient, subject, body):
        sent_emails.append({
            "recipient": recipient,
            "subject": subject,
            "body": body,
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
