from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..db import get_db
from ..deps import active_organization_id, current_user, require_admin
from ..models import Farm, User
from ..schemas import FarmCreate, FarmOut
from ..services.audit import audit

router = APIRouter(prefix="/farms", tags=["farms"])

@router.post("", response_model=FarmOut, status_code=201)
def create_farm(body: FarmCreate, db: Session = Depends(get_db), admin: User = Depends(require_admin), org_id: int = Depends(active_organization_id)):
    farm = Farm(organization_id=org_id, name=body.name)
    db.add(farm); db.flush()
    audit(db, admin, "farm.create", body.name, org_id)
    db.commit()
    return farm

@router.get("", response_model=list[FarmOut])
def list_farms(db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    return db.scalars(select(Farm).where(Farm.organization_id == org_id).order_by(Farm.id)).all()

@router.get("/{farm_id}", response_model=FarmOut)
def get_farm(farm_id: int, db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    farm = db.scalar(select(Farm).where(Farm.id == farm_id, Farm.organization_id == org_id))
    if farm is None:
        raise HTTPException(404, "Farm not found")
    return farm
