import json
import os
from decimal import Decimal
from pathlib import Path
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/crowdlens"
)
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)


@pytest.fixture(scope="module")
def check_db():
    try:
        engine = create_engine(DATABASE_URL)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"Database not available at {DATABASE_URL}: {exc}")


from app.db import SessionLocal
from app.deps import get_miroshark_adapter
from app.main import app
from app.models import (
    BaselineReport,
    CostLedger,
    GroundingJob,
    PersonaPanel,
    Project,
    SimRun,
    Simulation,
    Verdict,
    Workspace,
)
from app.services.budget import preflight
from app.services.ensemble import compute_agreement, objection_overlap, run_ensemble
from app.services.grounding import upsert_items

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "grounding" / "sample_grounding.json"


class MockMiroSharkAdapter:
    """In-memory programmable MiroShark adapter for ensemble integration tests."""

    def __init__(self, script_fn=None, fail_on_indices=None):
        self.create_calls = []
        self.runs = []
        self.script_fn = script_fn
        self.fail_on_indices = set(fail_on_indices or [])
        self.slot_call_counts = {}
        self.status_polls = 0
        self.on_status_poll = None

    async def create_simulation(self, payload: dict) -> dict:
        self.create_calls.append(payload)
        ensemble_idx = payload.get("ensemble_index", 0)
        run_ids = []
        for variant in payload["variants"]:
            vid = variant["variant_id"]
            key = (vid, ensemble_idx)
            self.slot_call_counts[key] = self.slot_call_counts.get(key, 0) + 1
            rid = str(uuid.uuid4())
            run_ids.append(rid)
            self.runs.append(
                {
                    "run_id": rid,
                    "variant_id": vid,
                    "ensemble_index": ensemble_idx,
                    "attempt": self.slot_call_counts[key],
                }
            )
        return {"simulation_id": payload["simulation_id"], "run_ids": run_ids}

    async def get_status(self, simulation_id: str) -> dict:
        self.status_polls += 1
        if self.on_status_poll is not None:
            self.on_status_poll(self.status_polls)

        status_runs = []
        for r in self.runs:
            idx = r["ensemble_index"]
            failed = idx in self.fail_on_indices
            status_runs.append(
                {
                    "run_id": r["run_id"],
                    "variant_id": r["variant_id"],
                    "ensemble_index": idx,
                    "status": "failed" if failed else "done",
                    "current_round": 10 if not failed else 3,
                    "total_rounds": 18,
                    "early_stopped": not failed,
                }
            )
        return {"simulation_id": simulation_id, "runs": status_runs}

    async def get_results(self, simulation_id: str) -> dict:
        results_runs = []
        for r in self.runs:
            if r["ensemble_index"] in self.fail_on_indices:
                continue
            res = self.script_fn(r)
            results_runs.append({"run_id": r["run_id"], "variant_id": r["variant_id"], **res})
        return {"simulation_id": simulation_id, "runs": results_runs}

    async def ask(self, simulation_id: str, run_id: str, agent_id: str, question: str) -> dict:
        return {
            "answer": "Simulated reply",
            "simulated": True,
            "run_id": run_id,
            "round_context": [4, 9],
        }


def _make_run_result(direction: str, themes: list[str]) -> dict:
    if direction == "support":
        stance = [{"archetype": "Buyers", "support": 0.75, "oppose": 0.15, "neutral": 0.10}]
        sentiment = {"positive": 0.7, "neutral": 0.2, "negative": 0.1}
    elif direction == "oppose":
        stance = [{"archetype": "Buyers", "support": 0.15, "oppose": 0.75, "neutral": 0.10}]
        sentiment = {"positive": 0.1, "neutral": 0.2, "negative": 0.7}
    else:
        stance = [{"archetype": "Buyers", "support": 0.30, "oppose": 0.30, "neutral": 0.40}]
        sentiment = {"positive": 0.3, "neutral": 0.4, "negative": 0.3}
    return {
        "final_sentiment": sentiment,
        "stance_by_archetype": stance,
        "top_objections": [
            {"theme": t, "quote_refs": [f"agent_001:5:post_{i}"]}
            for i, t in enumerate(themes)
        ],
        "narratives": [{"label": "price value", "momentum": "rising"}],
    }


