from datetime import datetime, timezone
import logging
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from ..config import get_settings
from ..db import get_db
from ..deps import ActiveContext, current_context, current_context_optional
from ..models import Organization, OrganizationMembership, RevokedToken, User
from ..schemas import OrganizationSummary, Token, UserCreate, UserOut
from ..security import create_token, hash_password, verify_password
from ..services.audit import audit

log = logging.getLogger("aquasentinel.auth")
router = APIRouter(prefix="/auth", tags=["auth"])


def _org_summaries(db: Session, user_id: int):
    rows = db.execute(select(Organization, OrganizationMembership.role)
        .join(OrganizationMembership, OrganizationMembership.organization_id == Organization.id)
        .where(OrganizationMembership.user_id == user_id).order_by(Organization.id)).all()
    return [OrganizationSummary(id=o.id, name=o.name, role=role) for o, role in rows]


def _token(db: Session, user: User, org_id: int) -> Token:
    orgs = _org_summaries(db, user.id)
    active = next((o for o in orgs if o.id == org_id), None)
    if active is None:
        raise HTTPException(403, "User is not a member of this organization")
    return Token(access_token=create_token(user.id, org_id), active_organization=active, organizations=orgs)


@router.post("/register", response_model=UserOut, status_code=201)
def register(body: UserCreate, db: Session = Depends(get_db), ctx: ActiveContext | None = Depends(current_context_optional)):
    email = body.email.lower()
    if db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(409, "Email already registered")
    n_users = db.query(User).count()
    if n_users == 0:
        if not get_settings().allow_bootstrap_admin:
            raise HTTPException(403, "Bootstrap registration disabled")
        org = Organization(name="Default Organization")
        user = User(email=email, password_hash=hash_password(body.password), role="admin")
        db.add_all([org, user]); db.flush()
        db.add(OrganizationMembership(organization_id=org.id, user_id=user.id, role="admin"))
        audit(db, user, "organization.bootstrap", org.name, org.id)
        db.commit()
        return UserOut(id=user.id, email=user.email, role="admin")
    if ctx is None or ctx.membership.role != "admin":
        raise HTTPException(403, "Only an organization admin can create accounts")
    user = User(email=email, password_hash=hash_password(body.password), role=body.role)
    db.add(user); db.flush()
    db.add(OrganizationMembership(organization_id=ctx.organization.id, user_id=user.id, role=body.role))
    audit(db, ctx.user, "user.create", f"{email} ({body.role})", ctx.organization.id)
    db.commit()
    return UserOut(id=user.id, email=user.email, role=body.role)


@router.post("/login", response_model=Token)
def login(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    email = form.username.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if not user or not user.is_active or not verify_password(form.password, user.password_hash):
        if user is not None:
            orgs_for_audit = _org_summaries(db, user.id)
            if orgs_for_audit:
                audit(db, user, "auth.login_failed", organization_id=orgs_for_audit[0].id)
                db.commit()
        log.warning("Authentication failed for user_id=%s", user.id if user else "unknown")
        raise HTTPException(401, "Incorrect email or password")
    orgs = _org_summaries(db, user.id)
    if not orgs:
        raise HTTPException(403, "User has no organization membership")
    audit(db, user, "auth.login", organization_id=orgs[0].id)
    db.commit()
    return _token(db, user, orgs[0].id)


@router.get("/organizations", response_model=list[OrganizationSummary])
def my_organizations(ctx: ActiveContext = Depends(current_context), db: Session = Depends(get_db)):
    return _org_summaries(db, ctx.user.id)


@router.post("/select-organization/{organization_id}", response_model=Token)
def select_organization(organization_id: int, ctx: ActiveContext = Depends(current_context), db: Session = Depends(get_db)):
    membership = db.scalar(select(OrganizationMembership).where(
        OrganizationMembership.user_id == ctx.user.id,
        OrganizationMembership.organization_id == organization_id))
    if membership is None:
        raise HTTPException(404, "Organization not found")
    audit(db, ctx.user, "auth.select_organization", str(organization_id), organization_id)
    db.commit()
    return _token(db, ctx.user, organization_id)


@router.post("/logout")
def logout(ctx: ActiveContext = Depends(current_context), db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    if ctx.token_jti:
        expires_at = datetime.fromtimestamp(ctx.token_exp, tz=timezone.utc) if ctx.token_exp else now
        if db.get(RevokedToken, ctx.token_jti) is None:
            db.add(RevokedToken(jti=ctx.token_jti, user_id=ctx.user.id, expires_at=expires_at, revoked_at=now))
    db.execute(delete(RevokedToken).where(RevokedToken.expires_at < now))
    audit(db, ctx.user, "auth.logout", organization_id=ctx.organization.id)
    db.commit()
    return {"status": "logged_out"}


@router.get("/me", response_model=UserOut)
def me(ctx: ActiveContext = Depends(current_context)):
    return UserOut(id=ctx.user.id, email=ctx.user.email, role=ctx.membership.role)
