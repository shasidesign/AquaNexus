"""Independent bearer authentication for registered physical devices."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Depends, Header, HTTPException
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from .db import get_db
from .device_security import parse_credential, verify_secret
from .models import Device, DeviceCredential, Farm, Pond


@dataclass(frozen=True)
class DevicePrincipal:
    device: Device
    credential: DeviceCredential


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Invalid device credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def current_device(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
) -> DevicePrincipal:
    if not authorization or not authorization.startswith("Bearer "):
        raise _unauthorized()
    parsed = parse_credential(authorization[7:])
    if parsed is None:
        raise _unauthorized()
    credential_id, secret = parsed
    credential = db.get(DeviceCredential, credential_id)
    if credential is None or not verify_secret(credential_id, secret, credential.secret_digest):
        raise _unauthorized()

    now = datetime.now(timezone.utc)
    if credential.status != "active" or credential.revoked_at is not None:
        raise _unauthorized()
    if credential.expires_at is not None and credential.expires_at <= now:
        raise _unauthorized()

    device = db.scalar(
        select(Device)
        .join(Pond, Device.pond_id == Pond.id)
        .join(Farm, Pond.farm_id == Farm.id)
        .where(
            Device.id == credential.device_id,
            Device.status == "active",
            Farm.organization_id == Device.organization_id,
        )
    )
    if device is None:
        raise _unauthorized()

    # Record use at most once per five minutes rather than writing on every request.
    if credential.last_used_at is None or credential.last_used_at <= now - timedelta(minutes=5):
        result = db.execute(
            update(DeviceCredential)
            .where(
                DeviceCredential.id == credential.id,
                DeviceCredential.status == "active",
                DeviceCredential.revoked_at.is_(None),
                or_(DeviceCredential.expires_at.is_(None), DeviceCredential.expires_at > now),
            )
            .values(last_used_at=now)
        )
        if result.rowcount != 1:
            raise _unauthorized()
        credential.last_used_at = now

    return DevicePrincipal(device=device, credential=credential)
