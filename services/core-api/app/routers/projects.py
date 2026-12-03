from decimal import Decimal
import uuid
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deps import get_current_user, get_db
from app.models import Project, User, Verdict, Workspace

router = APIRouter(prefix="/api/v1", tags=["projects"])


class ProjectCreate(BaseModel):
    name: str
    question: str
    spend_cap_usd: Decimal


@router.post("/workspaces/{wid}/projects", status_code=status.HTTP_201_CREATED)
def create_project(
    wid: uuid.UUID,
    payload: ProjectCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    ws = db.get(Workspace, wid)
    if not ws:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": "workspace not found"}},
        )

    if not payload.name or not payload.name.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": "name is required"}},
        )
    if not payload.question or not payload.question.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": "question is required"}},
        )
    if payload.spend_cap_usd <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": "spend_cap_usd must be greater than zero"}},
        )

    project = Project(
        workspace_id=wid,
        name=payload.name.strip(),
        question=payload.question.strip(),
        spend_cap_usd=payload.spend_cap_usd,
        status="draft",
        created_by=user.id,
    )
    db.add(project)
    db.commit()
    db.refresh(project)

    return {
        "id": str(project.id),
        "workspace_id": str(project.workspace_id),
        "name": project.name,
        "question": project.question,
        "status": project.status,
        "spend_cap_usd": float(project.spend_cap_usd),
        "created_by": str(project.created_by) if project.created_by else None,
        "created_at": project.created_at.isoformat(),
    }


@router.get("/workspaces/{wid}/projects", status_code=status.HTTP_200_OK)
def list_projects_for_workspace(
    wid: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    ws = db.get(Workspace, wid)
    if not ws:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": "workspace not found"}},
        )

    projects = db.query(Project).filter(Project.workspace_id == wid).all()
    return [
        {
            "id": str(p.id),
            "name": p.name,
            "status": p.status,
            "cost_to_date": 0.0,
            "confidence": None,
        }
        for p in projects
    ]


@router.get("/projects/{id}", status_code=status.HTTP_200_OK)
def get_project(
    id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    project = db.get(Project, id)
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": "project not found"}},
        )

    return {
        "id": str(project.id),
        "workspace_id": str(project.workspace_id),
        "name": project.name,
        "question": project.question,
        "status": project.status,
        "spend_cap_usd": float(project.spend_cap_usd),
        "cost_to_date": 0.0,
        "latest_seed_version": None,
        "status_history": [],
        "created_by": str(project.created_by) if project.created_by else None,
        "created_at": project.created_at.isoformat(),
    }


@router.get("/projects/{id}/verdict", status_code=status.HTTP_200_OK)
def get_project_verdict(
    id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    project = db.get(Project, id)
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": "project not found"}},
        )

    verdict = (
        db.execute(
            select(Verdict)
            .where(Verdict.project_id == id)
            .order_by(Verdict.created_at.desc())
        )
        .scalars()
        .first()
    )
    if not verdict:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": "no verdict yet for this project"}},
        )

    return {
        "id": str(verdict.id),
        "project_id": str(verdict.project_id),
        "simulation_id": str(verdict.simulation_id),
        "outcome": verdict.outcome,
        "agreement_score": (
            round(float(verdict.agreement_score), 3)
            if verdict.agreement_score is not None
            else None
        ),
        "confidence": verdict.confidence,
        "ranked_variants": verdict.ranked_variants,
        "objections": verdict.objections,
        "risk_flags": verdict.risk_flags,
        "report_markdown": verdict.report_markdown,
        "created_at": verdict.created_at.isoformat(),
    }