def _cleanup_project(session, proj_id: uuid.UUID, ws_id: uuid.UUID):
    session.query(Verdict).filter(Verdict.project_id == proj_id).delete(synchronize_session=False)
    sim_ids = [s.id for s in session.query(Simulation).filter(Simulation.project_id == proj_id).all()]
    if sim_ids:
        session.query(SimRun).filter(SimRun.simulation_id.in_(sim_ids)).delete(synchronize_session=False)
        session.query(Simulation).filter(Simulation.id.in_(sim_ids)).delete(synchronize_session=False)
    session.query(PersonaPanel).filter(PersonaPanel.project_id == proj_id).delete(synchronize_session=False)
    job_ids = [j.id for j in session.query(GroundingJob).filter(GroundingJob.project_id == proj_id).all()]
    if job_ids:
        session.query(BaselineReport).filter(BaselineReport.job_id.in_(job_ids)).delete(synchronize_session=False)
    session.commit()
    p = session.get(Project, proj_id)
    if p:
        session.delete(p)
    ws = session.get(Workspace, ws_id)
    if ws:
        session.delete(ws)
    session.commit()


@pytest.fixture
def grounded_project_factory(check_db):
    created = []
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

    def _create(spend_cap: Decimal = Decimal("25.00"), grounded: bool = True):
        with SessionLocal() as session:
            ws = Workspace(name="Ensemble Test Workspace")
            session.add(ws)
            session.flush()

            proj = Project(
                workspace_id=ws.id,
                name="Ensemble Test Project",
                question="Should we launch at ₹29,999?",
                spend_cap_usd=spend_cap,
                status="grounded" if grounded else "draft",
            )
            session.add(proj)
            session.flush()

            if grounded:
                job_id = uuid.uuid4()
                job = GroundingJob(
                    id=job_id,
                    project_id=proj.id,
                    request={"topic": proj.question},
                    status="done",
                )
                session.add(job)
                session.flush()
                upsert_items(session, job_id, fixture["items"])
                report = BaselineReport(
                    id=uuid.uuid4(),
                    job_id=job_id,
                    summary=fixture["summary"],
                    verified=True,
                )
                session.add(report)

            session.commit()
            created.append((proj.id, ws.id))
            return proj.id

    yield _create

    with SessionLocal() as session:
        for proj_id, ws_id in created:
            _cleanup_project(session, proj_id, ws_id)


def _seed_simulation(project_id: uuid.UUID, variants: list[dict], adapter: MockMiroSharkAdapter) -> uuid.UUID:
    sim_id = uuid.uuid4()
    with SessionLocal() as session:
        panel = PersonaPanel(
            project_id=project_id,
            version=1,
            panel={
                "archetypes": [
                    {
                        "name": "Buyers",
                        "proportion": 1.0,
                        "stance": "skeptical",
                        "description": "Budget buyers",
                        "language_samples": ["Too pricey"],
                        "llm_model": "swarm-model",
                    }
                ]
            },
        )
        session.add(panel)
        session.flush()
        req = {
            "simulation_id": str(sim_id),
            "reality_seed_md": "# Seed",
            "persona_panel": panel.panel,
            "variants": variants,
            "config": {
                "agent_count": 120,
                "rounds": 18,
                "early_stop_flat_rounds": 3,
                "model_alias": "swarm-model",
                "litellm_virtual_key": "test-key",
            },
        }
        sim = Simulation(id=sim_id, project_id=project_id, panel_id=panel.id, request=req)
        session.add(sim)
        project = session.get(Project, project_id)
        project.status = "simulating"
        session.commit()
    return sim_id


@pytest.mark.asyncio
async def test_three_agreeing_runs_verdict(grounded_project_factory):
    proj_id = grounded_project_factory()
    variants = [{"variant_id": str(uuid.uuid4()), "label": "Price ₹29,999", "seed_patch_md": "Lower price."}]
    adapter = MockMiroSharkAdapter(
        script_fn=lambda r: _make_run_result("support", ["camera", "battery", "price"])
    )
    sim_id = _seed_simulation(proj_id, variants, adapter)
    slot0 = {**SessionLocal().get(Simulation, sim_id).request, "ensemble_index": 0}
    resp = await adapter.create_simulation(slot0)
    with SessionLocal() as session:
        session.add(
            SimRun(
                id=uuid.UUID(resp["run_ids"][0]),
                simulation_id=sim_id,
                variant_id=uuid.UUID(variants[0]["variant_id"]),
                variant_label=variants[0]["label"],
                ensemble_index=0,
                status="running",
            )
        )
        session.commit()

    with patch("app.services.verdict.chat", new=AsyncMock(side_effect=RuntimeError("skip llm"))):
        await run_ensemble(sim_id, adapter, poll_interval=0.01, max_duration=5.0)

    with SessionLocal() as session:
        verdict = session.execute(select(Verdict).where(Verdict.simulation_id == sim_id)).scalar_one()
        project = session.get(Project, proj_id)
        assert verdict.outcome == "verdict"
        assert float(verdict.agreement_score) >= 0.8
        assert project.status == "verdict_ready"
        assert len(adapter.create_calls) == 3


