from dataclasses import dataclass
from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.orm import Session
from .db import get_db
from .models import Organization, OrganizationMembership, User
from .security import decode_token

oauth2 = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)


@dataclass(frozen=True)
class ActiveContext:
    user: User
    organization: Organization
    membership: OrganizationMembership


def current_context_optional(token: str | None = Depends(oauth2), db: Session = Depends(get_db)) -> ActiveContext | None:
    if not token:
        return None
    payload = decode_token(token)
    if not payload:
        raise HTTPException(401, "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    user = db.get(User, int(payload["sub"]))
    org = db.get(Organization, int(payload["org"]))
    membership = db.scalar(select(OrganizationMembership).where(
        OrganizationMembership.user_id == int(payload["sub"]),
        OrganizationMembership.organization_id == int(payload["org"])))
    if user is None or org is None or membership is None:
        raise HTTPException(401, "Session is no longer valid", headers={"WWW-Authenticate": "Bearer"})
    return ActiveContext(user, org, membership)


def current_context(ctx: ActiveContext | None = Depends(current_context_optional)) -> ActiveContext:
    if ctx is None:
        raise HTTPException(401, "Not authenticated", headers={"WWW-Authenticate": "Bearer"})
    return ctx


def current_user(ctx: ActiveContext = Depends(current_context)) -> User:
    return ctx.user


def active_organization_id(ctx: ActiveContext = Depends(current_context)) -> int:
    return ctx.organization.id


def active_role(ctx: ActiveContext = Depends(current_context)) -> str:
    return ctx.membership.role


def require_admin(ctx: ActiveContext = Depends(current_context)) -> User:
    if ctx.membership.role != "admin":
        raise HTTPException(403, "Organization admin role required")
    return ctx.user
