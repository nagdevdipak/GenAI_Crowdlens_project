from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    BaselineReport,
    CollectedItem,
    GroundingJob,
    Project,
    SimRun,
    Simulation,
    Verdict,
)
from app.services.ensemble import run_direction
from app.services.llm import chat, record_cost

logger = logging.getLogger(__name__)

_DIRECTION_RANK = {"support": 0, "neutral": 1, "oppose": 2}


def confidence_from_agreement(score: Decimal | float) -> str:
    """
    Map ensemble agreement_score to confidence per data-model invariant 4:
    >= 0.9 -> 'high', >= 0.8 -> 'medium', below 0.8 -> invalid for verdict.
    """
    if score is None:
        raise ValueError("agreement_score cannot be None when computing verdict confidence")
    dec = Decimal(str(score))
    if dec >= Decimal("0.9"):
        return "high"
    if dec >= Decimal("0.8"):
        return "medium"
    raise ValueError(f"agreement_score {dec} is below 0.8 threshold; verdict not allowed")


def rank_variants(
    runs: List[Dict[str, Any]],
    variants_meta: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Rank simulated variants by winning direction (support > neutral > oppose),
    then reported stance.support magnitude when present. Never invents magnitudes
    when runs omit stance support fractions (R4).
    """
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    label_by_id: Dict[str, str] = {}
    order_ids: List[str] = []

    if variants_meta:
        for vm in variants_meta:
            vid = str(vm["variant_id"])
            label_by_id[vid] = str(vm.get("label") or vid)
            order_ids.append(vid)

    for r in runs:
        vid = str(r.get("variant_id") or "default")
        if vid not in grouped:
            grouped[vid] = []
        grouped[vid].append(r)
        if vid not in label_by_id:
            label_by_id[vid] = str(r.get("variant_label") or r.get("label") or vid)
        if vid not in order_ids:
            order_ids.append(vid)

    entries: List[Tuple[Tuple[int, float, int], Dict[str, Any]]] = []
    for idx, vid in enumerate(order_ids):
        v_runs = grouped.get(vid, [])
        if not v_runs:
            continue

        dirs = [run_direction(r) for r in v_runs]
        counts = Counter(dirs).most_common()
        if len(counts) > 1 and counts[0][1] == counts[1][1]:
            direction = "neutral"
        else:
            direction = counts[0][0]

        support_vals: List[float] = []
        for r in v_runs:
            for stance in r.get("stance_by_archetype") or []:
                if isinstance(stance, dict) and "support" in stance:
                    val = stance.get("support")
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        support_vals.append(float(val))

        support_val: Optional[float] = (
            round(sum(support_vals) / len(support_vals), 4) if support_vals else None
        )

        entry = {
            "variant_id": vid,
            "label": label_by_id.get(vid, vid),
            "direction": direction,
            "support": support_val,
        }
        sort_key = (
            _DIRECTION_RANK.get(direction, 1),
            -(support_val if support_val is not None else -1.0),
            idx,
        )
        entries.append((sort_key, entry))

    entries.sort(key=lambda item: item[0])
    return [item[1] for item in entries]


def collect_objections(
    runs: List[Dict[str, Any]],
    baseline: Optional[Dict[str, Any]],
    items_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Merge simulated run top_objections (origin='sim') with verified baseline themes
    (origin='real'), deduping by theme label while preserving real evidence and
    capping at top 5 entries.
    """
    by_theme: Dict[str, Dict[str, Any]] = {}
    seen_quotes: Dict[str, set[Tuple[str, str]]] = {}
    score_by_theme: Counter[str] = Counter()

    def _ensure_theme(display_label: str) -> str:
        key = display_label.strip().lower()
        if key not in by_theme:
            by_theme[key] = {"theme": display_label.strip(), "quotes": []}
            seen_quotes[key] = set()
        return key

    for r in runs:
        run_id = r.get("run_id") or r.get("id")
        for obj in r.get("top_objections") or []:
            if not isinstance(obj, dict) or not obj.get("theme"):
                continue
            key = _ensure_theme(str(obj["theme"]))
            score_by_theme[key] += 1
            for raw_ref in obj.get("quote_refs") or []:
                ref_str = str(raw_ref)
                if run_id and not ref_str.startswith(f"{run_id}:"):
                    full_ref = f"{run_id}:{ref_str}"
                else:
                    full_ref = ref_str
                sig = ("sim", full_ref)
                if sig in seen_quotes[key]:
                    continue
                seen_quotes[key].add(sig)
                by_theme[key]["quotes"].append(
                    {
                        "text": f"Simulated agent post ({ref_str}) raising {by_theme[key]['theme']}",
                        "origin": "sim",
                        "ref": full_ref,
                    }
                )

    for b_theme in (baseline or {}).get("themes") or []:
        if not isinstance(b_theme, dict) or not b_theme.get("label"):
            continue
        label = str(b_theme["label"])
        key = _ensure_theme(label)
        cids = [str(cid) for cid in (b_theme.get("citation_item_ids") or []) if cid]
        if not cids:
            continue
        # Boost slightly so themes corroborated by real data aren't dropped before sim-only noise
        score_by_theme[key] += 1
        for cid in cids:
            sig = ("real", cid)
            if sig in seen_quotes[key]:
                continue
            seen_quotes[key].add(sig)
            item = (items_by_id or {}).get(cid)
            text = (
                str(item["text"])
                if item and item.get("text")
                else str(b_theme.get("claim") or label)
            )
            q_entry: Dict[str, Any] = {
                "text": text,
                "origin": "real",
                "ref": cid,
            }
            if item:
                q_entry["source"] = item.get("source")
                q_entry["published_at"] = item.get("published_at")
                q_entry["url"] = item.get("url")
            by_theme[key]["quotes"].append(q_entry)

    ranked_keys = sorted(
        by_theme.keys(),
        key=lambda k: (
            -score_by_theme[k],
            -sum(1 for q in by_theme[k]["quotes"] if q["origin"] == "real"),
            k,
        ),
    )[:5]

    result: List[Dict[str, Any]] = []
    for k in ranked_keys:
        entry = by_theme[k]
        # Keep real quotes first, then sim quotes so evidence is never buried
        real_q = [q for q in entry["quotes"] if q["origin"] == "real"]
        sim_q = [q for q in entry["quotes"] if q["origin"] == "sim"]
        result.append({"theme": entry["theme"], "quotes": real_q + sim_q})
    return result


def _collect_reference_needles(fields: Dict[str, Any]) -> List[str]:
    needles: List[str] = []

    def _add(val: Any) -> None:
        if isinstance(val, str):
            s = val.strip()
            if s:
                needles.append(s.lower())

    _add(fields.get("confidence"))
    _add(fields.get("outcome"))

    score = fields.get("agreement_score")
    if score is not None:
        s_str = str(score)
        _add(s_str)
        try:
            f_val = float(score)
            _add(f"{f_val:.3f}")
            _add(f"{f_val:.2f}")
            _add(f"{round(f_val * 100)}%")
            _add(f"{f_val * 100:.1f}%")
        except (TypeError, ValueError):
            pass

    for rv in fields.get("ranked_variants") or []:
        if not isinstance(rv, dict):
            continue
        _add(rv.get("label"))
        _add(rv.get("direction"))
        if rv.get("support") is not None:
            _add(str(rv["support"]))

    for obj in fields.get("objections") or []:
        if not isinstance(obj, dict):
            continue
        _add(obj.get("theme"))
        for q in obj.get("quotes") or []:
            if not isinstance(q, dict):
                continue
            _add(q.get("ref"))
            q_text = (q.get("text") or "").strip()
            if q_text:
                _add(q_text[:36])

    for flag in fields.get("risk_flags") or []:
        _add(flag)

    return list(dict.fromkeys(needles))


def strip_unreferenced_paragraphs(md: str, fields: Dict[str, Any]) -> str:
    """
    Split markdown on blank lines and drop any paragraph that does not reference
    at least one verdict field (variant label, objection theme, quote fragment/ref,
    confidence, agreement_score, or risk flag). Dropped paragraphs are logged.
    """
    if not md or not md.strip():
        return ""

    needles = _collect_reference_needles(fields)
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", md.strip()) if p.strip()]
    kept: List[str] = []

    for para in paragraphs:
        lower = para.lower()
        if any(needle in lower for needle in needles):
            kept.append(para)
        else:
            logger.info("Stripped unreferenced verdict paragraph: %s", para)

    return "\n\n".join(kept)


def _fallback_markdown(fields: Dict[str, Any]) -> str:
    outcome = fields.get("outcome")
    score = fields.get("agreement_score")
    if outcome == "no_consensus":
        lines = [f"# No consensus (agreement {score})"]
        for flag in fields.get("risk_flags") or []:
            lines.append(f"- {flag}")
        return "\n\n".join(lines)

    confidence = fields.get("confidence") or "medium"
    ranked = fields.get("ranked_variants") or []
    if ranked:
        top = ranked[0]
        lines = [
            f"# Verdict: {top['label']} ({top['direction']}) — {confidence} confidence (agreement {score})"
        ]
        for rv in ranked:
            lines.append(f"- {rv['label']}: direction={rv['direction']}, support={rv.get('support')}")
    else:
        lines = [f"# Verdict — {confidence} confidence (agreement {score})"]

    for obj in fields.get("objections") or []:
        refs = ", ".join(q["ref"] for q in (obj.get("quotes") or [])[:2])
        lines.append(f"- Objection: {obj['theme']} ({refs})")
    for flag in fields.get("risk_flags") or []:
        lines.append(f"- Risk: {flag}")
    return "\n\n".join(lines)


async def draft_markdown(
    fields: Dict[str, Any],
    litellm_key: Optional[str] = None,
    session: Optional[Session] = None,
    project_id: Optional[uuid.UUID] = None,
) -> str:
    """
    Draft one-page verdict markdown via report-model using only structured verdict
    fields as source material, then enforce strip_unreferenced_paragraphs.
    """
    source_json = json.dumps(fields, ensure_ascii=False, indent=2)
    system_prompt = (
        "You write concise one-page executive verdict memos. Use ONLY facts, variant labels, "
        "directions, objection themes, quote texts/refs, risk flags, confidence, and agreement_score "
        "provided in the JSON. Every paragraph MUST explicitly name at least one variant label, "
        "objection theme, quote ref, risk flag, confidence level, or agreement_score from the JSON. "
        "Never invent market sizes, percentages, or numbers not present in the JSON."
    )
    if fields.get("outcome") == "no_consensus":
        system_prompt += " Outcome is no_consensus: write a divergence summary ONLY, with NO variant rankings."

    user_prompt = f"Verdict fields JSON:\n```json\n{source_json}\n```"

    for attempt in range(2):
        strict_note = (
            ""
            if attempt == 0
            else "\nPrevious draft contained unreferenced paragraphs and was stripped. Cite fields verbatim in every paragraph."
        )
        res = await chat(
            "report-model",
            [
                {"role": "system", "content": system_prompt + strict_note},
                {"role": "user", "content": user_prompt},
            ],
            api_key=litellm_key,
        )
        if session is not None and project_id is not None:
            record_cost(
                session,
                project_id=project_id,
                component="verdict",
                model_alias="report-model",
                usage=res.usage,
            )

        cleaned = strip_unreferenced_paragraphs(res.content, fields)
        if cleaned:
            return cleaned

    return _fallback_markdown(fields)


def _has_variant_tie(ranked: List[Dict[str, Any]]) -> bool:
    if len(ranked) < 2:
        return False
    first, second = ranked[0], ranked[1]
    return first["direction"] == second["direction"] and first.get("support") == second.get("support")


async def build_verdict(
    session: Session,
    simulation_id: uuid.UUID,
) -> Verdict:
    """
    Populate ranked_variants, objections, risk_flags, confidence, and verified
    report_markdown on the Verdict row for simulation_id.
    """
    sim = session.get(Simulation, simulation_id)
    if not sim:
        raise ValueError(f"Simulation {simulation_id} not found")

    project = session.get(Project, sim.project_id)
    verdict = (
        session.execute(
            select(Verdict)
            .where(Verdict.simulation_id == simulation_id)
            .order_by(Verdict.created_at.desc())
        )
        .scalars()
        .first()
    )
    if verdict is None:
        raise ValueError(f"Verdict skeleton missing for simulation {simulation_id}")

    run_rows = (
        session.execute(
            select(SimRun)
            .where(SimRun.simulation_id == simulation_id)
            .order_by(SimRun.ensemble_index.asc(), SimRun.created_at.asc())
        )
        .scalars()
        .all()
    )

    run_dicts: List[Dict[str, Any]] = []
    for row in run_rows:
        res = dict(row.results or {})
        res.setdefault("run_id", str(row.id))
        res.setdefault("variant_id", str(row.variant_id))
        res.setdefault("variant_label", row.variant_label)
        run_dicts.append(res)

    variants_meta = list(sim.request.get("variants") or [])
    litellm_key = project.litellm_key if project and project.litellm_key else get_settings().LITELLM_MASTER_KEY
    score_float = (
        float(Decimal(str(verdict.agreement_score)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))
        if verdict.agreement_score is not None
        else None
    )

    if verdict.outcome == "no_consensus":
        verdict.confidence = None
        verdict.ranked_variants = None
        verdict.objections = None

        risk_flags: List[str] = ["ensemble reached 7 runs without convergence"]
        for vm in variants_meta:
            vid = str(vm["variant_id"])
            v_dirs = Counter(run_direction(r) for r in run_dicts if str(r.get("variant_id")) == vid)
            if v_dirs:
                split = " / ".join(f"{cnt} {d}" for d, cnt in v_dirs.most_common())
                risk_flags.append(f"direction split on {vm['label']}: {split}")
        verdict.risk_flags = risk_flags

        fields = {
            "outcome": "no_consensus",
            "agreement_score": score_float,
            "confidence": None,
            "ranked_variants": None,
            "objections": None,
            "risk_flags": risk_flags,
        }
        try:
            verdict.report_markdown = await draft_markdown(
                fields, litellm_key=litellm_key, session=session, project_id=sim.project_id
            )
        except Exception as exc:
            logger.warning("Verdict markdown LLM draft failed (%s); using deterministic summary", exc)
            verdict.report_markdown = _fallback_markdown(fields)

        session.commit()
        session.refresh(verdict)
        return verdict

    # outcome == 'verdict'
    verdict.confidence = confidence_from_agreement(verdict.agreement_score)
    ranked = rank_variants(run_dicts, variants_meta=variants_meta)

    latest_job = (
        session.execute(
            select(GroundingJob)
            .where(GroundingJob.project_id == sim.project_id, GroundingJob.status == "done")
            .order_by(GroundingJob.created_at.desc())
        )
        .scalars()
        .first()
    )
    verified_report = None
    items_by_id: Dict[str, Dict[str, Any]] = {}
    if latest_job:
        verified_report = (
            session.execute(
                select(BaselineReport)
                .where(BaselineReport.job_id == latest_job.id, BaselineReport.verified.is_(True))
                .order_by(BaselineReport.created_at.desc())
            )
            .scalars()
            .first()
        )
        item_rows = (
            session.execute(select(CollectedItem).where(CollectedItem.job_id == latest_job.id))
            .scalars()
            .all()
        )
        items_by_id = {
            it.item_id: {
                "item_id": it.item_id,
                "source": it.source,
                "url": it.url,
                "published_at": it.published_at.isoformat() if it.published_at else None,
                "text": it.text,
            }
            for it in item_rows
        }

    baseline_summary = verified_report.summary if verified_report else {}
    objections = collect_objections(run_dicts, baseline_summary, items_by_id=items_by_id)

    risk_flags = []
    if sim.request.get("low_confidence_panel"):
        risk_flags.append("low_confidence_panel: thin grounding data yielded 2-archetype panel")
    if _has_variant_tie(ranked):
        risk_flags.append(
            f"variant tie between {ranked[0]['label']} and {ranked[1]['label']} on direction/support"
        )
    if verdict.confidence == "medium":
        risk_flags.append(f"medium ensemble agreement ({score_float})")

    verdict.ranked_variants = ranked
    verdict.objections = objections
    verdict.risk_flags = risk_flags

    fields = {
        "outcome": "verdict",
        "agreement_score": score_float,
        "confidence": verdict.confidence,
        "ranked_variants": ranked,
        "objections": objections,
        "risk_flags": risk_flags,
    }
    try:
        verdict.report_markdown = await draft_markdown(
            fields, litellm_key=litellm_key, session=session, project_id=sim.project_id
        )
    except Exception as exc:
        logger.warning("Verdict markdown LLM draft failed (%s); using deterministic summary", exc)
        verdict.report_markdown = _fallback_markdown(fields)

    session.commit()
    session.refresh(verdict)
    return verdict