@pytest.mark.asyncio
async def test_extension_to_five_runs_converges(grounded_project_factory):
    proj_id = grounded_project_factory()
    variants = [{"variant_id": str(uuid.uuid4()), "label": "Price ₹29,999", "seed_patch_md": "Lower price."}]

    def script_fn(r):
        idx = r["ensemble_index"]
        # Slots 0..1 disagree or oppose; slots 2..4 agree with slot 0 -> 4/5 = 0.8 at 5 runs
        if idx == 1:
            return _make_run_result("oppose", ["other1", "other2", "other3"])
        return _make_run_result("support", ["camera", "battery", "price"])

    adapter = MockMiroSharkAdapter(script_fn=script_fn)
    sim_id = _seed_simulation(proj_id, variants, adapter)
    # Seed 0..1? Start with slot 0 so ensemble launches 1, 2, then extends 3, 4
    slot0 = {**SessionLocal().get(Simulation, sim_id).request, "ensemble_index": 0}
    resp = await adapter.create_simulation(slot0)
    with SessionLocal() as session:
        session.add(
            SimRun(
                id=uuid.UUID(resp["run_ids"][0]),
                simulation_id=sim_id,
                variant_id=uuid.UUID(variants[0]["variant_id"]),
                variant_label=variants[0]["label"],
                ensemble_index=0,
                status="running",
            )
        )
        session.commit()

    # Wait: 3 runs -> 2 support, 1 oppose -> 2/3 = 0.667 < 0.8 -> extend slot 3 (3/4 = 0.75 < 0.8) -> extend slot 4 (4/5 = 0.8 >= 0.8)
    with patch("app.services.verdict.chat", new=AsyncMock(side_effect=RuntimeError("skip llm"))):
        await run_ensemble(sim_id, adapter, poll_interval=0.01, max_duration=5.0)

    with SessionLocal() as session:
        verdict = session.execute(select(Verdict).where(Verdict.simulation_id == sim_id)).scalar_one()
        runs = session.execute(select(SimRun).where(SimRun.simulation_id == sim_id)).scalars().all()
        assert verdict.outcome == "verdict"
        assert float(verdict.agreement_score) >= 0.8
        assert len(runs) == 5
        assert len(adapter.create_calls) == 5


@pytest.mark.asyncio
async def test_seven_runs_no_consensus(grounded_project_factory):
    proj_id = grounded_project_factory()
    variants = [{"variant_id": str(uuid.uuid4()), "label": "Price ₹29,999", "seed_patch_md": "Lower price."}]

    def script_fn(r):
        idx = r["ensemble_index"]
        direction = "support" if idx % 2 == 0 else "oppose"
        return _make_run_result(direction, [f"theme_{idx}_a", f"theme_{idx}_b", f"theme_{idx}_c"])

    adapter = MockMiroSharkAdapter(script_fn=script_fn)
    sim_id = _seed_simulation(proj_id, variants, adapter)
    slot0 = {**SessionLocal().get(Simulation, sim_id).request, "ensemble_index": 0}
    resp = await adapter.create_simulation(slot0)
    with SessionLocal() as session:
        session.add(
            SimRun(
                id=uuid.UUID(resp["run_ids"][0]),
                simulation_id=sim_id,
                variant_id=uuid.UUID(variants[0]["variant_id"]),
                variant_label=variants[0]["label"],
                ensemble_index=0,
                status="running",
            )
        )
        session.commit()

    with patch("app.services.verdict.chat", new=AsyncMock(side_effect=RuntimeError("skip llm"))):
        await run_ensemble(sim_id, adapter, poll_interval=0.01, max_duration=5.0)

    with SessionLocal() as session:
        verdict = session.execute(select(Verdict).where(Verdict.simulation_id == sim_id)).scalar_one()
        forced = session.execute(
            select(Verdict).where(Verdict.simulation_id == sim_id, Verdict.outcome == "verdict")
        ).all()
        project = session.get(Project, proj_id)
        runs = session.execute(select(SimRun).where(SimRun.simulation_id == sim_id)).scalars().all()
        assert verdict.outcome == "no_consensus"
        assert forced == []
        assert project.status == "no_consensus"
        assert len(runs) == 7


