import logging
import math
import re
import uuid
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import Numeric, cast, select
from sqlalchemy.orm import Session

from adapters.miroshark import validate_handoff
from app.config import get_settings
from app.models import BaselineReport, CollectedItem, GroundingJob, Project
from app.services.llm import chat, record_cost

logger = logging.getLogger(__name__)

_CITATION_BRACKET_RE = re.compile(r"\[([^\s\[\]]+)\](?!\()")
_QUOTE_WITH_ID_RE = re.compile(
    r'(?:"([^"\n]+)"|\u201c([^\u201d\n]+)\u201d)[^\n]*?\[([^\s\[\]]+)\](?!\()'
)

_NEGATIVE_HINTS = (
    "concern",
    "price",
    "expensive",
    "cost",
    "issue",
    "problem",
    "fail",
    "weak",
    "lack",
    "skeptic",
    "oppose",
    "complaint",
    "slow",
    "bad",
)
_POSITIVE_HINTS = (
    "appreciat",
    "design",
    "love",
    "great",
    "strong",
    "good",
    "best",
    "support",
    "value",
    "distinct",
    "fast",
)


class InsufficientGroundingError(Exception):
    """Raised when a project has no verified baseline report for its latest job."""


class SeedVerificationError(Exception):
    """Raised when drafted reality_seed_md fails verbatim quote or item_id checks."""


def _item_to_dict(row: CollectedItem) -> Dict[str, Any]:
    return {
        "item_id": row.item_id,
        "source": row.source,
        "url": row.url,
        "published_at": row.published_at.isoformat() if row.published_at else None,
        "text": row.text,
        "language": row.language,
        "metrics": row.metrics,
        "region": row.region,
    }


