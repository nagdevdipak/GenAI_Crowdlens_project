import copy
import uuid
from typing import Any, Dict, List
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from adapters._envelope import AdapterError
from adapters.miroshark import HandoffValidationError, MiroSharkAdapter, validate_handoff
from app.deps import get_current_user, get_db, get_miroshark_adapter
from app.models import (
    BaselineReport,
    GroundingJob,
    PersonaPanel,
    Project,
    SimRun,
    Simulation,
    User,
    Verdict,
)
from app.services.budget import (
    BudgetExceededError,
    _project_spend,
    estimate_simulation_cost,
    preflight,
)
from app.services.ensemble import compute_agreement, run_ensemble
from app.services.handoff import (
    InsufficientGroundingError,
    SeedVerificationError,
    build_handoff,
)

router = APIRouter(prefix="/api/v1", tags=["simulations"])


class VariantInput(BaseModel):
    label: str
    seed_patch_md: str


class SimulationLaunchRequest(BaseModel):
    variants: List[VariantInput]


class AskAgentRequest(BaseModel):
    run_id: uuid.UUID
    agent_id: str
    question: str


def _map_adapter_error(exc: AdapterError) -> HTTPException:
    if exc.code == "INVALID_INPUT":
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": exc.message}},
        )
    if exc.code == "NOT_FOUND":
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": exc.message}},
        )
    if exc.code == "INSUFFICIENT_GROUNDING":
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": {"code": "INSUFFICIENT_GROUNDING", "message": exc.message}},
        )
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail={"error": {"code": "INTERNAL", "message": exc.message}},
    )


@router.post("/projects/{id}/simulations", status_code=status.HTTP_202_ACCEPTED)
async def launch_simulation(
    id: uuid.UUID,
    payload: SimulationLaunchRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    adapter: MiroSharkAdapter = Depends(get_miroshark_adapter),
):
    project = db.get(Project, id)
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": f"Project {id} not found"}},
        )

    if not payload.variants or len(payload.variants) > 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": {
                    "code": "VALIDATION",
                    "message": "variants must contain 1 to 3 entries",
                }
            },
        )

    seen_labels: set[str] = set()
    variant_dicts: List[Dict[str, str]] = []
    for v in payload.variants:
        label = (v.label or "").strip()
        patch = (v.seed_patch_md or "").strip()
        if not label or not patch:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "error": {
                        "code": "VALIDATION",
                        "message": "variant label and seed_patch_md must be non-empty",
                    }
                },
            )
        if len(label) > 120:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "error": {
                        "code": "VALIDATION",
                        "message": "variant label must be <= 120 chars",
                    }
                },
            )
        if label in seen_labels:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "error": {
                        "code": "VALIDATION",
                        "message": f"duplicate variant label: {label}",
                    }
                },
            )
        seen_labels.add(label)
        variant_dicts.append(
            {
                "variant_id": str(uuid.uuid4()),
                "label": label,
                "seed_patch_md": patch,
            }
        )

    if project.status == "simulating":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": {
                    "code": "CONFLICT",
                    "message": "another simulation is already running for this project",
                }
            },
        )

    # Pre-flight (1) data-model invariant 2: verified baseline report for latest grounding job
    latest_job = (
        db.execute(
            select(GroundingJob)
            .where(GroundingJob.project_id == id)
            .order_by(GroundingJob.created_at.desc())
        )
        .scalars()
        .first()
    )
    verified_report = None
    if latest_job and latest_job.status == "done":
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
    if not verified_report:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": {
                    "code": "INSUFFICIENT_GROUNDING",
                    "message": "simulation requires a citation-verified baseline report",
                }
            },
        )

    # Pre-flight (2) data-model invariant 3: budget check before LLM/adapter calls
    estimate = estimate_simulation_cost(
        {"agent_count": 120, "rounds": 18},
        variant_count=len(variant_dicts),
        ensemble_runs=3,
    )
    try:
        preflight(db, id, estimate)
    except BudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={"error": {"code": "BUDGET_EXCEEDED", "message": exc.message}},
        ) from exc

    # Pre-flight (3) build and validate handoff payload
    try:
        handoff_payload = await build_handoff(db, id, variant_dicts)
    except (InsufficientGroundingError, SeedVerificationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": {"code": "INSUFFICIENT_GROUNDING", "message": str(exc)}},
        ) from exc
    except HandoffValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": str(exc)}},
        ) from exc

    # Pin latest human-edited/generated PersonaPanel if present; otherwise persist derived panel
    panel_row = (
        db.execute(
            select(PersonaPanel)
            .where(PersonaPanel.project_id == id)
            .order_by(PersonaPanel.version.desc())
        )
        .scalars()
        .first()
    )
    if panel_row is not None:
        handoff_payload["persona_panel"] = panel_row.panel
        try:
            validate_handoff(handoff_payload)
        except HandoffValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"error": {"code": "VALIDATION", "message": str(exc)}},
            ) from exc
    else:
        panel_row = PersonaPanel(
            project_id=id,
            version=1,
            panel=handoff_payload["persona_panel"],
            edited_by=None,
        )
        db.add(panel_row)
        db.flush()

    slot0_payload = copy.deepcopy(handoff_payload)
    slot0_payload["ensemble_index"] = 0

    try:
        adapter_resp = await adapter.create_simulation(slot0_payload)
    except HandoffValidationError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": str(exc)}},
        ) from exc
    except AdapterError as exc:
        db.rollback()
        raise _map_adapter_error(exc) from exc

    sim_id = uuid.UUID(str(handoff_payload["simulation_id"]))
    sim = Simulation(
        id=sim_id,
        project_id=id,
        panel_id=panel_row.id,
        request=handoff_payload,
    )
    db.add(sim)
    project.status = "simulating"

    run_ids = adapter_resp.get("run_ids") or []
    for variant, raw_run_id in zip(handoff_payload["variants"], run_ids):
        db.add(
            SimRun(
                id=uuid.UUID(str(raw_run_id)),
                simulation_id=sim_id,
                variant_id=uuid.UUID(str(variant["variant_id"])),
                variant_label=variant["label"],
                ensemble_index=0,
                status="running",
            )
        )

    db.commit()
    background_tasks.add_task(run_ensemble, sim_id, adapter)
    return {"simulation_id": str(sim_id)}


