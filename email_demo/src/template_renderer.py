from pathlib import Path
from string import Template

from .branded_email import TEMPLATE_FILE, render_email

TEMPLATE_DIR = Path(__file__).parent.parent / "templates"

ALLOWED_TEMPLATES = {
    "registration_success",
    "topic_notification",
    "deadline_reminder",
    "login_code"
    # insert more late
}


def render_message(template_name: str, variables: dict, recipient_email: str) -> tuple[str | None, str, str | None]:
    """
    Return (subject, text_body, html_body).
    Prefer a branded HTML template when available.
    Otherwise, use the existing TXT template.

    :param template_name:
    :param variables:
    :param recipient_email:
    :return:
    """

    html_kinds = {
        "login_code": "login_code",
        "topic_notification": "notification",
        "registration_success": "registration",
        "deadline_reminder": "reminder"
    }

    if template_name in html_kinds and TEMPLATE_FILE.is_file():
        kind = html_kinds[template_name]

        options = {
            "kind": kind,
            "recipient_name": variables["name"],
            "recipient_email": recipient_email
        }

        if kind == "login_code":
            options["code"] = variables["code"]
            options["expires_minutes"] = variables["expires_in_minutes"]

        elif kind == "notification":
            options["notification"] = variables["content"]

        subject, html_body, text_body = render_email(**options)

        return subject, text_body, html_body

    text_body = render_template(template_name, variables)

    return None, text_body, None


def render_template(template_name: str, variables: dict[str, str | int]) -> str:
    """
    Load a text template and replace its placeholders.
    :param template_name:   name of the template to load
    :param variables:
    :return:
    """

    if template_name not in ALLOWED_TEMPLATES:
        raise ValueError(f"Unknown template {template_name}")

    template_path = TEMPLATE_DIR / f"{template_name}.txt"
    template_content = template_path.read_text(encoding="utf-8")

    template = Template(template_content)

    try:
        return template.substitute(variables)
    except KeyError as e:
        raise ValueError(f"Missing template variable: {e.args[0]}") from e


if __name__ == "__main__":

    body = render_template(
        "registration_success",
        {"name": "Admin"}
    )

    print(body)