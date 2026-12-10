import os
import smtplib
import ssl
from email.message import EmailMessage


def smtp_configured():
    configured = all(os.getenv(key, "").strip() for key in (
        "SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM",
    )) and (
        os.getenv("SMTP_PASSWORD") != "your-brevo-smtp-key"
        and os.getenv("SMTP_USE_TLS", "true").lower() == "true"
    )
    try:
        port = int(os.getenv("SMTP_PORT", "587"))
    except ValueError:
        return False
    return configured and 1 <= port <= 65535


def send_email(email, subject, body):
    if not smtp_configured():
        raise RuntimeError("Email delivery is not configured.")

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = os.environ["SMTP_FROM"]
    message["To"] = email
    message.set_content(body)

    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587")), timeout=15) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(os.environ["SMTP_USERNAME"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(message)
