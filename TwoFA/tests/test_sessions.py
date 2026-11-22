import re

import pytest
from fastapi.testclient import TestClient

import database
from auth import hash_password
from TwoFA.main import app
from security import create_session, get_session


def authenticate_test_client(client):
    """Create an authenticated session for session-specific tests."""
    user = database.get_user_by_email("test@demo.com")

    token, _ = create_session(user_id=user["id"])

    client.cookies.set("demo_session", token, path="/")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")

    database.init_db()

    database.create_user(
        email="test@demo.com",
        password_hash=hash_password("1234567890")
    )

    with TestClient(app) as test_client:
        yield test_client


def get_csrf_token(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)

    assert match is not None
    return match.group(1)


def login(client, password="1234567890"):
    page = client.get("/login")
    csrf_token = get_csrf_token(page.text)

    return client.post(
        "/login",
        data={
            "email": "test@demo.com",
            "password": password,
            "csrf_token": csrf_token
        },
        follow_redirects=False
    )


def test_invalid_password(client):
    response = login(client, password="WrongPassword")

    assert response.status_code == 200
    assert "Invalid email or password." in response.text

    session = get_session(client.cookies.get("demo_session"))
    assert session["user_id"] is None


def test_dashboard_requires_login(client):
    response = client.get(
        "/dashboard",
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_login_requires_csrf(client):
    client.get("/login")

    response = client.post(
        "/login",
        data={
            "email": "test@demo.com",
            "password": "1234567890",
            "csrf_token": "invalid"
        }
    )

    assert response.status_code == 403


def test_logout_invalidates_session(client):
    authenticate_test_client(client)

    dashboard = client.get("/dashboard")

    assert dashboard.status_code == 200

    csrf_token = get_csrf_token(dashboard.text)

    response = client.post(
        "/logout",
        data={"csrf_token": csrf_token},
        follow_redirects=False
    )

    assert response.status_code == 303

    protected = client.get(
        "/dashboard",
        follow_redirects=False
    )

    assert protected.status_code == 303


def test_invalid_logout_csrf(client):
    authenticate_test_client(client)

    response = client.post(
        "/logout",
        data={"csrf_token": "invalid"},
    )

    assert response.status_code == 403

    assert client.get("/dashboard").status_code == 200


def test_rate_limiting(client):
    for _ in range(5):
        response = login(client, "WrongPassword")
        assert "Invalid email or password." in response.text

    # After 5 wrong attempts, even correct credentials should be refused
    response = login(client)

    assert response.status_code == 200
    assert "Invalid email or password." in response.text

