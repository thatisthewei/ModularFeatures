# Two-Step Login Demo

A small Python proof of concept demonstrating email-based two-step login verification using FastAPI, SQLite, and Gmail SMTP.

The application requires users to verify their password and then enter a one-time code sent to their registered email address before accessing a protected dashboard.

This project is intended for **local learning and demonstration purposes**, not production deployment.

## Features

- Web-based login using FastAPI and HTML templates
- SQLite database for local user storage
- Password hashing and verification with Argon2id
- Eight-digit email verification codes
- OTP expiration after 5 minutes
- Maximum of 5 incorrect OTP attempts per challenge
- Single-use OTPs stored as HMAC verification values
- Server-side sessions and protected dashboard
- CSRF protection for login, verification, and logout
- Basic rate limiting for login attempts and OTP email requests
- Reuse of the SMTP email sender from `email_demo/`
- Automated tests using pytest

## Project Structure

```text
ModularFeatures/
├── email_demo/
│   ├── src/
│   │   ├── email_sender.py
│   │   └── template_renderer.py
│   ├── templates/
│   │   └── login_code.txt
│   └── .env
│
├── 2FA/
│   ├── main.py
│   ├── auth.py
│   ├── database.py
│   ├── security.py
│   ├── email_otp.py
│   ├── create_demo_user.py
│   ├── templates/
│   │   ├── login.html
│   │   ├── verify.html
│   │   └── dashboard.html
│   ├── static/
│   │   └── login.css
│   ├── tests/
│   ├── requirements.txt
│   ├── .env
│   └── demo.db
│
└── .gitignore
```

The `.env` files and `demo.db` are local files and must not be committed to Git.

## Requirements

- Python 3.13
- A Gmail test account with two-step verification enabled
- A Gmail App Password for SMTP authentication
- The `email_demo/` directory from this repository

The application uses the following Python packages:

- `fastapi`
- `uvicorn`
- `jinja2`
- `python-multipart`
- `argon2-cffi`
- `python-dotenv`
- `pytest`
- `httpx`

## Getting Started

### 1. Clone the repository

```bash
git clone https://github.com/thatisthewei/ModularFeatures.git
cd ModularFeatures/2FA
```

### 2. Create a virtual environment

On macOS or Linux:

```bash
python3.13 -m venv .venv
source .venv/bin/activate
```

Install the dependencies:

```bash
python -m pip install -r requirements.txt
```

Ensure that `requirements.txt` includes all packages listed in the Requirements section, including `python-dotenv`, which is used by the email sender and OTP module.

### 3. Configure Gmail SMTP

Create a file named `.env` inside `email_demo/`:

```dotenv
SMTP_HOST=smtp.gmail.com
SMTP_PORT=465
SMTP_USER=your-test-account@gmail.com
SMTP_PASSWORD=your-gmail-app-password
```

Use a dedicated Gmail test account. The SMTP password must be a Gmail App Password, not your normal Google account password.

The SMTP sender uses SSL/TLS on port 465.

The existing `email_demo/src/email_sender.py` must load this configuration explicitly from `email_demo/.env`, as the Two-Step Login Demo also maintains its own `.env` file.

### 4. Configure the OTP secret

Generate a random secret key:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Create `2FA/.env` and insert the generated value:

```dotenv
OTP_HMAC_KEY=your-generated-64-character-hex-key
```

The OTP HMAC key is used to protect verification codes stored in SQLite.

Never hardcode or commit the real secret.

### 5. Create a demo user

From the `2FA/` directory, run:

```bash
python create_demo_user.py
```

Enter an email address and password when prompted.

Example:

```text
Email: your-test-account@gmail.com
Password:
Confirm password:
Demo user created successfully.
```

The email address must be one you control and can receive verification messages at.

The setup script creates the local SQLite database if necessary and stores the password as an Argon2id hash.

### 6. Start FastAPI

From the `2FA/` directory:

