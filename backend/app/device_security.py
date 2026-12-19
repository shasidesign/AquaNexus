"""Credential helpers for physical devices, separate from user JWT auth."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from uuid import UUID, uuid4

from .config import get_settings
from .models import DeviceCredential

_TOKEN_RE = re.compile(
    r"\Aaqd_([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12})\.([A-Za-z0-9_-]{43})\Z"
)


def credential_digest(credential_id: UUID, secret: str) -> str:
    pepper = get_settings().device_token_pepper
    if not pepper:
        raise RuntimeError("DEVICE_TOKEN_PEPPER is not configured")
    message = f"{credential_id}.{secret}".encode("utf-8")
    return hmac.new(pepper.encode("utf-8"), message, hashlib.sha256).hexdigest()


def issue_credential(device_id: UUID) -> tuple[DeviceCredential, str]:
    credential_id = uuid4()
    secret = secrets.token_urlsafe(32)
    plaintext = f"aqd_{credential_id}.{secret}"
    credential = DeviceCredential(
        id=credential_id,
        device_id=device_id,
        secret_digest=credential_digest(credential_id, secret),
        status="active",
    )
    return credential, plaintext


def parse_credential(token: str) -> tuple[UUID, str] | None:
    match = _TOKEN_RE.fullmatch(token)
    if match is None:
        return None
    try:
        return UUID(match.group(1)), match.group(2)
    except ValueError:
        return None


def verify_secret(credential_id: UUID, secret: str, expected_digest: str) -> bool:
    candidate = credential_digest(credential_id, secret)
    return hmac.compare_digest(candidate, expected_digest)
