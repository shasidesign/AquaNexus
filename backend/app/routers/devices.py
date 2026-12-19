from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import ActiveContext, active_organization_id, current_context, current_user, require_admin
from ..device_auth import DevicePrincipal, current_device
from ..device_security import issue_credential
from ..models import Device, DeviceCredential, Farm, Pond, User
from ..schemas import (
    CredentialIssued,
    CredentialRotateRequest,
    DeviceCredentialOut,
    DeviceCreate,
    DeviceDetailOut,
    DeviceHeartbeat,
    DeviceOut,
    DevicePage,
    DeviceProvisioned,
    DeviceReadingsIn,
    DeviceUpdate,
    IngestResult,
    ReadingsIn,
)
from ..services.audit import audit
from ..services.ingest import ingest
from ..services.mqtt_management import disconnect_device_client

log = logging.getLogger(__name__)

router = APIRouter(prefix="/devices", tags=["devices"])


def _device(db: Session, device_id: UUID, organization_id: int) -> Device:
    device = db.scalar(select(Device).where(
        Device.id == device_id, Device.organization_id == organization_id))
    if device is None:
        raise HTTPException(404, "Device not found")
    return device


def _pond(db: Session, pond_id: int, organization_id: int) -> Pond:
    pond = db.scalar(select(Pond).join(Farm, Pond.farm_id == Farm.id).where(
        Pond.id == pond_id, Farm.organization_id == organization_id))
    if pond is None:
        raise HTTPException(404, "Pond not found")
    return pond


def _lock_device(db: Session, device_id: UUID) -> None:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        db.execute(select(Device.id).where(Device.id == device_id).with_for_update()).scalar_one()
    elif dialect == "sqlite":
        db.execute(update(Device).where(Device.id == device_id).values(id=Device.id))
    else:
        raise RuntimeError(f"Device locking is unsupported for {dialect}")


def _active_gateway_exists(db: Session, pond_id: int, exclude_device: UUID | None = None) -> bool:
    q = select(Device.id).where(Device.pond_id == pond_id, Device.status == "active")
    if exclude_device is not None:
        q = q.where(Device.id != exclude_device)
    return db.scalar(q.limit(1)) is not None


def _credential_status(credential: DeviceCredential, now: datetime) -> str:
    if credential.status == "revoked" or credential.revoked_at is not None:
        return "revoked"
    if credential.expires_at is not None and credential.expires_at <= now:
        return "expired"
    return "active"


def _detail(db: Session, device: Device) -> DeviceDetailOut:
    now = datetime.now(timezone.utc)
    credentials = db.scalars(select(DeviceCredential).where(
        DeviceCredential.device_id == device.id).order_by(DeviceCredential.created_at.desc())).all()
    return DeviceDetailOut(
        **DeviceOut.model_validate(device).model_dump(),
        credentials=[
            {
                "id": credential.id,
                "status": _credential_status(credential, now),
                "created_at": credential.created_at,
                "expires_at": credential.expires_at,
                "revoked_at": credential.revoked_at,
                "last_used_at": credential.last_used_at,
            }
            for credential in credentials
        ],
    )


def _conflict(db: Session, detail: str = "Device conflicts with an existing registration or gateway assignment"):
    db.rollback()
    raise HTTPException(409, detail)


@router.post("", response_model=DeviceProvisioned, status_code=201)
def register_device(
    body: DeviceCreate,
    ctx: ActiveContext = Depends(current_context),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
    organization_id: int = Depends(active_organization_id),
):
    _pond(db, body.pond_id, organization_id)
    if _active_gateway_exists(db, body.pond_id):
        raise HTTPException(409, "Pond already has an active ingestion gateway")

    device = Device(
        id=uuid4(), organization_id=organization_id, pond_id=body.pond_id,
        name=body.name, serial_number=body.serial_number,
        manufacturer=body.manufacturer, hardware_model=body.hardware_model,
        firmware_version=body.firmware_version, status="active", created_by_user_id=admin.id,
    )
    try:
        db.add(device)
        credential, plaintext = issue_credential(device.id)
        db.add(credential)
        audit(db, ctx.user, "device.register", f"{device.id}:{device.serial_number}", organization_id)
        db.commit()
        db.refresh(device)
    except IntegrityError:
        _conflict(db)
    return DeviceProvisioned(device=DeviceOut.model_validate(device), credential=plaintext)


@router.get("", response_model=DevicePage)
def list_devices(
    pond_id: int | None = None,
    status: str | None = Query(default=None, pattern="^(active|suspended|revoked)$"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100000),
    db: Session = Depends(get_db),
    _: User = Depends(current_user),
    organization_id: int = Depends(active_organization_id),
):
    q = select(Device).where(Device.organization_id == organization_id)
    if pond_id is not None:
        q = q.where(Device.pond_id == pond_id)
    if status is not None:
        q = q.where(Device.status == status)
    items = db.scalars(q.order_by(Device.created_at.desc(), Device.id).limit(limit).offset(offset)).all()
    return DevicePage(items=[DeviceOut.model_validate(item) for item in items], limit=limit, offset=offset)


@router.get("/{device_id}", response_model=DeviceDetailOut)
def get_device(
    device_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(current_user),
    organization_id: int = Depends(active_organization_id),
):
    return _detail(db, _device(db, device_id, organization_id))


