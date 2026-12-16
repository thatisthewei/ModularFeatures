import smtplib
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles

from auth import authenticate_user
from database import get_user_by_id
from email_otp import create_challenge, invalidate_challenge, verify_challenge, CODE_DURATION
from security import *

from email_demo.src.email_sender import send_email
from email_demo.src.template_renderer import render_message

# FOR TOTP TESTS
from totp import *

BASE_DIR = Path(__file__).resolve().parent
SESSION_COOKIE = "demo_session"
PENDING_COOKIE = "demo_pending"

# HTTP is only for this loopback-bound demo
# Production deployments must use HTTPs and secure=True
COOKIE_SECURE = False

app = FastAPI(
    title="Two-Step Login Demo",
    description="Local authentication proof of concept."
)

app.mount(
    "/static",
     StaticFiles(directory=BASE_DIR / "static"),
    name="static")

templates = Jinja2Templates(
    directory=BASE_DIR / "templates"
)


def set_cookie(response, name: str, token: str, max_age: int):
    """Set the browser's session cookie."""

    response.set_cookie(
        key=name,
        value=token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="strict",
        path="/",
        max_age=max_age
    )


def current_user(request: Request):
    """Return the authenticated user or None."""

    session = get_session(request.cookies.get(SESSION_COOKIE))

    if not session or session["user_id"] is None:
        return None

    return get_user_by_id(session["user_id"])


