from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user, require_admin
from ..models import Farm, User
from ..schemas import FarmCreate, FarmOut
from ..services.audit import audit

router = APIRouter(prefix="/farms", tags=["farms"])


@router.post("", response_model=FarmOut, status_code=201)
def create_farm(body: FarmCreate, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    farm = Farm(name=body.name)
    db.add(farm)
    db.commit()
    audit(db, admin, "farm.create", body.name)
    return farm


@router.get("", response_model=list[FarmOut])
def list_farms(db: Session = Depends(get_db), _: User = Depends(current_user)):
    return db.scalars(select(Farm).order_by(Farm.id)).all()
