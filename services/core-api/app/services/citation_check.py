import uuid
from typing import Any, Dict, Optional, Set

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import BaselineReport, CollectedItem


def verify_report(
    session: Session,
    job_id: uuid.UUID,
    summary: Dict[str, Any],
    report_id: Optional[uuid.UUID] = None,
) -> bool:
    """
    Verify that every theme claim in a baseline report summary has at least one
    citation_item_id and that every cited item_id exists in collected_items for
    the given job_id (single batched query). Updates baseline_reports.verified
    and commits if a matching report row exists.
    """
    is_valid = _check_summary_citations(session, job_id, summary)

    if report_id is not None:
        report = session.get(BaselineReport, report_id)
    else:
        report = (
            session.execute(
                select(BaselineReport)
                .where(BaselineReport.job_id == job_id)
                .order_by(BaselineReport.created_at.desc())
            )
            .scalars()
            .first()
        )

    if report is not None:
        report.verified = is_valid
        session.commit()

    return is_valid


def _check_summary_citations(
    session: Session,
    job_id: uuid.UUID,
    summary: Dict[str, Any],
) -> bool:
    if not isinstance(summary, dict):
        return False

    themes = summary.get("themes")
    if not isinstance(themes, list):
        return False

    if len(themes) == 0:
        return True

    cited_ids: Set[str] = set()
    for theme in themes:
        if not isinstance(theme, dict):
            return False

        claim = theme.get("claim")
        if not isinstance(claim, str) or not claim.strip():
            return False

        citations = theme.get("citation_item_ids")
        if not isinstance(citations, list) or len(citations) < 1:
            return False

        for cid in citations:
            if not isinstance(cid, str) or not cid.strip():
                return False
            cited_ids.add(cid)

    if not cited_ids:
        return False

    found_ids = set(
        session.execute(
            select(CollectedItem.item_id).where(
                CollectedItem.job_id == job_id,
                CollectedItem.item_id.in_(list(cited_ids)),
            )
        )
        .scalars()
        .all()
    )

    return cited_ids.issubset(found_ids)
