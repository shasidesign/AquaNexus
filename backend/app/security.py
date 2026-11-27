from datetime import datetime, timedelta, timezone
import bcrypt
import jwt
from .config import get_settings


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
    expiration = datetime.now(timezone.utc) + timedelta(minutes=settings.jwt_expire_minutes)
    return jwt.encode(
        {"sub": str(user_id), "org": str(organization_id), "exp": expiration},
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
            options={"require": ["sub", "org", "exp"]},
        )

        if not isinstance(payload, dict):
            return None

        if not _is_positive_id(payload.get("sub")):
            return None

        if not _is_positive_id(payload.get("org")):
            return None

        return payload

    except (jwt.PyJWTError, ValueError, TypeError, KeyError):
        return None
