from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import current_user, current_user_optional
from ..models import User
from ..schemas import Token, UserCreate, UserOut
from ..security import create_token, hash_password, verify_password
from ..services.audit import audit

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=UserOut, status_code=201)
def register(body: UserCreate, db: Session = Depends(get_db), actor: User | None = Depends(current_user_optional)):
    n_users = db.scalar(select(func.count()).select_from(User))
    if n_users == 0:  # bootstrap: the very first account becomes admin
        if not get_settings().allow_bootstrap_admin:
            raise HTTPException(403, "Bootstrap registration disabled")
        role = "admin"
    else:
        if actor is None or actor.role != "admin":
            raise HTTPException(403, "Only an admin can create accounts")
        role = body.role
    email = body.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "Email already registered")
    user = User(email=email, password_hash=hash_password(body.password), role=role)
    db.add(user)
    db.commit()
    audit(db, actor or user, "user.create", f"{email} ({role})")
    return user


@router.post("/login", response_model=Token)
def login(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == form.username.lower()))
    if not user or not verify_password(form.password, user.password_hash):
        raise HTTPException(401, "Incorrect email or password")
    audit(db, user, "auth.login")
    return Token(access_token=create_token(user.id, user.role))


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)):
    return user
