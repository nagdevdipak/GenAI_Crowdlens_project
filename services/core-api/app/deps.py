import uuid
from typing import Generator
from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import SessionLocal
from app.models import User, Workspace, WorkspaceMember
from adapters.bettafish import BettaFishAdapter
from adapters.miroshark import MiroSharkAdapter

# Fixed synthetic UUIDs for dev-mode identity (AUTH_DISABLED=true)
DEV_USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
DEV_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_current_user(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    if settings.AUTH_DISABLED:
        user = db.query(User).filter(User.id == DEV_USER_ID).first()
        if not user:
            user = User(
                id=DEV_USER_ID,
                email="dev@crowdlens.local",
                display_name="Dev Owner",
            )
            db.add(user)
            db.commit()
            db.refresh(user)
        return user
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"error": {"code": "UNAUTHORIZED", "message": "Authentication required"}},
    )


def get_dev_workspace(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> Workspace:
    if settings.AUTH_DISABLED:
        ws = db.query(Workspace).filter(Workspace.id == DEV_WORKSPACE_ID).first()
        if not ws:
            ws = Workspace(
                id=DEV_WORKSPACE_ID,
                name="Default Workspace",
                spend_cap_usd=100.00,
            )
            db.add(ws)
            db.flush()

            member = WorkspaceMember(
                workspace_id=ws.id,
                user_id=user.id,
                role="owner",
            )
            db.add(member)
            db.commit()
            db.refresh(ws)
        return ws
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"error": {"code": "UNAUTHORIZED", "message": "Authentication required"}},
    )


def get_bettafish_adapter(
    settings: Settings = Depends(get_settings),
) -> BettaFishAdapter:
    return BettaFishAdapter(
        token=settings.INTERNAL_SERVICE_TOKEN,
        base_url="http://bettafish:5001",
    )


def get_miroshark_adapter(
    settings: Settings = Depends(get_settings),
) -> MiroSharkAdapter:
    return MiroSharkAdapter(
        token=settings.INTERNAL_SERVICE_TOKEN,
        base_url="http://miroshark:5002",
    )
