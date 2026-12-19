from datetime import datetime, timedelta, timezone
from uuid import uuid4
import bcrypt
import jwt
from .config import get_settings

JWT_ISSUER = "aquanexus"
JWT_AUDIENCE = "aquanexus-api"
_COMMON_WEAK_PASSWORDS = {
    "password", "password1", "password123", "12345678", "123456789",
    "1234567890", "qwerty123", "admin123", "changeme", "letmein123",
    "aquasentinel", "aquanexus",
}


def validate_password_strength(password: str, email: str | None = None) -> str:
    encoded = password.encode("utf-8")
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters")
    if len(encoded) > 72:
        raise ValueError("Password cannot exceed 72 UTF-8 bytes")
    if not password.strip():
        raise ValueError("Password cannot be whitespace only")
    lowered = password.strip().lower()
    if lowered in _COMMON_WEAK_PASSWORDS:
        raise ValueError("Password is too common; choose a stronger password")
    if email:
        email_lower = email.strip().lower()
        local_part = email_lower.split("@", 1)[0]
        if lowered == email_lower or (len(local_part) >= 4 and local_part in lowered and len(lowered) < 16):
            raise ValueError("Password must not contain your email address")
    classes = sum((
        any(c.islower() for c in password),
        any(c.isupper() for c in password),
        any(c.isdigit() for c in password),
        any(not c.isalnum() and not c.isspace() for c in password),
    ))
    if len(password) < 12 and classes < 2:
        raise ValueError("Password under 12 characters must include at least two character types")
    return password


def hash_password(password: str) -> str:
    encoded = password.encode("utf-8")
    if len(encoded) > 72:
        raise ValueError("Password must not exceed 72 UTF-8 bytes")
    return bcrypt.hashpw(encoded, bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        encoded = password.encode("utf-8")
        return len(encoded) <= 72 and bcrypt.checkpw(encoded, hashed.encode())
    except (ValueError, TypeError):
        return False


def create_token(user_id: int, organization_id: int) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expiration = now + timedelta(minutes=settings.jwt_expire_minutes)
    return jwt.encode(
        {
            "sub": str(user_id),
            "org": str(organization_id),
            "jti": uuid4().hex,
            "iat": now,
            "exp": expiration,
            "iss": JWT_ISSUER,
            "aud": JWT_AUDIENCE,
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )


def _is_positive_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and value.isascii()
        and value.isdecimal()
        and value.strip("0") != ""
    )


def decode_token(token: str) -> dict | None:
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            issuer=JWT_ISSUER,
            audience=JWT_AUDIENCE,
            options={"require": ["sub", "org", "exp", "jti", "iat"]},
        )

        if not isinstance(payload, dict):
            return None

        if not _is_positive_id(payload.get("sub")):
            return None

        if not _is_positive_id(payload.get("org")):
            return None

        jti = payload.get("jti")
        if not isinstance(jti, str) or not jti.strip() or len(jti) > 64:
            return None

        return payload

    except (jwt.PyJWTError, ValueError, TypeError, KeyError):
        return None
