"""Private EMQX callbacks. Request bodies may contain credentials; never log them."""
from __future__ import annotations

import hmac
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..device_security import verify_secret
from ..models import Device, DeviceCredential, Farm, Pond
from ..schemas import (
    MqttBrokerAuthIn,
    MqttBrokerAuthOut,
    MqttBrokerAuthorizeIn,
    MqttBrokerAuthorizeOut,
)

router = APIRouter(prefix="/internal/mqtt", tags=["internal-mqtt"])
_UNKNOWN_DEVICE = UUID(int=0)


def _trusted_broker(authorization: str | None) -> None:
    secret = get_settings().mqtt_callback_secret
    if not secret or authorization is None or not authorization.startswith("Bearer "):
        raise HTTPException(403, "Forbidden")
    if not hmac.compare_digest(authorization[7:], secret):
        raise HTTPException(403, "Forbidden")


def _credential_id(username: str) -> UUID | None:
    if not username.startswith("aqd_"):
        return None
    try:
        value = UUID(username[4:])
        return value if str(value) == username[4:].lower() else None
    except ValueError:
        return None


def _active_credential_device(db: Session, username: str, clientid: str):
    credential_id = _credential_id(username)
    if credential_id is None:
        return None
    now = datetime.now(timezone.utc)
    credential = db.get(DeviceCredential, credential_id)
    if (
        credential is None
        or credential.status != "active"
        or credential.revoked_at is not None
        or (credential.expires_at is not None and credential.expires_at <= now)
    ):
        return None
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
    if device is None or clientid != f"aquanexus-device-{device.id}":
        return None
    return credential, device


@router.post("/authenticate", response_model=MqttBrokerAuthOut)
def authenticate_device(
    body: MqttBrokerAuthIn,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    _trusted_broker(authorization)
    settings = get_settings()
    if body.username == settings.mqtt_worker_username:
        allowed = bool(settings.mqtt_worker_password) and hmac.compare_digest(
            body.password, settings.mqtt_worker_password
        ) and body.clientid == settings.mqtt_worker_client_id
        return MqttBrokerAuthOut(result="allow" if allowed else "deny")

    found = _active_credential_device(db, body.username, body.clientid)
    if found is None:
        return MqttBrokerAuthOut(result="deny")
    credential, _device = found
    if not verify_secret(credential.id, body.password, credential.secret_digest):
        return MqttBrokerAuthOut(result="deny")

    now = datetime.now(timezone.utc)
    if credential.last_used_at is None or credential.last_used_at <= now - timedelta(minutes=5):
        db.execute(
            update(DeviceCredential)
            .where(
                DeviceCredential.id == credential.id,
                DeviceCredential.status == "active",
                DeviceCredential.revoked_at.is_(None),
                or_(DeviceCredential.expires_at.is_(None), DeviceCredential.expires_at > now),
            )
            .values(last_used_at=now)
        )
        db.commit()
    return MqttBrokerAuthOut(result="allow")


@router.post("/authorize", response_model=MqttBrokerAuthorizeOut)
def authorize_mqtt_operation(
    body: MqttBrokerAuthorizeIn,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    _trusted_broker(authorization)
    settings = get_settings()

    if body.username == settings.mqtt_worker_username:
        allowed = (
            body.clientid == settings.mqtt_worker_client_id
            and body.action == "subscribe"
            and body.topic == "aquanexus/v1/devices/+/telemetry"
            and body.qos == 1
            and not body.retain
        )
        return MqttBrokerAuthorizeOut(result="allow" if allowed else "deny")

    found = _active_credential_device(db, body.username, body.clientid)
    if found is None:
        return MqttBrokerAuthorizeOut(result="deny")
    _credential, device = found
    expected_topic = f"aquanexus/v1/devices/{device.id}/telemetry"
    allowed = (
        body.action == "publish"
        and body.topic == expected_topic
        and body.qos == 1
        and not body.retain
    )
    return MqttBrokerAuthorizeOut(result="allow" if allowed else "deny")


__all__ = ["router", "_UNKNOWN_DEVICE"]
