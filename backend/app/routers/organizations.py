from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import ActiveContext, current_context
from ..models import Organization, OrganizationMembership, User
from ..schemas import MemberCreate, MemberOut, OrganizationCreate, OrganizationOut
from ..security import hash_password
from ..services.audit import audit

router = APIRouter(prefix="/organizations", tags=["organizations"])


def _require_org_admin(
    organization_id: int,
    user_id: int,
    db: Session,
) -> Organization:
    """Authorize against the target organization, not the active organization."""
    organization = db.get(Organization, organization_id)

    if organization is None:
        raise HTTPException(404, "Organization not found")

    membership = db.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.user_id == user_id,
        )
    )

    if membership is None:
        raise HTTPException(403, "You are not a member of this organization")

    if membership.role != "admin":
        raise HTTPException(403, "Organization admin role required")

    return organization


@router.post("", response_model=OrganizationOut, status_code=201)
def create_organization(
    body: OrganizationCreate,
    ctx: ActiveContext = Depends(current_context),
    db: Session = Depends(get_db),
):
    name = body.name.strip()

    if db.scalar(select(Organization.id).where(Organization.name == name)):
        raise HTTPException(409, "Organization name already exists")

    org = Organization(name=name)
    db.add(org)
    db.flush()

    db.add(
        OrganizationMembership(
            organization_id=org.id,
            user_id=ctx.user.id,
            role="admin",
        )
    )

    audit(db, ctx.user, "organization.create", name, org.id)
    db.commit()
    db.refresh(org)

    return org


@router.get("", response_model=list[OrganizationOut])
def list_organizations(
    ctx: ActiveContext = Depends(current_context),
    db: Session = Depends(get_db),
):
    return db.scalars(
        select(Organization)
        .join(OrganizationMembership)
        .where(OrganizationMembership.user_id == ctx.user.id)
        .order_by(Organization.id)
    ).all()


@router.post(
    "/{organization_id}/members",
    response_model=MemberOut,
    status_code=201,
)
def add_member(
    organization_id: int,
    body: MemberCreate,
    ctx: ActiveContext = Depends(current_context),
    db: Session = Depends(get_db),
):
    # Authorization is checked against the target organization.
    _require_org_admin(organization_id, ctx.user.id, db)

    email = body.email.lower()

    user = db.scalar(select(User).where(User.email == email))

    if user is None:
        if not body.password:
            raise HTTPException(
                422,
                "Password is required when creating a new user",
            )

        user = User(
            email=email,
            password_hash=hash_password(body.password),
            role=body.role,
        )
        db.add(user)
        db.flush()

    elif body.password is not None:
        raise HTTPException(
            409,
            "User already exists; do not provide a password",
        )

    existing = db.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.user_id == user.id,
        )
    )

    if existing:
        raise HTTPException(
            409,
            "User is already a member of this organization",
        )

    membership = OrganizationMembership(
        organization_id=organization_id,
        user_id=user.id,
        role=body.role,
    )

    db.add(membership)

    audit(
        db,
        ctx.user,
        "organization.member.add",
        f"{email} ({body.role})",
        organization_id,
    )

    db.commit()

    return MemberOut(
        user_id=user.id,
        email=user.email,
        role=body.role,
    )


@router.get(
    "/{organization_id}/members",
    response_model=list[MemberOut],
)
def list_members(
    organization_id: int,
    ctx: ActiveContext = Depends(current_context),
    db: Session = Depends(get_db),
):
    _require_org_admin(organization_id, ctx.user.id, db)

    rows = db.execute(
        select(User, OrganizationMembership.role)
        .join(
            OrganizationMembership,
            OrganizationMembership.user_id == User.id,
        )
        .where(
            OrganizationMembership.organization_id == organization_id
        )
        .order_by(User.id)
    ).all()

    return [
        MemberOut(
            user_id=user.id,
            email=user.email,
            role=role,
        )
        for user, role in rows
    ]
