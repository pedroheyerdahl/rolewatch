"""Render and send Rolewatch's beta invitation."""
import base64
import hashlib
import json
import os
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
PREHEADER = "Your beta access is ready. Set up your account with Google."
BODY = (
    "Your beta access is ready. "
    "Rolewatch finds open jobs that match your experience and where you can work. "
    "Set up your profile and we’ll show you openings that fit what you’re looking for."
)
ACTION = "Accept invite"
INSTRUCTION = "Use the Google account that received this invitation to get started."
FOOTER = "If you weren’t expecting this invitation, you can ignore this email."


def invitation_message(email: str, sender: str, signup_url: str) -> dict:
    values = {
        "heading": HEADING, "preheader": PREHEADER, "body": BODY,
        "action": ACTION, "signup_url": signup_url, "instruction": INSTRUCTION, "footer": FOOTER,
    }
    template = Template(Path(__file__).with_suffix(".html").read_text(encoding="utf-8"))
    logo = Path(__file__).with_name("invitation_logo.png").read_bytes()
    return {
        "from": f"Rolewatch <{sender}>",
        "to": [email],
        "subject": SUBJECT,
        "html": template.substitute({name: escape(value) for name, value in values.items()}),
        "text": "\n\n".join((HEADING, BODY, f"{ACTION}\n{signup_url}", INSTRUCTION, FOOTER)),
        "attachments": [{
            "filename": "rolewatch.png",
            "content_type": "image/png",
            "content_id": "rolewatch-logo",
            "content": base64.b64encode(logo).decode("ascii"),
        }],
    }


def send_invitation_email(email: str, *, delivery_version: datetime | None = None) -> bool:
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    sender = os.getenv("ROLEWATCH_INVITE_FROM_EMAIL", "").strip()
    try:
        callback = urlsplit(os.getenv("ROLEWATCH_AUTH_CALLBACK_URL", "").strip())
        if (not api_key or not sender or callback.scheme != "https" or not callback.hostname
                or callback.username is not None or callback.path != "/auth/callback"):
            event("invitation_email_failed", level="warn", reason="missing_or_invalid_configuration")
            return False
        signup_url = f"{callback.scheme}://{callback.netloc}/auth/start?mode=sign-up"
        request = build_request("https://api.resend.com/emails", "application/json",
                                invitation_message(email, sender, signup_url))
        request.add_header("Authorization", f"Bearer {api_key}")
        identity = f"{callback.netloc}\n{email}"
        if delivery_version is not None:
            identity += f"\n{delivery_version.astimezone(UTC).isoformat()}"
        invite_key = hashlib.sha256(identity.encode()).hexdigest()
        request.add_header("Idempotency-Key", f"rolewatch/invitation/{invite_key}")
        response = json.loads(read_response(request, timeout=5, max_bytes=64_000))
        if isinstance(response, dict) and response.get("id"):
            return True
        event("invitation_email_failed", level="warn", reason="invalid_response")
    except HTTPError as error:
        event("invitation_email_failed", level="warn", reason="http_error", status=error.code)
    except (OSError, HTTPResponseError, ValueError):
        event("invitation_email_failed", level="warn", reason="unreadable_response")
    return False
