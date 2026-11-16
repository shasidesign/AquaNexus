from sqlalchemy.orm import Session

from ..models import AuditLog


def audit(db: Session, user, action: str, detail: str = "") -> None:
    db.add(AuditLog(user_id=getattr(user, "id", None), action=action, detail=detail))
    db.commit()