def sample_items(
    session: Session,
    job_id: uuid.UUID,
    limit: int = 200,
    extra_item_ids: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Deterministic sample of collected_items ordered by metrics->>'score' desc
    NULLS LAST, then item_id asc. Unions any cited items outside the top N so
    no reference in the baseline report is missing from the sample.
    """
    score_expr = cast(CollectedItem.metrics["score"].astext, Numeric).desc().nulls_last()
    top_rows = (
        session.execute(
            select(CollectedItem)
            .where(CollectedItem.job_id == job_id)
            .order_by(score_expr, CollectedItem.item_id.asc())
            .limit(limit)
        )
        .scalars()
        .all()
    )

    items = [_item_to_dict(r) for r in top_rows]
    seen_ids = {it["item_id"] for it in items}

    if extra_item_ids:
        missing_ids = [cid for cid in dict.fromkeys(extra_item_ids) if cid and cid not in seen_ids]
        if missing_ids:
            extra_rows = (
                session.execute(
                    select(CollectedItem)
                    .where(
                        CollectedItem.job_id == job_id,
                        CollectedItem.item_id.in_(missing_ids),
                    )
                    .order_by(CollectedItem.item_id.asc())
                )
                .scalars()
                .all()
            )
            for r in extra_rows:
                items.append(_item_to_dict(r))

    return items


def _infer_stance(text: str, sentiment: Dict[str, Any]) -> str:
    lowered = text.lower()
    neg_hits = sum(1 for kw in _NEGATIVE_HINTS if kw in lowered)
    pos_hits = sum(1 for kw in _POSITIVE_HINTS if kw in lowered)
    if neg_hits > pos_hits:
        return "skeptical"
    if pos_hits > neg_hits:
        return "supportive"

    pos = float(sentiment.get("positive") or 0.0)
    neg = float(sentiment.get("negative") or 0.0)
    if neg > pos + 0.1:
        return "skeptical"
    if pos > neg + 0.1:
        return "supportive"
    return "neutral"


def _normalize_proportions(raw_counts: List[float]) -> List[float]:
    total = math.fsum(raw_counts)
    if total <= 0:
        raise ValueError("Cannot normalize zero-sum counts")
    normalized = [round(c / total, 4) for c in raw_counts]
    drift = round(1.0 - math.fsum(normalized), 4)
    if drift != 0.0:
        max_idx = max(range(len(normalized)), key=lambda i: normalized[i])
        normalized[max_idx] = round(normalized[max_idx] + drift, 4)
    return normalized


def _pick_verbatim_samples(
    candidate_ids: List[str],
    items_by_id: Dict[str, Dict[str, Any]],
    fallback_items: List[Dict[str, Any]],
    max_samples: int = 3,
) -> List[str]:
    samples: List[str] = []
    seen_texts: Set[str] = set()
    for iid in candidate_ids:
        item = items_by_id.get(iid)
        if item and item.get("text") and item["text"] not in seen_texts:
            samples.append(item["text"])
            seen_texts.add(item["text"])
            if len(samples) >= max_samples:
                return samples

    for item in fallback_items:
        txt = item.get("text")
        if txt and txt not in seen_texts:
            samples.append(txt)
            seen_texts.add(txt)
            if len(samples) >= max_samples:
                break
    return samples


def derive_panel(summary: Dict[str, Any], items: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    """
    Derive persona_panel archetypes and proportions strictly from theme/item
    counts in the grounding data. Returns (panel_dict, low_confidence_panel).
    Thin-data rule: fewer than 30 items OR fewer than 2 themes with >=5 items each
    produces 2 archetypes and low_confidence_panel=True.
    """
    items_by_id = {it["item_id"]: it for it in items if it.get("item_id") and it.get("text")}
    themes = list(summary.get("themes") or [])
    sentiment = summary.get("sentiment") or {}

    theme_entries: List[Tuple[Dict[str, Any], int, List[str]]] = []
    for theme in themes:
        t_ids = list(dict.fromkeys((theme.get("item_ids") or []) + (theme.get("citation_item_ids") or [])))
        valid_ids = [iid for iid in t_ids if iid in items_by_id]
        count = len(valid_ids) if valid_ids else len(t_ids)
        if count > 0:
            theme_entries.append((theme, count, valid_ids))

    themes_ge_5 = [entry for entry in theme_entries if entry[1] >= 5]
    low_confidence = len(items) < 30 or len(themes_ge_5) < 2

    archetypes: List[Dict[str, Any]] = []

    if low_confidence:
        # Low-confidence path: always 2 archetypes, proportions from theme/sentiment counts
        if len(theme_entries) >= 2:
            sorted_themes = sorted(theme_entries, key=lambda x: x[1], reverse=True)[:2]
            props = _normalize_proportions([float(sorted_themes[0][1]), float(sorted_themes[1][1])])
            for (theme, count, valid_ids), prop in zip(sorted_themes, props):
                label = str(theme.get("label") or "Segment")[:60]
                claim = str(theme.get("claim") or label)[:900]
                samples = _pick_verbatim_samples(valid_ids, items_by_id, items)
                archetypes.append(
                    {
                        "name": label,
                        "proportion": prop,
                        "stance": _infer_stance(f"{label} {claim}", sentiment),
                        "description": f"Participants focused on {label} ({count} grounded items): {claim}"[:1000],
                        "language_samples": samples,
                        "llm_model": "swarm-model",
                    }
                )
        else:
            # 0 or 1 theme: derive 2 segments from positive vs non-positive sentiment split
            pos = max(0.05, float(sentiment.get("positive") or 0.5))
            rest = max(0.05, 1.0 - pos)
            props = _normalize_proportions([pos, rest])
            primary_theme = theme_entries[0][0] if theme_entries else None
            primary_ids = theme_entries[0][2] if theme_entries else []
            primary_label = str(primary_theme.get("label"))[:40] if primary_theme else "topic"

            mid = max(1, len(items) // 2)
            first_samples = _pick_verbatim_samples(primary_ids, items_by_id, items[:mid] or items)
            second_samples = _pick_verbatim_samples([], items_by_id, items[mid:] or items)

            archetypes = [
                {
                    "name": f"Supportive ({primary_label})"[:60],
                    "proportion": props[0],
                    "stance": "supportive",
                    "description": f"Participants leaning supportive in thin grounding data around {primary_label}."[:1000],
                    "language_samples": first_samples,
                    "llm_model": "swarm-model",
                },
                {
                    "name": f"Skeptical / cautious ({primary_label})"[:60],
                    "proportion": props[1],
                    "stance": "skeptical",
                    "description": f"Participants expressing caution or skepticism around {primary_label}."[:1000],
                    "language_samples": second_samples,
                    "llm_model": "swarm-model",
                },
            ]
    else:
        selected = sorted(themes_ge_5, key=lambda x: x[1], reverse=True)[:8]
        assigned_ids: Set[str] = set()
        for _theme, _count, valid_ids in selected:
            assigned_ids.update(valid_ids)

        unassigned_items = [it for it in items if it["item_id"] not in assigned_ids]
        counts = [float(entry[1]) for entry in selected]
        include_other = len(selected) < 4 and len(unassigned_items) > 0
        if include_other:
            counts.append(float(len(unassigned_items)))

        props = _normalize_proportions(counts)

        for idx, (theme, count, valid_ids) in enumerate(selected):
            label = str(theme.get("label") or f"Segment {idx + 1}")[:60]
            claim = str(theme.get("claim") or label)[:900]
            samples = _pick_verbatim_samples(valid_ids, items_by_id, items)
            archetypes.append(
                {
                    "name": label,
                    "proportion": props[idx],
                    "stance": _infer_stance(f"{label} {claim}", sentiment),
                    "description": f"Segment representing {label} ({count} grounded items): {claim}"[:1000],
                    "language_samples": samples,
                    "llm_model": "swarm-model",
                }
            )

        if include_other:
            archetypes.append(
                {
                    "name": "General observers",
                    "proportion": props[-1],
                    "stance": "neutral",
                    "description": f"Remaining grounded participants outside primary themes ({len(unassigned_items)} items).",
                    "language_samples": _pick_verbatim_samples([], items_by_id, unassigned_items),
                    "llm_model": "swarm-model",
                }
            )

    return {"archetypes": archetypes}, low_confidence


def _build_quote_pool(summary: Dict[str, Any], items: List[Dict[str, Any]], cap: int = 20) -> List[Dict[str, Any]]:
    items_by_id = {it["item_id"]: it for it in items if it.get("item_id") and it.get("text")}
    ordered: List[Dict[str, Any]] = []
    seen: Set[str] = set()

    for theme in summary.get("themes") or []:
        for cid in theme.get("citation_item_ids") or []:
            if cid in items_by_id and cid not in seen:
                ordered.append(items_by_id[cid])
                seen.add(cid)
                if len(ordered) >= cap:
                    return ordered

    for item in items:
        iid = item.get("item_id")
        if iid and iid not in seen and item.get("text"):
            ordered.append(item)
            seen.add(iid)
            if len(ordered) >= cap:
                break

    return ordered


async def draft_reality_seed(
    summary: Dict[str, Any],
    items: List[Dict[str, Any]],
    seed_text: Optional[str],
    low_confidence: bool,
    project_question: str = "",
    litellm_key: Optional[str] = None,
    session: Optional[Session] = None,
    project_id: Optional[uuid.UUID] = None,
    retry_reason: Optional[str] = None,
) -> str:
    """
    Draft reality_seed_md via LiteLLM report-model using only verified claims,
    sentiment summary, entities, and <=20 verbatim quotes from the item pool.
    """
    quote_pool = _build_quote_pool(summary, items, cap=20)
    sentiment = summary.get("sentiment") or {}
    entities = summary.get("key_entities") or []
    themes = summary.get("themes") or []

    facts_lines = [
        f"- {t.get('label')}: {t.get('claim')} [{(t.get('citation_item_ids') or [''])[0]}]"
        for t in themes
        if t.get("claim") and t.get("citation_item_ids")
    ]
    quote_lines = [
        f'- id={it["item_id"]} text="{it["text"]}"'
        for it in quote_pool
    ]

    system_prompt = (
        "You assemble a factual Reality Seed markdown document for a market simulation. "
        "STRICT RULES: "
        "(1) Use ONLY the facts, sentiment numbers, entities, and quotes supplied below. "
        "(2) Do NOT invent numbers, statistics, or item_ids. "
        "(3) In the Verbatim Quotes section, copy every quote character-for-character inside double quotes "
        'followed by its exact [item_id] on the same line, e.g. > "exact text" [item_id]. '
        "(4) Include at most 20 verbatim quotes."
    )
    user_parts = [
        f"Decision question: {project_question or 'Not specified'}",
        f"Low confidence panel: {'yes (thin data)' if low_confidence else 'no'}",
        f"Sentiment: positive={sentiment.get('positive')}, neutral={sentiment.get('neutral')}, negative={sentiment.get('negative')}",
        f"Key entities: {', '.join(entities) if entities else 'None'}",
        "Verified claims:\n" + ("\n".join(facts_lines) if facts_lines else "None"),
        "Verbatim quote pool (copy exact text inside quotes):\n" + ("\n".join(quote_lines) if quote_lines else "None"),
    ]
    if seed_text:
        user_parts.append(f"Customer seed context:\n{seed_text[:4000]}")
    if retry_reason:
        user_parts.append(f"PREVIOUS DRAFT FAILED VERIFICATION: {retry_reason}. Fix this strictly.")

    result = await chat(
        "report-model",
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ],
        # Phase 3 (P3-T4) supplies project.litellm_key; None falls back to LITELLM_MASTER_KEY.
        api_key=litellm_key,
    )

    if session is not None and project_id is not None:
        record_cost(session, project_id, "analysis", "report-model", result.usage)

    return result.content.strip()


def verify_seed(seed_md: str, items: List[Dict[str, Any]]) -> None:
    """
    Post-check on drafted reality_seed_md:
    - Every [item_id] cited in the seed must exist in items.
    - Every quoted string attributed to an [item_id] must appear verbatim in that item's text.
    - At most 20 quote attributions may appear in the seed.
    Raises SeedVerificationError on any violation.
    """
    if not isinstance(seed_md, str) or not seed_md.strip():
        raise SeedVerificationError("reality_seed_md is empty")

    items_by_id = {it["item_id"]: it["text"] for it in items if it.get("item_id") and it.get("text") is not None}

    referenced_ids = _CITATION_BRACKET_RE.findall(seed_md)
    unknown_ids = [cid for cid in referenced_ids if cid not in items_by_id]
    if unknown_ids:
        raise SeedVerificationError(
            f"Seed references unknown item_id(s): {', '.join(dict.fromkeys(unknown_ids))}"
        )

    quote_matches = list(_QUOTE_WITH_ID_RE.finditer(seed_md))
    if len(quote_matches) > 20:
        raise SeedVerificationError(
            f"Seed contains {len(quote_matches)} verbatim quote attributions, exceeding cap of 20"
        )

    for match in quote_matches:
        quote_text = match.group(1) if match.group(1) is not None else match.group(2)
        cited_id = match.group(3)
        source_text = items_by_id.get(cited_id)
        if source_text is None or quote_text not in source_text:
            raise SeedVerificationError(
                f"Quote attributed to [{cited_id}] is not verbatim in source text: {quote_text!r}"
            )


async def build_handoff(
    session: Session,
    project_id: uuid.UUID,
    variants: List[Dict[str, Any]],
    seed_text: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Assemble and validate the MiroShark handoff payload from the latest verified
    baseline report and sampled collected items. Enforces data-model invariant 2.
    """
    project = session.get(Project, project_id)
    if not project:
        raise InsufficientGroundingError(f"Project {project_id} not found")

    latest_job = (
        session.execute(
            select(GroundingJob)
            .where(GroundingJob.project_id == project_id, GroundingJob.status == "done")
            .order_by(GroundingJob.created_at.desc())
        )
        .scalars()
        .first()
    )
    if not latest_job:
        raise InsufficientGroundingError(
            f"Project {project_id} has no completed grounding job"
        )

    verified_report = (
        session.execute(
            select(BaselineReport)
            .where(BaselineReport.job_id == latest_job.id, BaselineReport.verified.is_(True))
            .order_by(BaselineReport.created_at.desc())
        )
        .scalars()
        .first()
    )
    if not verified_report:
        raise InsufficientGroundingError(
            f"Project {project_id} has no citation-verified baseline report"
        )

    summary = verified_report.summary or {}
    extra_ids: List[str] = []
    for theme in summary.get("themes") or []:
        extra_ids.extend(theme.get("citation_item_ids") or [])
        extra_ids.extend(theme.get("item_ids") or [])

    items = sample_items(session, latest_job.id, limit=200, extra_item_ids=extra_ids)
    if not items:
        raise InsufficientGroundingError(
            f"Grounding job {latest_job.id} has no collected items"
        )

    panel, low_confidence = derive_panel(summary, items)

    # Phase 3 (P3-T4) sets project.litellm_key; None falls back to LITELLM_MASTER_KEY.
    litellm_key = project.litellm_key or get_settings().LITELLM_MASTER_KEY

    seed_md = await draft_reality_seed(
        summary=summary,
        items=items,
        seed_text=seed_text,
        low_confidence=low_confidence,
        project_question=project.question,
        litellm_key=project.litellm_key,
        session=session,
        project_id=project.id,
    )
    try:
        verify_seed(seed_md, items)
    except SeedVerificationError as first_err:
        logger.warning("First reality_seed_md draft failed verify_seed: %s; redrafting once", first_err)
        seed_md = await draft_reality_seed(
            summary=summary,
            items=items,
            seed_text=seed_text,
            low_confidence=low_confidence,
            project_question=project.question,
            litellm_key=project.litellm_key,
            session=session,
            project_id=project.id,
            retry_reason=str(first_err),
        )
        verify_seed(seed_md, items)

    payload: Dict[str, Any] = {
        "simulation_id": str(uuid.uuid4()),
        "reality_seed_md": seed_md,
        "persona_panel": panel,
        "variants": [
            {
                "variant_id": str(v.get("variant_id") or uuid.uuid4()),
                "label": v["label"],
                "seed_patch_md": v["seed_patch_md"],
            }
            for v in variants
        ],
        "config": {
            "agent_count": 120,
            "rounds": 18,
            "early_stop_flat_rounds": 3,
            "model_alias": "swarm-model",
            "litellm_virtual_key": litellm_key,
        },
    }
    if low_confidence:
        payload["low_confidence_panel"] = True

    validate_handoff(payload)
    return payload