@router.patch("/{device_id}", response_model=DeviceOut)
def update_device(
    device_id: UUID,
    body: DeviceUpdate,
    ctx: ActiveContext = Depends(current_context),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
    organization_id: int = Depends(active_organization_id),
):
    _device(db, device_id, organization_id)
    _lock_device(db, device_id)
    device = _device(db, device_id, organization_id)
    changes = body.model_dump(exclude_unset=True)
    if "pond_id" in changes and changes["pond_id"] is not None:
        _pond(db, changes["pond_id"], organization_id)
    new_pond_id = changes.get("pond_id", device.pond_id)
    new_status = changes.get("status", device.status)
    if new_status == "active" and _active_gateway_exists(db, new_pond_id, exclude_device=device.id):
        raise HTTPException(409, "Pond already has an active ingestion gateway")

    previous_pond_id, previous_status = device.pond_id, device.status
    for field, value in changes.items():
        if field in {"pond_id", "name", "manufacturer", "hardware_model", "firmware_version", "status"}:
            setattr(device, field, value)
    if previous_pond_id != device.pond_id:
        audit(db, ctx.user, "device.pond.reassign", f"{device.id}:{previous_pond_id}->{device.pond_id}", organization_id)
    if previous_status != device.status:
        audit(db, ctx.user, f"device.{device.status}", str(device.id), organization_id)
    if not any(key in changes for key in ("pond_id", "status")):
        audit(db, ctx.user, "device.update", str(device.id), organization_id)
    try:
        db.commit()
        db.refresh(device)
    except IntegrityError:
        _conflict(db)
    return device


@router.post("/{device_id}/credentials/rotate", response_model=CredentialIssued)
def rotate_credential(
    device_id: UUID,
    body: CredentialRotateRequest,
    ctx: ActiveContext = Depends(current_context),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
    organization_id: int = Depends(active_organization_id),
):
    _device(db, device_id, organization_id)
    _lock_device(db, device_id)
    device = _device(db, device_id, organization_id)
    if device.status == "revoked":
        raise HTTPException(409, "Revoked devices cannot receive new credentials")

    now = datetime.now(timezone.utc)
    old_expiry = now + timedelta(minutes=body.grace_minutes)
    old_credentials = db.scalars(select(DeviceCredential).where(
        DeviceCredential.device_id == device.id,
        DeviceCredential.status == "active",
        DeviceCredential.revoked_at.is_(None),
        or_(DeviceCredential.expires_at.is_(None), DeviceCredential.expires_at > now),
    )).all()
    for credential in old_credentials:
        credential.expires_at = old_expiry if credential.expires_at is None else min(credential.expires_at, old_expiry)

    new_credential, plaintext = issue_credential(device.id)
    db.add(new_credential)
    audit(db, ctx.user, "device.credential.rotate", f"{device.id}:{new_credential.id}", organization_id)
    db.commit()
    return CredentialIssued(credential_id=new_credential.id, credential=plaintext, expires_at=new_credential.expires_at)


@router.post("/{device_id}/credentials/{credential_id}/revoke", response_model=DeviceCredentialOut)
def revoke_credential(
    device_id: UUID,
    credential_id: UUID,
    ctx: ActiveContext = Depends(current_context),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
    organization_id: int = Depends(active_organization_id),
):
    _device(db, device_id, organization_id)
    _lock_device(db, device_id)
    credential = db.scalar(select(DeviceCredential).where(
        DeviceCredential.id == credential_id, DeviceCredential.device_id == device_id))
    if credential is None:
        raise HTTPException(404, "Device credential not found")
    if credential.status != "revoked":
        credential.status = "revoked"
        credential.revoked_at = datetime.now(timezone.utc)
        audit(db, ctx.user, "device.credential.revoke", f"{device_id}:{credential_id}", organization_id)
    db.commit()
    if disconnect_device_client(device_id) is False:
        log.warning("MQTT session disconnect did not complete for device %s; live authorization remains enforced", device_id)
    return DeviceCredentialOut(
        id=credential.id, status="revoked", created_at=credential.created_at,
        expires_at=credential.expires_at, revoked_at=credential.revoked_at, last_used_at=credential.last_used_at,
    )


@router.post("/{device_id}/revoke", response_model=DeviceOut)
def revoke_device(
    device_id: UUID,
    ctx: ActiveContext = Depends(current_context),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
    organization_id: int = Depends(active_organization_id),
):
    _device(db, device_id, organization_id)
    _lock_device(db, device_id)
    device = _device(db, device_id, organization_id)
    now = datetime.now(timezone.utc)
    was_revoked = device.status == "revoked"
    if not was_revoked:
        device.status = "revoked"
        device.revoked_at = now
        audit(db, ctx.user, "device.revoke", str(device.id), organization_id)
    credentials = db.scalars(select(DeviceCredential).where(
        DeviceCredential.device_id == device.id,
        DeviceCredential.status == "active",
    )).all()
    for credential in credentials:
        credential.status = "revoked"
        credential.revoked_at = credential.revoked_at or now
    db.commit()
    db.refresh(device)
    if disconnect_device_client(device_id) is False:
        log.warning("MQTT session disconnect did not complete for device %s; live authorization remains enforced", device_id)
    return device


@router.post("/me/heartbeat", response_model=DeviceHeartbeat)
def heartbeat(principal: DevicePrincipal = Depends(current_device), db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    principal.device.last_seen_at = now
    db.commit()
    return DeviceHeartbeat(device_id=principal.device.id, status="active", server_time=now)


@router.post("/me/readings", response_model=IngestResult)
def device_readings(
    body: DeviceReadingsIn,
    principal: DevicePrincipal = Depends(current_device),
    db: Session = Depends(get_db),
):
    pond = db.get(Pond, principal.device.pond_id)
    if pond is None:
        raise HTTPException(401, "Invalid device credentials", headers={"WWW-Authenticate": "Bearer"})
    now = datetime.now(timezone.utc)
    principal.device.last_seen_at = now
    result = ingest(db, pond, ReadingsIn(readings=body.readings, is_simulated=False),
                    source_device_id=principal.device.id)
    principal.device.last_successful_ingestion_at = datetime.now(timezone.utc)
    db.commit()
    return result