@router.get("/simulations/{sid}", status_code=status.HTTP_200_OK)
async def get_simulation_status(
    sid: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    adapter: MiroSharkAdapter = Depends(get_miroshark_adapter),
):
    sim = db.get(Simulation, sid)
    if not sim:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": f"Simulation {sid} not found"}},
        )

    project = db.get(Project, sim.project_id)
    verdict = (
        db.execute(
            select(Verdict)
            .where(Verdict.simulation_id == sid)
            .order_by(Verdict.created_at.desc())
        )
        .scalars()
        .first()
    )
    run_rows = (
        db.execute(
            select(SimRun)
            .where(SimRun.simulation_id == sid)
            .order_by(SimRun.ensemble_index.asc(), SimRun.created_at.asc())
        )
        .scalars()
        .all()
    )

    live_by_run: Dict[str, Dict[str, Any]] = {}
    if project and project.status == "simulating":
        try:
            adapter_status = await adapter.get_status(str(sid))
            for sr in adapter_status.get("runs") or []:
                live_by_run[str(sr.get("run_id"))] = sr
        except AdapterError:
            pass

    configured_rounds = int((sim.request.get("config") or {}).get("rounds") or 18)
    runs_out: List[Dict[str, Any]] = []
    for row in run_rows:
        live = live_by_run.get(str(row.id))
        run_status = live.get("status") if live else row.status
        total_rounds = int(live.get("total_rounds")) if live and live.get("total_rounds") is not None else configured_rounds
        if live and live.get("current_round") is not None:
            current_round = int(live["current_round"])
        else:
            current_round = total_rounds if run_status == "done" else 0
        early_stopped = bool(live.get("early_stopped", False)) if live else False
        runs_out.append(
            {
                "run_id": str(row.id),
                "variant_id": str(row.variant_id),
                "variant_label": row.variant_label,
                "ensemble_index": row.ensemble_index,
                "status": run_status,
                "current_round": current_round,
                "total_rounds": total_rounds,
                "early_stopped": early_stopped,
            }
        )

    if verdict is not None:
        sim_status = "done"
    elif project and project.status in ("halted_budget", "failed"):
        sim_status = project.status
    else:
        sim_status = "running"

    cost_to_date = float(_project_spend(db, sim.project_id))
    return {
        "simulation_id": str(sim.id),
        "project_id": str(sim.project_id),
        "status": sim_status,
        "cost_to_date": cost_to_date,
        "runs": runs_out,
    }


