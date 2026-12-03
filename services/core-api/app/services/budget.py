from decimal import Decimal
import logging
from typing import Any, Dict, Optional
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import CostLedger, Project

logger = logging.getLogger(__name__)

# Conservative fallback estimate when LiteLLM model pricing is unavailable (R4:
# documented estimate, not presented as actual spend).
_DEFAULT_TOKENS_PER_AGENT_ROUND = 400
_CONSERVATIVE_USD_PER_1K_TOKENS = Decimal("0.0005")


class BudgetExceededError(Exception):
    def __init__(self, message: str, spent: Decimal, estimate: Decimal, cap: Decimal):
        super().__init__(message)
        self.message = message
        self.spent = spent
        self.estimate = estimate
        self.cap = cap


def estimate_simulation_cost(
    config: Dict[str, Any],
    variant_count: int = 1,
    ensemble_runs: int = 3,
    usd_per_1k_tokens: Optional[Decimal] = None,
) -> Decimal:
    """
    Estimate upfront simulation cost from agent_count * rounds * variants * ensemble_runs
    using LiteLLM pricing when supplied, or a documented conservative fallback constant.
    """
    agent_count = int(config.get("agent_count") or 120)
    rounds = int(config.get("rounds") or 18)
    rate = usd_per_1k_tokens if usd_per_1k_tokens is not None else _CONSERVATIVE_USD_PER_1K_TOKENS

    total_tokens = Decimal(agent_count * rounds * variant_count * ensemble_runs * _DEFAULT_TOKENS_PER_AGENT_ROUND)
    estimate = (total_tokens / Decimal(1000)) * rate
    return estimate.quantize(Decimal("0.0001"))


def _project_spend(session: Session, project_id: uuid.UUID, component: Optional[str] = None) -> Decimal:
    stmt = select(func.coalesce(func.sum(CostLedger.cost_usd), 0)).where(
        CostLedger.project_id == project_id
    )
    if component is not None:
        stmt = stmt.where(CostLedger.component == component)
    total = session.execute(stmt).scalar_one()
    return Decimal(str(total or 0))


def preflight(session: Session, project_id: uuid.UUID, estimate: Decimal) -> None:
    """
    Enforce data-model invariant 3: SUM(cost_ledger.cost_usd) + estimate <= spend_cap_usd.
    If exceeded, transitions project.status to 'halted_budget', commits, and raises
    BudgetExceededError.
    """
    project = session.get(Project, project_id)
    if not project:
        raise ValueError(f"Project {project_id} not found")

    spent = _project_spend(session, project_id)
    cap = Decimal(str(project.spend_cap_usd))
    if spent + estimate > cap:
        project.status = "halted_budget"
        session.commit()
        msg = (
            f"estimated cost {estimate:.2f} + spent {spent:.2f} exceeds "
            f"spend_cap_usd {cap:.2f}; project halted_budget"
        )
        logger.warning("Budget preflight failed for project %s: %s", project_id, msg)
        raise BudgetExceededError(msg, spent=spent, estimate=estimate, cap=cap)


async def check_spend_mid_run(session: Session, project_id: uuid.UUID) -> bool:
    """
    Check accumulated project spend against spend_cap_usd during an active ensemble.
    Returns True and halts the project ('halted_budget') if the cap is reached/exceeded.
    """
    # TODO(phase-3): poll LiteLLM spend API for project.litellm_key once P3-T4
    # provisions per-project virtual keys; Phase 2 uses cost_ledger sums.
    project = session.get(Project, project_id)
    if not project:
        return False

    spent = _project_spend(session, project_id)
    cap = Decimal(str(project.spend_cap_usd))
    if spent > cap:
        project.status = "halted_budget"
        session.commit()
        logger.warning(
            "Mid-run spend %.4f exceeded spend_cap_usd %.2f for project %s; halted_budget",
            spent,
            cap,
            project_id,
        )
        return True
    return False
