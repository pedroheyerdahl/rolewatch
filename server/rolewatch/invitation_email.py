"""Send Rolewatch invitations, invite request notifications, first-match notices, and stop alerts through Resend."""
import base64
import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from html import escape
from http.client import HTTPException as HTTPResponseError
from pathlib import Path
from string import Template
from urllib.error import HTTPError
from urllib.parse import urlsplit

from .source_http import build_request, read_response
from .telemetry import event

SUBJECT = "Your Rolewatch invite is here"
HEADING = "Let’s find your next role"
PREHEADER = "Your beta access is ready. Set up your Rolewatch account."
BODY = (
    "Your beta access is ready. "
    "Rolewatch finds open jobs that match your experience and where you can work. "
    "Set up your profile and we’ll show you openings that fit what you’re looking for."
)
ACTION = "Accept invite"
INSTRUCTION = "Use the email address that received this invitation."
FOOTER = "If you weren’t expecting this invitation, you can ignore this email."


FIRST_MATCHES = {
    "en": {
        "subject": "Your first Rolewatch matches are ready",
        "heading": "Your first matches are ready",
        "preheader": "Your search finished. Open your inbox to review the openings.",
        "body": "Your search finished and found openings for you to review. "
                "See how each one fits your experience and where you can work, then decide which to apply to.",
        "action": "Review matches",
        "instruction": "Rolewatch keeps checking these openings and adds new ones as you search again.",
        "footer": "You’re receiving this because you ran a search on Rolewatch.",
    },
    "pt-BR": {
        "subject": "Suas primeiras vagas no Rolewatch estão prontas",
        "heading": "Suas primeiras vagas estão prontas",
        "preheader": "Sua busca terminou. Abra sua caixa de entrada para ver as vagas.",
        "body": "Sua busca terminou e encontrou vagas para você avaliar. "
                "Veja como cada uma combina com sua experiência e com onde você pode trabalhar, "
                "e decida para quais quer se candidatar.",
        "action": "Ver vagas",
        "instruction": "O Rolewatch continua verificando essas vagas e adiciona novas quando você busca de novo.",
        "footer": "Você está recebendo este e-mail porque fez uma busca no Rolewatch.",
    },
    "es": {
        "subject": "Tus primeras vacantes en Rolewatch están listas",
        "heading": "Tus primeras vacantes están listas",
        "preheader": "Tu búsqueda terminó. Abre tu bandeja de entrada para ver las vacantes.",
        "body": "Tu búsqueda terminó y encontró vacantes para que revises. "
                "Mira cómo encaja cada una con tu experiencia y con dónde puedes trabajar, y decide a cuáles postularte.",
        "action": "Ver vacantes",
        "instruction": "Rolewatch sigue revisando estas vacantes y agrega nuevas cuando vuelves a buscar.",
        "footer": "Recibes este correo porque hiciste una búsqueda en Rolewatch.",
    },
}


def invitation_message(email: str, sender: str, signup_url: str) -> dict:
    return _branded_message(email, sender, signup_url, "en", {
        "subject": SUBJECT, "heading": HEADING, "preheader": PREHEADER, "body": BODY,
        "action": ACTION, "instruction": INSTRUCTION, "footer": FOOTER,
    })


def first_matches_message(email: str, sender: str, inbox_url: str, locale: str | None) -> dict:
    locale = locale if locale in FIRST_MATCHES else "en"
    return _branded_message(email, sender, inbox_url, locale, FIRST_MATCHES[locale])


