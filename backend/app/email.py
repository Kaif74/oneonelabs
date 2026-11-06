"""Transactional email delivery over SMTP.

Invitations and password resets are only sent when SMTP is configured. There is
no silent fallback: callers receive ``EmailNotConfiguredError`` and surface a
configuration error to the operator.
"""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from app.core.config import get_settings


class EmailError(RuntimeError):
    """Base class for email delivery failures."""


class EmailNotConfiguredError(EmailError):
    """SMTP settings are missing."""


class EmailDeliveryError(EmailError):
    """The SMTP server rejected or could not deliver the message."""


def send_email(*, to: str, subject: str, text: str) -> None:
    settings = get_settings()
    if not settings.email_configured:
        raise EmailNotConfiguredError(
            "Email delivery is not configured. Set ONEONE_SMTP_HOST and "
            "ONEONE_SMTP_FROM."
        )

    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text)

    try:
        if settings.smtp_ssl:
            client: smtplib.SMTP = smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, timeout=20
            )
        else:
            client = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20)
        with client:
            if settings.smtp_starttls and not settings.smtp_ssl:
                client.starttls()
            if settings.smtp_username:
                client.login(settings.smtp_username, settings.smtp_password)
            client.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailDeliveryError(f"Could not send email: {exc}") from exc
