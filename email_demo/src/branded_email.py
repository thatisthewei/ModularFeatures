"""Minimal, reusable NextGrant HTML email renderer.

Uses Python's standard-library string.Template, compatible with the project's
existing text-template approach. No arbitrary HTML or unchecked URLs accepted.
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from pathlib import Path
from string import Template
from urllib.parse import urlsplit

TEMPLATE_FILE = Path(__file__).resolve().parent.parent / "branded_templates" / "nextgrant_email.html"



def _html(value: str) -> str:
    return escape(str(value), quote=True)


def _safe_https_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Action URL must be an absolute HTTPS URL without embedded credentials")
    return _html(url)


def _detail_block(text: str) -> str:
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="margin:0 0 5px;border-collapse:separate;background:#f6f7f2;'
        'border:1px solid #e3e7df;border-radius:8px;">'
        '<tr><td style="padding:18px 20px;font-size:14px;line-height:22px;color:#3e4a42;">'
        + _html(text) + '</td></tr></table>'
    )


def _code_block(code: str, expires_minutes: int) -> str:
    if not (code.isascii() and code.isdecimal() and len(code) in (6, 8)):
        raise ValueError("Verification code must contain 6 or 8 ASCII digits")
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="border-collapse:separate;background:#f4f6f2;border:1px solid #dce2da;border-radius:9px;">'
        '<tr><td align="center" style="padding:27px 12px 25px;">'
        '<p style="margin:0 0 13px;font-size:10px;letter-spacing:1.9px;'
        'text-transform:uppercase;color:#68776b;font-weight:bold;">Your verification code</p>'
        '<p style="margin:0;font-family:Arial,Helvetica,sans-serif;font-size:34px;'
        'line-height:43px;letter-spacing:7px;font-weight:bold;color:#1f3b5a;">'
        + code + '</p>'
        '<p style="margin:13px 0 0;font-size:12px;line-height:18px;color:#7c857c;">'
        f'Expires in {int(expires_minutes)} minutes</p>'
        '</td></tr></table>'
    )


def _button_block(label: str, url: str) -> str:
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'class="button" style="margin:26px 0 0;border-collapse:separate;">'
        '<tr><td align="center" bgcolor="#254a73" style="border-radius:7px;">'
        '<a href="' + _safe_https_url(url) + '" '
        'style="display:inline-block;padding:14px 23px;font-size:14px;line-height:19px;'
        'font-family:Arial,Helvetica,sans-serif;font-weight:bold;text-decoration:none;'
        'border-radius:7px;background:#254a73;color:#ffffff;">'
        + _html(label) + '</a></td></tr></table>'
    )


def render_email(
    *,
    kind: str,
    recipient_name: str,
    recipient_email: str,
    code: str | None = None,
    expires_minutes: int = 5,
    notification: str | None = None,
    action_url: str | None = None,
    action_label: str | None = None,
) -> tuple[str, str, str]:
    """Return (subject, html_body, plain_text_body).

    Kinds: login_code, notification, action_required.
    Caller must supply only user-specific data, never raw HTML.
    """
    variants = {
        "login_code": (
            "Your NextGrant verification code",
            "Account security",
            "Sign-in verification",
            "Confirm your sign-in",
            "Use the following one-time code to finish signing in to NextGrant.",
            "If you did not request this code, you can ignore this message. Never share it with anyone.",
        ),
        "notification": (
            "An update from NextGrant",
            "Notification",
            "Research updates",
            "A new update for you",
            "There is a new update related to your NextGrant activity.",
            "You are receiving this operational notification about your NextGrant account.",
        ),
        "action_required": (
            "Action needed on NextGrant",
            "Action needed",
            "Account update",
            "Your attention is needed",
            "There is something to review in your NextGrant account.",
            "For security, open NextGrant directly if you were not expecting this message.",
        ),
    }
    if kind not in variants:
        raise ValueError(f"Unsupported email kind: {kind}")

    subject, category, eyebrow, title, intro, footnote = variants[kind]
    content_html = ""
    detail = ""
    if kind == "login_code":
        if code is None:
            raise ValueError("login_code requires code")
        content_html = _code_block(code, expires_minutes)
        detail = f"Your verification code is {code}. It expires in {expires_minutes} minutes."
    else:
        if not notification:
            raise ValueError(f"{kind} requires notification text")
        content_html = _detail_block(notification)
        detail = notification

    if bool(action_url) != bool(action_label):
        raise ValueError("action_url and action_label must be supplied together")
    if kind == "action_required" and not action_url:
        raise ValueError("action_required requires a destination URL and button label")

    button_html = _button_block(action_label, action_url) if action_url else ""
    footer_extra = (
        "For optional updates, manage your preferences in your NextGrant account."
        if kind == "notification"
        else "This is an account-related message, not a marketing email."
    )
    html_body = Template(TEMPLATE_FILE.read_text(encoding="utf-8")).substitute(
        subject=_html(subject),
        preheader=_html(intro),
        category=_html(category),
        eyebrow=_html(eyebrow),
        title=_html(title),
        recipient_name=_html(recipient_name),
        recipient_email=_html(recipient_email),
        intro=_html(intro),
        content_html=content_html,
        button_html=button_html,
        footnote=_html(footnote),
        footer_extra=_html(footer_extra),
        year=datetime.now(timezone.utc).year,
    )
    plain = f"{title}\n\nHello {recipient_name},\n\n{intro}\n\n{detail}\n"
    if action_url:
        _safe_https_url(action_url)
        plain += f"\n{action_label}: {action_url}\n"
    plain += f"\n{footnote}\n\nNextGrant\n"
    return subject, html_body, plain