@pytest.mark.asyncio
async def test_budget_cap_mid_run_halts(grounded_project_factory):
    proj_id = grounded_project_factory(spend_cap=Decimal("5.00"))
    variants = [{"variant_id": str(uuid.uuid4()), "label": "Price ₹29,999", "seed_patch_md": "Lower price."}]
    adapter = MockMiroSharkAdapter(
        script_fn=lambda r: _make_run_result("support", ["camera", "battery", "price"])
    )

    def trip_budget(poll_num: int):
        if poll_num == 1:
            with SessionLocal() as s:
                p = s.get(Project, proj_id)
                p.spend_cap_usd = Decimal("0.50")
                s.add(
                    CostLedger(
                        project_id=proj_id,
                        component="simulation",
                        model_alias="swarm-model",
                        cost_usd=Decimal("1.00"),
                    )
                )
                s.commit()

    adapter.on_status_poll = trip_budget
    sim_id = _seed_simulation(proj_id, variants, adapter)
    slot0 = {**SessionLocal().get(Simulation, sim_id).request, "ensemble_index": 0}
    resp = await adapter.create_simulation(slot0)
    with SessionLocal() as session:
        session.add(
            SimRun(
                id=uuid.UUID(resp["run_ids"][0]),
                simulation_id=sim_id,
                variant_id=uuid.UUID(variants[0]["variant_id"]),
                variant_label=variants[0]["label"],
                ensemble_index=0,
                status="running",
            )
        )
        session.commit()

    await run_ensemble(sim_id, adapter, poll_interval=0.01, max_duration=5.0)
    calls_at_halt = len(adapter.create_calls)
    assert calls_at_halt == 3

    with SessionLocal() as session:
        project = session.get(Project, proj_id)
        assert project.status == "halted_budget"


def test_preflight_over_cap_402(grounded_project_factory):
    proj_id = grounded_project_factory(spend_cap=Decimal("0.01"))
    adapter = MockMiroSharkAdapter()
    app.dependency_overrides[get_miroshark_adapter] = lambda: adapter
    try:
        with TestClient(app) as client:
            resp = client.post(
                f"/api/v1/projects/{proj_id}/simulations",
                json={"variants": [{"label": "V1", "seed_patch_md": "Patch 1"}]},
            )
        assert resp.status_code == 402
        assert resp.json()["error"]["code"] == "BUDGET_EXCEEDED"
        assert len(adapter.create_calls) == 0
        with SessionLocal() as session:
            assert session.get(Project, proj_id).status == "halted_budget"
    finally:
        app.dependency_overrides.clear()


def test_no_verified_baseline_422(grounded_project_factory):
    proj_id = grounded_project_factory(grounded=False)
    adapter = MockMiroSharkAdapter()
    app.dependency_overrides[get_miroshark_adapter] = lambda: adapter
    try:
        with TestClient(app) as client:
            resp = client.post(
                f"/api/v1/projects/{proj_id}/simulations",
                json={"variants": [{"label": "V1", "seed_patch_md": "Patch 1"}]},
            )
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "INSUFFICIENT_GROUNDING"
        assert len(adapter.create_calls) == 0
    finally:
        app.dependency_overrides.clear()


def test_objection_overlap_two_of_three_counts():
    assert objection_overlap(["a", "b", "c"], ["a", "b", "d"]) >= (2.0 / 3.0) - 1e-9
    assert objection_overlap(["a", "b", "c"], ["a", "x", "y"]) < (2.0 / 3.0) - 1e-9
    runs = [
        _make_run_result("support", ["price", "camera", "battery"]),
        _make_run_result("support", ["price", "camera", "display"]),
        _make_run_result("support", ["price", "battery", "charging"]),
    ]
    assert compute_agreement(runs) == 1.0


@pytest.mark.asyncio
async def test_failed_run_replaced_once_then_project_failed(grounded_project_factory):
    proj_id = grounded_project_factory()
    variants = [{"variant_id": str(uuid.uuid4()), "label": "V1", "seed_patch_md": "Patch 1"}]
    adapter = MockMiroSharkAdapter(
        script_fn=lambda r: _make_run_result("support", ["a", "b", "c"]),
        fail_on_indices={1},
    )
    sim_id = _seed_simulation(proj_id, variants, adapter)
    slot0 = {**SessionLocal().get(Simulation, sim_id).request, "ensemble_index": 0}
    resp = await adapter.create_simulation(slot0)
    with SessionLocal() as session:
        session.add(
            SimRun(
                id=uuid.UUID(resp["run_ids"][0]),
                simulation_id=sim_id,
                variant_id=uuid.UUID(variants[0]["variant_id"]),
                variant_label=variants[0]["label"],
                ensemble_index=0,
                status="running",
            )
        )
        session.commit()

    await run_ensemble(sim_id, adapter, poll_interval=0.01, max_duration=5.0)
    with SessionLocal() as session:
        assert session.get(Project, proj_id).status == "failed"
        assert adapter.slot_call_counts[(variants[0]["variant_id"], 1)] == 2


def test_results_409_until_ensemble_complete(grounded_project_factory):
    proj_id = grounded_project_factory()
    variants = [{"variant_id": str(uuid.uuid4()), "label": "V1", "seed_patch_md": "Patch 1"}]
    adapter = MockMiroSharkAdapter()
    sim_id = _seed_simulation(proj_id, variants, adapter)
    with TestClient(app) as client:
        resp = client.get(f"/api/v1/simulations/{sim_id}/results")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "CONFLICT"