def login_form(request: Request, csrf_token: str, message=None):
    """Render the login form with its CSRF token."""
    response = templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "csrf_token": csrf_token,
            "message": message
        }
    )

    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse(url="/login", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    """Display the login form."""

    if current_user(request):
        return RedirectResponse("/dashboard", status_code=303)

    token, csrf_token = create_session()

    response = login_form(request, csrf_token)
    set_cookie(response, SESSION_COOKIE, token, max_age=600)
    return response


@app.post("/login", response_class=HTMLResponse)
def login(
        request: Request,
        email: Annotated[str, Form(max_length=254)],
        password: Annotated[str, Form(max_length=1024)],
        csrf_token: Annotated[str, Form()]
):
    """ Validate credentials. """

    anonymous_token = request.cookies.get(SESSION_COOKIE)
    session = get_session(anonymous_token)

    if not session or session["user_id"] is not None:
        raise HTTPException(status_code=403, detail="Invalid login session.")

    if not valid_csrf(session, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    email_key = "email:" + email.strip().casefold()
    client_ip = request.client.host if request.client else "unknown"
    ip_key = "ip:" + client_ip

    limited = (
        is_rate_limited(email_key)
        or is_rate_limited(ip_key)
    )

    user = None if limited else authenticate_user(email, password)

    if user is None:
        if not limited:
            record_failed_attempt(email_key)
            record_failed_attempt(ip_key)

        return login_form(
            request,
            session["csrf_token"],
            "Invalid email or password."
        )

    clear_failed_attempts(email_key)

    # Prevent repeated email requests
    if not reserve_otp_send(user["id"]):
        return login_form(
            request,
            session["csrf_token"],
            "Verification temporarily unavailable. Try again later."
        )

    challenge_id = None
    pending_token = None

    try:
        challenge_id, code = create_challenge(user["id"])

        # Create a restricted login session
        pending_token, _ = create_pending_login(user["id"], challenge_id)

        # Use the existing email notification demo
        subject, body, html_body = render_message(
            template_name="login_code",
            variables={
                "name": "User",
                "code": code,
                "expires_in_minutes": CODE_DURATION // 60
            },
            recipient_email=user["email"]
        )

        send_email(
            recipient=user["email"],
            subject=subject or "Your login verification code",
            body=body,
            html_body=html_body
        )

    except (smtplib.SMTPException, OSError, ValueError, KeyError) as e:
        print(f"Email verification failed: {type(e).__name__}")

        # Failed email delivery must never authorize a login.
        if pending_token:
            delete_pending_login(pending_token)

        if challenge_id:
            invalidate_challenge(challenge_id)

        return login_form(
            request,
            session["csrf_token"],
            "Verification email could not be sent."
        )

    # Destroy the anonymous login session
    delete_session(anonymous_token)

    response = RedirectResponse("/verify", status_code=303)

    response.delete_cookie(SESSION_COOKIE, path="/")
    set_cookie(response, PENDING_COOKIE, pending_token, max_age=300)
    response.headers["Cache-Control"] = "no-store"

    return response


@app.get("/verify", response_class=HTMLResponse)
def verify_page(request: Request):
    pending = get_pending_login(request.cookies.get(PENDING_COOKIE))

    if pending is None or pending["stage"] != "email":
        return RedirectResponse("/login", status_code=303)

    response = templates.TemplateResponse(
        request=request,
        name="verify.html",
        context={
            "csrf_token": pending["csrf_token"],
            "message": None
        }
    )
    response.headers["Cache-Control"] = "no-store"
    return response

@app.post("/verify", response_class=HTMLResponse)
def verify(request: Request, code: Annotated[str, Form(max_length=64)], csrf_token: Annotated[str, Form()]):
    pending_token = request.cookies.get(PENDING_COOKIE)
    pending = get_pending_login(pending_token)

    if pending is None:
        raise HTTPException(403, "Verification session expired.")

    if pending["stage"] != "email":
        raise HTTPException(status_code=403, detail="Invalid verification stage.")

    if not valid_csrf(pending, csrf_token):
        raise HTTPException(403, "Invalid CSRF token.")

    user = get_user_by_id(pending["user_id"])

    is_valid = (
        user is not None
        and verify_challenge(
            user_id=pending["user_id"],
            challenge_id=pending["challenge_id"],
            code=code
        )
    )

    if not is_valid:
        response = templates.TemplateResponse(
            request=request,
            name="verify.html",
            context={
                "csrf_token": pending["csrf_token"],
                "message": "Invalid or expired verification code."
            }
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    # Email OTP has been verified and consumed
    if get_enrollment_status(user["id"]):
        # TOTP is enabled
        new_pending_token = advance_pending_to_totp(pending_token)

        if new_pending_token is None:
            raise HTTPException(403, "Verification session expired.")

        response = RedirectResponse("/verify/totp", status_code=303)

        response.delete_cookie(SESSION_COOKIE, path="/")

        set_cookie(response, PENDING_COOKIE, new_pending_token, max_age=300)

        response.headers["Cache-Control"] = "no-store"
        return response

    # No TOTP enrollment:
    # Retain the existing email-only login behaviour

    # OTP is now consumed and cannot be reused
    delete_pending_login(pending_token)

    # Create a completely new authenticated session
    session_token, _ = create_session(user_id=user["id"])

    response = RedirectResponse("/dashboard", status_code=303)

    response.delete_cookie(PENDING_COOKIE, path="/")
    set_cookie(response, SESSION_COOKIE, session_token, max_age=1800)
    response.headers["Cache-Control"] = "no-store"

    return response


@app.get("/verify/totp", response_class=HTMLResponse)
def totp_verify_page(request: Request):
    """
    Show the authenticator verification form.

    :param request:
    :return:
    """

    pending = get_pending_login(request.cookies.get(PENDING_COOKIE))

    if pending is None or pending["stage"] != "totp":
        return RedirectResponse("/login", status_code=303)

    response = templates.TemplateResponse(
        request=request,
        name="totp_verify.html",
        context={
            "csrf_token": pending["csrf_token"],
            "message": None
        }
    )

    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/verify/totp", response_class=HTMLResponse)#
def totp_verify(request: Request, code: Annotated[str, Form(max_length=64)], csrf_token: Annotated[str, Form()]):
    """
    Complete authentication after valid TOTP

    :param request:
    :param code:
    :param csrf_token:
    :return:
    """

    pending_token = request.cookies.get(PENDING_COOKIE)
    pending = get_pending_login(pending_token)

    if pending is None or pending["stage"] != "totp":
        raise HTTPException(status_code=403, detail="Invalid verification session.")

    if not valid_csrf(pending, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    session_token = complete_totp_login(pending_token, code)

    if session_token is None:
        response = templates.TemplateResponse(
            request=request,
            name="totp_verify.html",
            context={
                "csrf_token": pending["csrf_token"],
                "message": "Invalid code, expired session, or too many attempts."
            }
        )

        response.headers["Cache-Control"] = "no-store"
        return response

    # All required verification steps complete
    response = RedirectResponse("/dashboard", status_code=303)

    response.delete_cookie(PENDING_COOKIE, path="/")
    set_cookie(response, SESSION_COOKIE, session_token, max_age=SESSION_DURATION)

    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    user = current_user(request)

    if user is None:
        return RedirectResponse("/login", status_code=303)

    session = get_session(request.cookies.get(SESSION_COOKIE))

    response = templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "email": user["email"],
            "csrf_token": session["csrf_token"]
        }
    )
    response.headers["Cache-Control"] = "no-store"

    return response


@app.post("/logout")
def logout(request: Request, csrf_token: Annotated[str, Form()]):
    token = request.cookies.get(SESSION_COOKIE)
    session = get_session(token)

    if not session or session["user_id"] is None or not valid_csrf(session, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid logout request.")

    delete_session(token)

    response = RedirectResponse(
        url="/login",
        status_code=303
    )
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.headers["Cache-Control"] = "no-store"

    return response


@app.get("/totp/setup", response_class=HTMLResponse)
def totp_setup_page(request: Request):
    """Show the TOTP enrollment page."""

    user = current_user(request)

    if user is None:
        return RedirectResponse("/login", status_code=303)

    session = get_session(request.cookies.get(SESSION_COOKIE))

    enabled = get_enrollment_status(user["id"])

    uri = None
    if not enabled:
        uri = get_pending_setup_uri(user["id"], user["email"])

    response = templates.TemplateResponse(
        request=request,
        name="totp_setup.html",
        context={
            "csrf_token": session["csrf_token"],
            "qr_code": build_qr_code(uri) if uri else None,
            "message": None,
            "enabled": enabled
        }
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/totp/setup", response_class=HTMLResponse)
def start_totp_setup(request: Request,
                     password: Annotated[str, Form(max_length=1024)],
                     csrf_token: Annotated[str, Form()]):
    """Generate a TOTP secret after password confirmation."""

    user = current_user(request)

    if user is None:
        raise HTTPException(403, "Authentication required.")

    session = get_session(request.cookies.get(SESSION_COOKIE))

    if not valid_csrf(session, csrf_token):
        raise HTTPException(403, detail="Invalid CSRF token.")

    # Confirm account ownership before changing MFA settings.
    confirmed_user = authenticate_user(user["email"], password)

    if confirmed_user is None:
        raise HTTPException(403, detail="Invalid credentials.")

    if get_enrollment_status(confirmed_user["id"]):
        raise HTTPException(409, detail="TOTP is already enabled.")

    provisioning_uri = create_totp_setup(user_id=user["id"], email=user["email"])

    response = templates.TemplateResponse(
        request=request,
        name="totp_setup.html",
        context={
            "csrf_token": session["csrf_token"],
            "qr_code": build_qr_code(provisioning_uri),
            "message": (
                "Scan the QR code with your authenticator app."
                "TOTP is not enabled yet."
            ),
            "enabled": False
        }
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/totp/confirm", response_class=HTMLResponse)
def confirm_totp(request: Request, code: Annotated[str, Form(max_length=64)], csrf_token: Annotated[str, Form()]):
    """Confirm and activate an authenticator enrollment for a user.

    :param request:     Request object.
    :param code:        Authenticator code.
    :param csrf_token:  CSRF token.

    :return:            Response object: either redirect to setup or raising HTTPException
    """

    user = current_user(request)

    if user is None:
        raise HTTPException(403, "Authentication required.")

    session = get_session(request.cookies.get(SESSION_COOKIE))

    # Check whether CSRF token is valid
    if not valid_csrf(session, csrf_token):
        raise HTTPException(403, detail="Invalid CSRF token.")

    # Verify enrollment code
    if confirm_totp_setup(user["id"], code):
        return RedirectResponse("/totp/setup", status_code=303)

    # get the uri of a pending setup
    uri = get_pending_setup_uri(user["id"], user["email"])

    response = templates.TemplateResponse(
        request=request,
        name="totp_setup.html",
        context={
            "csrf_token": session["csrf_token"],
            "qr_code": build_qr_code(uri) if uri else None,
            "message": (
                "Invalid code, expired setup, or too many attempts."
                "Start a new setup if necessary."
            ),
            "enabled": False
        }
    )

    response.headers["Cache-Control"] = "no-store"
    return response