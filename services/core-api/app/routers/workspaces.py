from typing import List, Optional
from decimal import Decimal
import uuid
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.deps import get_current_user, get_db
from app.models import User, Workspace, WorkspaceMember

router = APIRouter(prefix="/api/v1/workspaces", tags=["workspaces"])


class WorkspaceCreate(BaseModel):
    name: str


class WorkspaceResponse(BaseModel):
    id: uuid.UUID
    name: str
    spend_cap_usd: Decimal
    role: str
    created_at: str

    class Config:
        from_attributes = True


@router.post("", status_code=status.HTTP_201_CREATED)
def create_workspace(
    payload: WorkspaceCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not payload.name or not payload.name.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": "name is required"}},
        )

    ws = Workspace(name=payload.name.strip())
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

    return {
        "id": str(ws.id),
        "name": ws.name,
        "spend_cap_usd": float(ws.spend_cap_usd),
        "role": "owner",
        "created_at": ws.created_at.isoformat(),
    }


@router.get("", status_code=status.HTTP_200_OK)
def list_workspaces(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    memberships = (
        db.query(WorkspaceMember, Workspace)
        .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
        .filter(WorkspaceMember.user_id == user.id)
        .all()
    )

    return [
        {
            "id": str(ws.id),
            "name": ws.name,
            "role": member.role,
            "spend_cap_usd": float(ws.spend_cap_usd),
            "created_at": ws.created_at.isoformat(),
        }
        for member, ws in memberships
    ]
