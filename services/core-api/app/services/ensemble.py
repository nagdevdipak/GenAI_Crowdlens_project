import asyncio
from collections import Counter
import copy
from decimal import Decimal, ROUND_HALF_UP
import logging
from typing import Any, Dict, List, Optional
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from adapters.miroshark import MiroSharkAdapter
from app.db import SessionLocal
from app.models import Project, SimRun, Simulation, Verdict
from app.services.budget import check_spend_mid_run

logger = logging.getLogger(__name__)


def run_direction(run_results: Dict[str, Any]) -> str:
    """
    Determine a simulation run's winning direction ('support' | 'oppose' | 'neutral')
    from stance_by_archetype majority when available, falling back to final_sentiment.
    """
    stances = run_results.get("stance_by_archetype") or []
    if stances:
        support_total = sum(float(s.get("support") or 0.0) for s in stances)
        oppose_total = sum(float(s.get("oppose") or 0.0) for s in stances)
        neutral_total = sum(float(s.get("neutral") or 0.0) for s in stances)
        if support_total > oppose_total and support_total >= neutral_total:
            return "support"
        if oppose_total > support_total and oppose_total >= neutral_total:
            return "oppose"
        return "neutral"

    sentiment = run_results.get("final_sentiment") or {}
    pos = float(sentiment.get("positive") or 0.0)
    neg = float(sentiment.get("negative") or 0.0)
    neu = float(sentiment.get("neutral") or 0.0)
    if pos > neg and pos >= neu:
        return "support"
    if neg > pos and neg >= neu:
        return "oppose"
    return "neutral"


def _top_objection_themes(run_results: Dict[str, Any]) -> List[str]:
    return [
        str(obj.get("theme")).strip().lower()
        for obj in (run_results.get("top_objections") or [])[:3]
        if isinstance(obj, dict) and obj.get("theme")
    ]


def objection_overlap(a: List[str], b: List[str]) -> float:
    """
    Overlap fraction of top-3 objection themes (set intersection over 3, or over
    the max set size when both lists have fewer than 3 themes).
    """
    set_a = {t.strip().lower() for t in a[:3] if t and t.strip()}
    set_b = {t.strip().lower() for t in b[:3] if t and t.strip()}
    if not set_a and not set_b:
        return 1.0
    if not set_a or not set_b:
        return 0.0
    denom = min(3, max(len(set_a), len(set_b)))
    return len(set_a & set_b) / float(denom)


