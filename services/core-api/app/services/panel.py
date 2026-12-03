import copy
import math
from typing import Any, Dict, List
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from adapters.miroshark import validate_panel
from app.models import PersonaPanel


def renormalize(panel: Dict[str, Any]) -> Dict[str, Any]:
    """
    Return a deep copy of panel with archetype proportions normalized to sum to
    1.0 (+/- 0.01), adjusting residual rounding drift on the largest archetype.
    Raises ValueError on empty archetypes, non-finite/negative/zero proportions,
    or zero-sum proportions.
    """
    if not isinstance(panel, dict):
        raise ValueError("panel must be an object")

    archetypes = panel.get("archetypes")
    if not isinstance(archetypes, list) or len(archetypes) == 0:
        raise ValueError("panel.archetypes must be a non-empty list")

    raw_props: List[float] = []
    for idx, arch in enumerate(archetypes):
        if not isinstance(arch, dict):
            raise ValueError(f"archetypes[{idx}] must be an object")
        prop = arch.get("proportion")
        if (
            not isinstance(prop, (int, float))
            or isinstance(prop, bool)
            or not math.isfinite(float(prop))
            or float(prop) <= 0.0
        ):
            raise ValueError(f"archetypes[{idx}].proportion must be > 0")
        raw_props.append(float(prop))

    total = math.fsum(raw_props)
    if total <= 0.0 or not math.isfinite(total):
        raise ValueError("archetype proportions must sum to a positive number")

    normalized = [round(p / total, 4) for p in raw_props]
    drift = round(1.0 - math.fsum(normalized), 4)
    if drift != 0.0:
        max_idx = max(range(len(normalized)), key=lambda i: normalized[i])
        normalized[max_idx] = round(normalized[max_idx] + drift, 4)

    result = copy.deepcopy(panel)
    for arch, norm_prop in zip(result["archetypes"], normalized):
        arch["proportion"] = norm_prop

    violations = validate_panel(result)
    if violations:
        raise ValueError("; ".join(violations))

    return result


def next_version(session: Session, project_id: uuid.UUID) -> int:
    """Return COALESCE(MAX(version), 0) + 1 for a project's persona panels."""
    current_max = session.execute(
        select(func.coalesce(func.max(PersonaPanel.version), 0)).where(
            PersonaPanel.project_id == project_id
        )
    ).scalar_one()
    return int(current_max) + 1
