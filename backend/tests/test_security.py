from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.config import get_settings


@pytest.mark.parametrize(
    ("sub", "org"),
    [
        (123, "1"),
        ("1", []),
        ("0", "1"),
        ("1", "0"),
        ("invalid", "1"),
        ("1", "invalid"),
    ],
)
def test_rejects_malformed_jwt_claims(client, sub, org):
    settings = get_settings()

    token = jwt.encode(
        {
            "sub": sub,
            "org": org,
            "exp": datetime.now(timezone.utc) + timedelta(minutes=10),
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )

    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401