def _branded_message(email: str, sender: str, url: str, lang: str, copy: dict) -> dict:
    values = {name: value for name, value in copy.items() if name != "subject"} | {"signup_url": url, "lang": lang}
    template = Template(Path(__file__).with_suffix(".html").read_text(encoding="utf-8"))
    logo = Path(__file__).with_name("invitation_logo.png").read_bytes()
    return {
        "from": f"Rolewatch <{sender}>",
        "to": [email],
        "subject": copy["subject"],
        "html": template.substitute({name: escape(value) for name, value in values.items()}),
        "text": "\n\n".join((copy["heading"], copy["body"], f"{copy['action']}\n{url}", copy["instruction"],
                             copy["footer"])),
        "attachments": [{
            "filename": "rolewatch.png",
            "content_type": "image/png",
            "content_id": "rolewatch-logo",
            "content": base64.b64encode(logo).decode("ascii"),
        }],
    }


def send_invitation_email(email: str, *, delivery_version: datetime | None = None) -> bool:
    return _send_email(
        "invitation", email,
        lambda sender, origin: invitation_message(email, sender, f"{origin}/auth/start?mode=sign-up"),
        delivery_version=delivery_version,
    )


def send_first_matches_email(email: str, locale: str | None) -> bool:
    return _send_email(
        "first_matches", email,
        lambda sender, origin: first_matches_message(email, sender, f"{origin}/inbox", locale),
    )


def send_invite_request_email(admin_email: str, requested_email: str) -> bool:
    def message(sender: str, origin: str) -> dict:
        return {
            "from": f"Rolewatch <{sender}>",
            "to": [admin_email],
            "subject": "New Rolewatch invite request",
            "text": f"Someone requested a Rolewatch invite for {requested_email}.\n\nReview the request at {origin}/admin",
        }

    return _send_email("invite_request", requested_email, message)


def send_stop_alert_email(admin_email: str, identity: str, subject: str, text: str) -> bool:
    """Send the admin a stop alert. The identity names the stops it reports, so a retry is delivered once."""
    return _send_email("stop_alert", identity, lambda sender, origin: {
        "from": f"Rolewatch <{sender}>", "to": [admin_email], "subject": subject, "text": f"{text}\n\n{origin}/admin",
    })


def email_configured() -> bool:
    return _email_config() is not None


def _email_config():
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    sender = os.getenv("ROLEWATCH_INVITE_FROM_EMAIL", "").strip()
    callback = urlsplit(os.getenv("ROLEWATCH_AUTH_CALLBACK_URL", "").strip())
    if (not api_key or not sender or callback.scheme != "https" or not callback.hostname
            or callback.username is not None or callback.path != "/auth/callback"):
        return None
    return api_key, sender, callback


def _send_email(kind: str, identity: str, message: Callable[[str, str], dict], *,
                delivery_version: datetime | None = None) -> bool:
    failure_event = f"{kind}_email_failed"
    try:
        if (config := _email_config()) is None:
            event(failure_event, level="warn", reason="missing_or_invalid_configuration")
            return False
        api_key, sender, callback = config
        origin = f"{callback.scheme}://{callback.netloc}"
        request = build_request("https://api.resend.com/emails", "application/json", message(sender, origin),
                                crawler=False)
        request.add_header("Authorization", f"Bearer {api_key}")
        identity = f"{callback.netloc}\n{identity}"
        if delivery_version is not None:
            identity += f"\n{delivery_version.astimezone(UTC).isoformat()}"
        key = hashlib.sha256(identity.encode()).hexdigest()
        request.add_header("Idempotency-Key", f"rolewatch/{kind}/{key}")
        response = json.loads(read_response(request, timeout=5, max_bytes=64_000))
        if isinstance(response, dict) and response.get("id"):
            return True
        event(failure_event, level="warn", reason="invalid_response")
    except HTTPError as error:
        if error.code == 409:
            try:
                detail = error.read(64_000)
            except (OSError, HTTPResponseError):
                detail = b""
            # Resend already sent under this key, e.g. before a locale change. An in-flight conflict must retry.
            if b"invalid_idempotent_request" in detail:
                return True
        event(failure_event, level="warn", reason="http_error", status=error.code)
    except (OSError, ValueError):
        event(failure_event, level="warn", reason="unreadable_response")
    return False
