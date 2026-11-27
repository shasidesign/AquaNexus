from sqlalchemy.orm import Session
from ..models import AuditLog


def audit(db: Session, user, action: str, detail: str = "", organization_id: int | None = None) -> None:
    if organization_id is None:
        raise ValueError("organization_id is required for audit records")
    db.add(AuditLog(user_id=getattr(user, "id", None), organization_id=organization_id,
                    action=action, detail=detail))
