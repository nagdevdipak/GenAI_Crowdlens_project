import uuid
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.deps import get_current_user, get_db
from app.models import CostLedger, Project, User

router = APIRouter(prefix="/api/v1", tags=["costs"])

_DEFAULT_COMPONENTS = ("grounding", "analysis", "simulation", "verdict", "report")


@router.get("/projects/{id}/costs", status_code=status.HTTP_200_OK)
def get_project_costs(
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

    rows = (
        db.query(
            CostLedger.component,
            func.sum(CostLedger.cost_usd),
            func.sum(CostLedger.tokens_in),
            func.sum(CostLedger.tokens_out),
        )
        .filter(CostLedger.project_id == id)
        .group_by(CostLedger.component)
        .all()
    )

    by_component = {comp: 0.0 for comp in _DEFAULT_COMPONENTS}
    for component, cost_sum, _tokens_in, _tokens_out in rows:
        by_component[component] = float(cost_sum or 0)

    total = round(sum(by_component.values()), 6)
    cap = float(project.spend_cap_usd)
    remaining = round(cap - total, 6)

    return {
        "total": total,
        "by_component": by_component,
        "cap": cap,
        "remaining": remaining,
    }