@router.get("/simulations/{sid}/results", status_code=status.HTTP_200_OK)
def get_simulation_results(
    sid: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    sim = db.get(Simulation, sid)
    if not sim:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": f"Simulation {sid} not found"}},
        )

    verdict = (
        db.execute(
            select(Verdict)
            .where(Verdict.simulation_id == sid)
            .order_by(Verdict.created_at.desc())
        )
        .scalars()
        .first()
    )
    run_rows = (
        db.execute(
            select(SimRun)
            .where(SimRun.simulation_id == sid)
            .order_by(SimRun.ensemble_index.asc(), SimRun.created_at.asc())
        )
        .scalars()
        .all()
    )

    if verdict is None:
        done_count = sum(1 for r in run_rows if r.status in ("done", "checkpointed"))
        total_count = len(run_rows)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": {
                    "code": "CONFLICT",
                    "message": f"ensemble incomplete: {done_count} of {total_count} active runs done",
                }
            },
        )

    runs_by_variant: Dict[str, List[SimRun]] = {}
    for row in run_rows:
        runs_by_variant.setdefault(str(row.variant_id), []).append(row)

    variants_out: List[Dict[str, Any]] = []
    for variant in sim.request.get("variants") or []:
        vid = str(variant["variant_id"])
        v_rows = runs_by_variant.get(vid, [])
        v_results = [r.results for r in v_rows if isinstance(r.results, dict)]
        agreement = round(compute_agreement(v_results), 3) if v_results else 0.0
        variants_out.append(
            {
                "variant_id": vid,
                "label": variant["label"],
                "ensemble_runs": len(v_rows),
                "agreement": agreement,
                "converged": agreement >= 0.8,
                "runs": [
                    {
                        "run_id": str(r.id),
                        "final_sentiment": (r.results or {}).get("final_sentiment"),
                        "stance_by_archetype": (r.results or {}).get("stance_by_archetype"),
                        "top_objections": (r.results or {}).get("top_objections"),
                        "narratives": (r.results or {}).get("narratives"),
                    }
                    for r in v_rows
                ],
            }
        )

    return {
        "simulation_id": str(sim.id),
        "variants": variants_out,
    }


@router.post("/simulations/{sid}/ask", status_code=status.HTTP_200_OK)
async def ask_simulation_agent(
    sid: uuid.UUID,
    payload: AskAgentRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    adapter: MiroSharkAdapter = Depends(get_miroshark_adapter),
):
    if not payload.question or not payload.question.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": "question must not be blank"}},
        )
    if not payload.agent_id or not payload.agent_id.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "VALIDATION", "message": "agent_id is required"}},
        )

    sim = db.get(Simulation, sid)
    if not sim:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "NOT_FOUND", "message": f"Simulation {sid} not found"}},
        )

    run = db.get(SimRun, payload.run_id)
    if not run or run.simulation_id != sid:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": {
                    "code": "NOT_FOUND",
                    "message": f"Run {payload.run_id} not found in simulation {sid}",
                }
            },
        )

    try:
        resp = await adapter.ask(
            simulation_id=str(sid),
            run_id=str(payload.run_id),
            agent_id=payload.agent_id.strip(),
            question=payload.question.strip(),
        )
    except AdapterError as exc:
        raise _map_adapter_error(exc) from exc

    if resp.get("simulated") is not True:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "error": {
                    "code": "INTERNAL",
                    "message": "Adapter ask response missing simulated=true provenance flag",
                }
            },
        )

    return resp
