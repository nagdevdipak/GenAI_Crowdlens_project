from typing import Any, Dict
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from adapters.miroshark import validate_panel
from app.deps import get_current_user, get_db
from app.models import BaselineReport, GroundingJob, PersonaPanel, Project, User
from app.services.handoff import derive_panel, sample_items
from app.services.panel import next_version, renormalize

router = APIRouter(prefix="/api/v1", tags=["personas"])


class PersonaPanelUpdateRequest(BaseModel):
    panel: Dict[str, Any]


def _insert_panel_version(
    db: Session,
    project_id: uuid.UUID,
    panel: Dict[str, Any],
    edited_by: uuid.UUID | None,
) -> PersonaPanel:
    """Insert a new immutable persona_panels version row, retrying once on version race."""
    for attempt in range(2):
        ver = next_version(db, project_id)
        row = PersonaPanel(
            project_id=project_id,
            version=ver,
            panel=panel,
            edited_by=edited_by,
        )
        db.add(row)
        try:
            db.commit()
            db.refresh(row)
            return row
        except IntegrityError as exc:
            db.rollback()
            if attempt == 0:
                continue
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "error": {
                        "code": "CONFLICT",
                        "message": "concurrent persona panel version conflict; retry",
                    }
                },
            ) from exc
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={"error": {"code": "CONFLICT", "message": "concurrent persona panel conflict"}},
    )


@router.post("/projects/{id}/persona-panel/generate", status_code=status.HTTP_201_CREATED)
def generate_persona_panel(
    id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    project = db.get(Project, id)
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": f"Project {id} not found"}},
        )

    latest_job = (
        db.execute(
            select(GroundingJob)
            .where(GroundingJob.project_id == id, GroundingJob.status == "done")
            .order_by(GroundingJob.created_at.desc())
        )
        .scalars()
        .first()
    )
    verified_report = None
    if latest_job:
        verified_report = (
            db.execute(
                select(BaselineReport)
                .where(
                    BaselineReport.job_id == latest_job.id,
                    BaselineReport.verified.is_(True),
                )
                .order_by(BaselineReport.created_at.desc())
            )
            .scalars()
            .first()
        )

    if not latest_job or not verified_report:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": {
                    "code": "INSUFFICIENT_GROUNDING",
                    "message": "persona panel requires a citation-verified baseline report",
                }
            },
        )

    summary = verified_report.summary or {}
    extra_ids = []
    for theme in summary.get("themes") or []:
        extra_ids.extend(theme.get("citation_item_ids") or [])
        extra_ids.extend(theme.get("item_ids") or [])

    items = sample_items(db, latest_job.id, limit=200, extra_item_ids=extra_ids)
    if not items:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": {
                    "code": "INSUFFICIENT_GROUNDING",
                    "message": "persona panel requires collected grounding items",
                }
            },
        )

    panel, _low_confidence = derive_panel(summary, items)
    violations = validate_panel(panel)
    if violations:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": "; ".join(violations)}},
        )

    row = _insert_panel_version(db, id, panel, edited_by=None)
    return {"panel_id": str(row.id), "version": row.version}


@router.get("/projects/{id}/persona-panel", status_code=status.HTTP_200_OK)
def get_persona_panel(
    id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    project = db.get(Project, id)
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": f"Project {id} not found"}},
        )

    row = (
        db.execute(
            select(PersonaPanel)
            .where(PersonaPanel.project_id == id)
            .order_by(PersonaPanel.version.desc())
        )
        .scalars()
        .first()
    )
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": "no persona panel generated yet"}},
        )

    return {
        "panel_id": str(row.id),
        "project_id": str(row.project_id),
        "version": row.version,
        "edited_by": str(row.edited_by) if row.edited_by else None,
        "created_at": row.created_at.isoformat(),
        "panel": row.panel,
    }


@router.put("/persona-panels/{panel_id}", status_code=status.HTTP_201_CREATED)
def update_persona_panel(
    panel_id: uuid.UUID,
    payload: PersonaPanelUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Addressing an existing panel row always appends a new immutable version to its project.
    existing = db.get(PersonaPanel, panel_id)
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": f"Persona panel {panel_id} not found"}},
        )

    try:
        normalized_panel = renormalize(payload.panel)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": str(exc)}},
        ) from exc

    row = _insert_panel_version(db, existing.project_id, normalized_panel, edited_by=user.id)
    return {"panel_id": str(row.id), "version": row.version}