def compute_agreement(runs: List[Dict[str, Any]]) -> float:
    """
    Adapter contract §3 rule 2:
    Agreement = fraction of runs sharing the modal direction AND >= 2/3 overlap
    in top-3 objection themes with the modal theme set.
    A strict tie on modal direction cannot converge (>= 0.8), returning 0.0.
    """
    if not runs:
        return 0.0

    directions = [run_direction(r) for r in runs]
    counts = Counter(directions).most_common()
    if len(counts) > 1 and counts[0][1] == counts[1][1]:
        return 0.0

    modal_dir = counts[0][0]
    modal_runs = [r for r, d in zip(runs, directions) if d == modal_dir]

    theme_freq: Counter[str] = Counter()
    for r in modal_runs:
        for theme in set(_top_objection_themes(r)):
            theme_freq[theme] += 1

    modal_themes = [
        theme for theme, _cnt in sorted(theme_freq.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    ]

    agreeing = 0
    threshold = (2.0 / 3.0) - 1e-9
    for r, d in zip(runs, directions):
        if d == modal_dir and objection_overlap(_top_objection_themes(r), modal_themes) >= threshold:
            agreeing += 1

    return agreeing / float(len(runs))


def finalize(
    simulation_id: uuid.UUID,
    outcome: str,
    agreement_score: Optional[float | Decimal],
    session: Optional[Session] = None,
) -> uuid.UUID:
    """
    Write the verdicts row skeleton (outcome, agreement_score) and transition
    project.status to 'verdict_ready' or 'no_consensus' (data-model invariant 1).
    """
    if outcome not in ("verdict", "no_consensus"):
        raise ValueError(f"Invalid verdict outcome: {outcome}")

    own_session = False
    if session is None:
        session = SessionLocal()
        own_session = True

    try:
        sim = session.get(Simulation, simulation_id)
        if not sim:
            raise ValueError(f"Simulation {simulation_id} not found")

        score_dec: Optional[Decimal] = None
        if agreement_score is not None:
            score_dec = Decimal(str(agreement_score)).quantize(
                Decimal("0.001"), rounding=ROUND_HALF_UP
            )

        confidence: Optional[str] = None
        if outcome == "verdict" and score_dec is not None:
            if score_dec >= Decimal("0.900"):
                confidence = "high"
            elif score_dec >= Decimal("0.800"):
                confidence = "medium"

        verdict = Verdict(
            project_id=sim.project_id,
            simulation_id=sim.id,
            outcome=outcome,
            agreement_score=score_dec,
            confidence=confidence,
        )
        session.add(verdict)

        project = session.get(Project, sim.project_id)
        if project:
            project.status = "verdict_ready" if outcome == "verdict" else "no_consensus"

        session.commit()
        session.refresh(verdict)
        return verdict.id
    finally:
        if own_session:
            session.close()


def _sync_status_into_db(
    session: Session,
    simulation_id: uuid.UUID,
    status_runs: List[Dict[str, Any]],
) -> None:
    existing_by_id = {
        r.id: r
        for r in session.execute(
            select(SimRun).where(SimRun.simulation_id == simulation_id)
        )
        .scalars()
        .all()
    }
    for sr in status_runs:
        rid = uuid.UUID(str(sr["run_id"]))
        row = existing_by_id.get(rid)
        if row is not None:
            row.status = sr["status"]
    session.commit()


def _store_results_into_db(
    session: Session,
    simulation_id: uuid.UUID,
    results_runs: List[Dict[str, Any]],
) -> None:
    existing_by_id = {
        r.id: r
        for r in session.execute(
            select(SimRun).where(SimRun.simulation_id == simulation_id)
        )
        .scalars()
        .all()
    }
    for rr in results_runs:
        rid = uuid.UUID(str(rr["run_id"]))
        row = existing_by_id.get(rid)
        if row is not None:
            row.results = rr
            if row.status != "done":
                row.status = "done"
    session.commit()


async def _launch_slot_runs(
    session: Session,
    sim: Simulation,
    adapter: MiroSharkAdapter,
    target_variants: List[Dict[str, Any]],
    ensemble_index: int,
) -> None:
    """
    Request a new ensemble slot from MiroShark reusing the exact handoff payload
    with ensemble_index set for the slot, and insert SimRun rows.
    """
    base_payload = copy.deepcopy(sim.request)
    base_payload["variants"] = target_variants
    base_payload["ensemble_index"] = ensemble_index

    resp = await adapter.create_simulation(base_payload)
    run_ids = resp.get("run_ids") or []
    for variant, raw_run_id in zip(target_variants, run_ids):
        run_row = SimRun(
            id=uuid.UUID(str(raw_run_id)),
            simulation_id=sim.id,
            variant_id=uuid.UUID(str(variant["variant_id"])),
            variant_label=variant["label"],
            ensemble_index=ensemble_index,
            status="running",
        )
        session.add(run_row)
    session.commit()


async def run_ensemble(
    simulation_id: uuid.UUID,
    adapter: MiroSharkAdapter,
    poll_interval: float = 2.0,
    max_duration: float = 10800.0,
) -> None:
    """
    Orchestrate the adaptive 3->7 ensemble per adapter-contract §3:
    1. Ensure initial 3 runs per variant.
    2. Poll status + mid-run budget guard; replace a failed run once, fail on 2nd failure.
    3. When active runs finish, check compute_agreement >= 0.8 across every variant.
    4. Extend one slot at a time up to 7 runs if < 0.8; else finalize verdict/no_consensus.
    """
    logger.info("Starting adaptive ensemble orchestrator for simulation %s", simulation_id)
    elapsed = 0.0
    slot_failures: Dict[tuple[str, int], int] = {}

    try:
        with SessionLocal() as session:
            sim = session.get(Simulation, simulation_id)
            if not sim:
                logger.error("Simulation %s not found", simulation_id)
                return
            variants = list(sim.request.get("variants") or [])

            # Ensure initial 3 runs per variant (slot 0 already created by POST /simulations)
            existing_runs = (
                session.execute(
                    select(SimRun).where(SimRun.simulation_id == simulation_id)
                )
                .scalars()
                .all()
            )
            existing_indices_by_var: Dict[str, set[int]] = {
                str(v["variant_id"]): set() for v in variants
            }
            for r in existing_runs:
                existing_indices_by_var.setdefault(str(r.variant_id), set()).add(r.ensemble_index)

            for slot_idx in (1, 2):
                needed_variants = [
                    v for v in variants if slot_idx not in existing_indices_by_var.get(str(v["variant_id"]), set())
                ]
                if needed_variants:
                    if await check_spend_mid_run(session, sim.project_id):
                        return
                    await _launch_slot_runs(session, sim, adapter, needed_variants, slot_idx)

        while elapsed < max_duration:
            status_payload = await adapter.get_status(str(simulation_id))
            status_runs = status_payload.get("runs") or []

            with SessionLocal() as session:
                sim = session.get(Simulation, simulation_id)
                if not sim:
                    return

                if await check_spend_mid_run(session, sim.project_id):
                    return

                _sync_status_into_db(session, simulation_id, status_runs)

                active_runs = (
                    session.execute(
                        select(SimRun).where(SimRun.simulation_id == simulation_id)
                    )
                    .scalars()
                    .all()
                )

                # Check for failed runs: allow 1 replacement per (variant_id, ensemble_index)
                failed_rows = [r for r in active_runs if r.status == "failed"]
                if failed_rows:
                    variants_by_id = {str(v["variant_id"]): v for v in (sim.request.get("variants") or [])}
                    replaced_any = False
                    for fr in failed_rows:
                        key = (str(fr.variant_id), fr.ensemble_index)
                        slot_failures[key] = slot_failures.get(key, 0) + 1
                        if slot_failures[key] >= 2:
                            err_msg = f"Simulation run {fr.id} failed twice at ensemble_index {fr.ensemble_index}"
                            logger.error(err_msg)
                            project = session.get(Project, sim.project_id)
                            if project:
                                project.status = "failed"
                                session.commit()
                            return

                        # Delete/replace the failed run slot once
                        variant_obj = variants_by_id.get(str(fr.variant_id))
                        slot_idx = fr.ensemble_index
                        session.delete(fr)
                        session.commit()
                        if variant_obj:
                            await _launch_slot_runs(session, sim, adapter, [variant_obj], slot_idx)
                        replaced_any = True

                    if replaced_any:
                        await asyncio.sleep(poll_interval)
                        elapsed += poll_interval
                        continue

                all_terminal = bool(active_runs) and all(
                    r.status in ("done", "checkpointed") for r in active_runs
                )
                if all_terminal:
                    results_payload = await adapter.get_results(str(simulation_id))
                    _store_results_into_db(session, simulation_id, results_payload.get("runs") or [])

                    # Re-read runs with results grouped by variant_id
                    done_runs = (
                        session.execute(
                            select(SimRun).where(SimRun.simulation_id == simulation_id)
                        )
                        .scalars()
                        .all()
                    )
                    runs_by_variant: Dict[str, List[Dict[str, Any]]] = {}
                    indices_by_variant: Dict[str, List[int]] = {}
                    for r in done_runs:
                        vid = str(r.variant_id)
                        indices_by_variant.setdefault(vid, []).append(r.ensemble_index)
                        if r.results:
                            runs_by_variant.setdefault(vid, []).append(r.results)

                    variants = list(sim.request.get("variants") or [])
                    agreements: Dict[str, float] = {}
                    for v in variants:
                        vid = str(v["variant_id"])
                        v_results = runs_by_variant.get(vid, [])
                        agreements[vid] = compute_agreement(v_results)

                    if agreements and all(ag >= 0.8 for ag in agreements.values()):
                        from app.services.verdict import build_verdict

                        overall = min(agreements.values())
                        finalize(simulation_id, "verdict", overall, session=session)
                        await build_verdict(session, simulation_id)
                        logger.info(
                            "Simulation %s converged with agreement %.3f",
                            simulation_id,
                            overall,
                        )
                        return

                    # Check if any non-converged variant can extend (< 7 runs)
                    extend_variants = []
                    next_index_by_var = {}
                    for v in variants:
                        vid = str(v["variant_id"])
                        count = len(indices_by_variant.get(vid, []))
                        if agreements.get(vid, 0.0) < 0.8 and count < 7:
                            extend_variants.append((v, count))
                            next_index_by_var[vid] = count

                    if extend_variants:
                        if await check_spend_mid_run(session, sim.project_id):
                            return
                        # Group by next ensemble_index (typically identical across non-converged variants)
                        by_idx: Dict[int, List[Dict[str, Any]]] = {}
                        for v, idx in extend_variants:
                            by_idx.setdefault(idx, []).append(v)
                        for idx, v_list in sorted(by_idx.items()):
                            await _launch_slot_runs(session, sim, adapter, v_list, idx)
                    else:
                        from app.services.verdict import build_verdict

                        overall = min(agreements.values()) if agreements else 0.0
                        finalize(simulation_id, "no_consensus", overall, session=session)
                        await build_verdict(session, simulation_id)
                        logger.info(
                            "Simulation %s reached 7 runs without consensus (agreement %.3f)",
                            simulation_id,
                            overall,
                        )
                        return

            await asyncio.sleep(poll_interval)
            elapsed += poll_interval

        timeout_msg = f"Simulation {simulation_id} timed out after {max_duration}s"
        logger.error(timeout_msg)
        with SessionLocal() as session:
            sim = session.get(Simulation, simulation_id)
            if sim:
                project = session.get(Project, sim.project_id)
                if project:
                    project.status = "failed"
                    session.commit()

    except Exception as exc:
        logger.error("Unhandled error in run_ensemble for %s: %s", simulation_id, exc, exc_info=True)
        try:
            with SessionLocal() as session:
                sim = session.get(Simulation, simulation_id)
                if sim:
                    project = session.get(Project, sim.project_id)
                    if project:
                        project.status = "failed"
                        session.commit()
        except Exception as inner_exc:
            logger.critical("Failed to record failed status for simulation %s: %s", simulation_id, inner_exc)
