import uuid
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.deps import get_bettafish_adapter, get_current_user, get_db
from app.models import CollectedItem, GroundingJob, Project, User
from app.services.grounding import run_grounding
from adapters.bettafish import BettaFishAdapter

router = APIRouter(prefix="/api/v1", tags=["grounding"])


class GroundingLaunchRequest(BaseModel):
    keywords: List[str] = Field(..., min_length=1, max_length=20)
    sources: List[str] = Field(..., min_length=1)
    region: str = "global"
    languages: List[str] = ["en"]
    time_window_days: int = Field(30, ge=1, le=365)
    max_items_per_source: int = Field(500, ge=1, le=1000)


@router.post("/projects/{id}/grounding", status_code=status.HTTP_202_ACCEPTED)
async def launch_grounding(
    id: uuid.UUID,
    payload: GroundingLaunchRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    adapter: BettaFishAdapter = Depends(get_bettafish_adapter),
):
    project = db.get(Project, id)
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": f"Project {id} not found"}},
        )

    # Check supported sources
    valid_sources = {"reddit", "youtube"}
    for src in payload.sources:
        if src not in valid_sources:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"error": {"code": "VALIDATION", "message": f"Unsupported source: {src}"}},
            )

    # Check for active running grounding job
    running_job = (
        db.query(GroundingJob)
        .filter(GroundingJob.project_id == id, GroundingJob.status.in_(["queued", "running"]))
        .first()
    )
    if running_job:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": {
                    "code": "CONFLICT",
                    "message": f"Grounding job {running_job.id} already running",
                }
            },
        )

    job_id = uuid.uuid4()
    req_dict = {
        "job_id": str(job_id),
        "topic": project.question,
        "keywords": list(dict.fromkeys(payload.keywords)),
        "sources": payload.sources,
        "region": payload.region,
        "languages": payload.languages,
        "max_items_per_source": payload.max_items_per_source,
        "time_window_days": payload.time_window_days,
    }

    job = GroundingJob(
        id=job_id,
        project_id=id,
        request=req_dict,
        status="queued",
        progress=None,
    )
    db.add(job)
    project.status = "grounding"
    db.commit()

    # Call adapter to start collect
    await adapter.start_collect(req_dict)

    # Register background poller
    background_tasks.add_task(run_grounding, job_id, adapter)

    return {"job_id": str(job_id)}


@router.get("/grounding/{job_id}", status_code=status.HTTP_200_OK)
def get_grounding_status(
    job_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    job = db.get(GroundingJob, job_id)
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": f"Job {job_id} not found"}},
        )

    return {
        "job_id": str(job.id),
        "status": job.status,
        "progress": job.progress,
        "error": None if job.status != "failed" else {"code": "UPSTREAM_FAILURE", "message": "Grounding failed"},
    }


@router.get("/grounding/{job_id}/items", status_code=status.HTTP_200_OK)
def get_grounding_items(
    job_id: uuid.UUID,
    source: Optional[str] = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if limit > 200:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": "limit cannot exceed 200"}},
        )

    job = db.get(GroundingJob, job_id)
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": f"Job {job_id} not found"}},
        )

    query = db.query(CollectedItem).filter(CollectedItem.job_id == job_id)
    if source:
        query = query.filter(CollectedItem.source == source)

    total = query.count()
    items = query.order_by(CollectedItem.published_at.desc(), CollectedItem.item_id).offset(offset).limit(limit).all()

    return {
        "items": [
            {
                "item_id": it.item_id,
                "source": it.source,
                "url": it.url,
                "published_at": it.published_at.isoformat() if it.published_at else None,
                "text": it.text,
                "language": it.language,
                "metrics": it.metrics,
                "region": it.region,
            }
            for it in items
        ],
        "total": total,
    }
