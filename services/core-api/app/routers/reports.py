import uuid
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.deps import get_current_user, get_db
from app.models import BaselineReport, User

router = APIRouter(prefix="/api/v1", tags=["reports"])


@router.get("/reports/baseline/{report_id}", status_code=status.HTTP_200_OK)
def get_baseline_report(
    report_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    report = db.get(BaselineReport, report_id)
    if not report:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": f"Baseline report {report_id} not found"}},
        )

    summary = report.summary if isinstance(report.summary, dict) else {}
    if summary.get("_status") == "running":
        return {
            "report_id": str(report.id),
            "status": "running",
        }

    if summary.get("_status") == "failed":
        err_msg = summary.get("error") or "baseline analysis failed"
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": {"code": "INSUFFICIENT_GROUNDING", "message": err_msg}},
        )

    if not report.verified:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": {
                    "code": "INSUFFICIENT_GROUNDING",
                    "message": "baseline report failed citation verification; rerun analyze",
                }
            },
        )

    return {
        "report_id": str(report.id),
        "status": "done",
        "verified": True,
        "summary": report.summary,
    }