```bash
PYTHONPATH=.. python -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

The `PYTHONPATH=..` setting allows the application to import the existing email sender from the neighboring `email_demo/` directory.

Open the application in your browser:

**http://127.0.0.1:8000/login**

Do not expose this development server to the public internet.

## Login Workflow

1. Open `/login` and enter the registered email address and password.
2. The application checks the password against the Argon2id hash in SQLite.
3. If valid, an eight-digit verification code is generated and sent by email.
4. The browser receives a restricted pending-login session and is redirected to `/verify`.
5. Enter the received verification code.
6. If the code is valid, a new authenticated session is created and the browser is redirected to `/dashboard`.
7. Use the logout button to invalidate the session.

**Password verification alone does not grant dashboard access.**

The OTP must also be successfully verified.

## Security Controls

| Control | Configuration |
|---|---|
| Password hashing | Argon2id |
| OTP format | 8 numerical digits |
| OTP expiration | 5 minutes |
| Incorrect OTP attempts | Maximum 5 per challenge |
| OTP storage | HMAC-SHA256 verification value |
| OTP reuse | Not allowed |
| OTP email cooldown | 60 seconds |
| OTP email limit | Maximum 3 within 15 minutes |
| Login attempt limit | 5 failed attempts within 15 minutes |
| Authenticated session | 30 minutes |
| CSRF protection | Per-session token |

The application stores session-token hashes rather than raw session tokens in SQLite.

Browser cookies use `HttpOnly` and `SameSite=Strict`.

The current configuration allows HTTP cookies only because the demo runs locally on `127.0.0.1`. Production deployments would require HTTPS and `Secure` cookies.

**Security limitation:** Email-based verification is not phishing-resistant and should not be treated as equivalent to stronger authenticators such as passkeys or security keys. This demo is not intended to demonstrate NIST-compliant strong MFA.

## Running Tests

The tests use temporary SQLite databases and mocked email sending. They do not require a real SMTP connection.

From the `2FA/` directory:

```bash
PYTHONPATH=.. python -m pytest tests/ -v
```

Individual test modules can be executed separately:

```bash
PYTHONPATH=.. python -m pytest tests/test_auth.py -v
PYTHONPATH=.. python -m pytest tests/test_sessions.py -v
PYTHONPATH=.. python -m pytest tests/test_email_otp.py -v
PYTHONPATH=.. python -m pytest tests/test_two_step_login.py -v
```

Tests should cover password verification, OTP validity and expiration, CSRF protection, session behavior, logout, and the complete two-step login workflow.

## Troubleshooting

### `Verification email could not be sent.`

Possible causes include missing SMTP configuration, invalid Gmail credentials, or a template-rendering error.

Verify that `email_demo/.env` exists and contains the correct SMTP settings.

Ensure `email_sender.py` loads the intended `.env` using an explicit path:

```python
ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=ENV_PATH)
```

The `login_code` email template also requires the variables `name`, `code`, and `expires_in_minutes`.

### `Verification temporarily unavailable. Try again later.`

The OTP email rate limit was reached.

The application allows one code request every 60 seconds and at most three requests within 15 minutes.

Logging out does not reset the limit.

You may use the quick fix of deleting the demo.db and creating it new and adding the test user again.

For local testing, wait for the limit to expire. Avoid disabling rate limiting in any publicly accessible environment.

### `ModuleNotFoundError: No module named 'email_demo'`

Start the application from the `2FA/` directory using:

```bash
PYTHONPATH=.. python -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

### `KeyError` involving SMTP configuration

Check that the SMTP environment variables have been loaded from `email_demo/.env` and not accidentally from `2FA/.env`.

Do not print SMTP passwords while debugging.

### `GET /static/login.css` returns 404

Ensure that the CSS file exists inside `2FA/static/` and that FastAPI mounts the static directory:

```python
app.mount(
    "/static",
    StaticFiles(directory=BASE_DIR / "static"),
    name="static",
)
```



## Limitations and Future Improvements

This project deliberately keeps its architecture small.

Potential future improvements include:

- HTTPS deployment with secure cookie configuration
- More robust, distributed rate limiting
- Automatic cleanup of expired sessions and OTP challenges
- Additional security tests for concurrent requests and replay attempts
- Improved handling of SMTP delivery failures
- TOTP or passkey-based authentication

These are not required to run the current local proof of concept.

## Disclaimer

This project is for educational purposes and local experimentation only.

Do not use real customer accounts or passwords. Do not deploy the current implementation as a production authentication system without a comprehensive security review.