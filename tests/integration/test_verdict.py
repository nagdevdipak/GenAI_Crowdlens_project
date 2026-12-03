from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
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
from app.main import app
from app.models import (
    BaselineReport,
    CollectedItem,
    CostLedger,
    GroundingJob,
    PersonaPanel,
    Project,
    SimRun,
    Simulation,
    Verdict,
    Workspace,
)
from app.services.grounding import upsert_items
from app.services.llm import ChatResult
from app.services.verdict import (
    build_verdict,
    confidence_from_agreement,
    rank_variants,
    strip_unreferenced_paragraphs,
)

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "grounding" / "sample_grounding.json"


def _cleanup(session, proj_id: uuid.UUID, ws_id: uuid.UUID):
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
def verdict_project(check_db):
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    with SessionLocal() as session:
        ws = Workspace(name="Verdict Test Workspace")
        session.add(ws)
        session.flush()

        proj = Project(
            workspace_id=ws.id,
            name="Verdict Test Project",
            question="Should we launch at ₹29,999?",
            spend_cap_usd=Decimal("25.00"),
            status="simulating",
        )
        session.add(proj)
        session.flush()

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
        panel = PersonaPanel(
            project_id=proj.id,
            version=1,
            panel={
                "archetypes": [
                    {
                        "name": "Buyers",
                        "proportion": 1.0,
                        "stance": "skeptical",
                        "description": "Budget buyers",
                        "language_samples": ["Too expensive"],
                        "llm_model": "swarm-model",
                    }
                ]
            },
        )
        session.add(panel)
        session.commit()
        proj_id = proj.id
        ws_id = ws.id
        panel_id = panel.id

    yield proj_id, panel_id, fixture

    with SessionLocal() as session:
        _cleanup(session, proj_id, ws_id)


def test_markdown_zero_unreferenced_paragraphs():
    fields = {
        "outcome": "verdict",
        "agreement_score": 0.917,
        "confidence": "high",
        "ranked_variants": [
            {"variant_id": "v1", "label": "Price ₹29,999", "direction": "support", "support": 0.72}
        ],
        "objections": [
            {
                "theme": "price concerns",
                "quotes": [{"text": "Too expensive", "origin": "real", "ref": "item_1"}],
            }
        ],
        "risk_flags": [],
    }
    raw_md = (
        "# Verdict: Price ₹29,999 (high confidence)\n\n"
        "The market is worth $5B across global smartphones.\n\n"
        "Key objection remains price concerns [item_1]."
    )
    cleaned = strip_unreferenced_paragraphs(raw_md, fields)
    assert "worth $5B" not in cleaned
    assert "Price ₹29,999" in cleaned
    assert "price concerns" in cleaned


def test_confidence_mapping():
    assert confidence_from_agreement(Decimal("0.92")) == "high"
    assert confidence_from_agreement(Decimal("0.83")) == "medium"
    with pytest.raises(ValueError):
        confidence_from_agreement(Decimal("0.79"))


def test_ranked_variants_directions_only_from_runs():
    vid_a = str(uuid.uuid4())
    vid_b = str(uuid.uuid4())
    runs = [
        {"variant_id": vid_a, "variant_label": "Variant A", "final_sentiment": {"positive": 0.8, "neutral": 0.1, "negative": 0.1}},
        {"variant_id": vid_b, "variant_label": "Variant B", "final_sentiment": {"positive": 0.1, "neutral": 0.1, "negative": 0.8}},
    ]
    ranked = rank_variants(
        runs,
        variants_meta=[
            {"variant_id": vid_b, "label": "Variant B"},
            {"variant_id": vid_a, "label": "Variant A"},
        ],
    )
    assert [r["label"] for r in ranked] == ["Variant A", "Variant B"]
    assert ranked[1]["direction"] == "oppose"
    assert ranked[0]["support"] is None
    assert ranked[1]["support"] is None
    assert set(ranked[0].keys()) == {"variant_id", "label", "direction", "support"}


@pytest.mark.asyncio
async def test_objections_origin_tags(verdict_project):
    proj_id, panel_id, fixture = verdict_project
    var_id = uuid.uuid4()
    sim_id = uuid.uuid4()
    run_id = uuid.uuid4()

    with SessionLocal() as session:
        sim = Simulation(
            id=sim_id,
            project_id=proj_id,
            panel_id=panel_id,
            request={"variants": [{"variant_id": str(var_id), "label": "Price ₹29,999"}]},
        )
        session.add(sim)
        session.flush()
        session.add(
            SimRun(
                id=run_id,
                simulation_id=sim_id,
                variant_id=var_id,
                variant_label="Price ₹29,999",
                ensemble_index=0,
                status="done",
                results={
                    "final_sentiment": {"positive": 0.7, "neutral": 0.2, "negative": 0.1},
                    "top_objections": [
                        {"theme": "price concerns", "quote_refs": ["agent_012:7:post_88"]}
                    ],
                },
            )
        )
        session.add(
            Verdict(
                project_id=proj_id,
                simulation_id=sim_id,
                outcome="verdict",
                agreement_score=Decimal("0.917"),
                confidence="high",
            )
        )
        session.commit()

    fake_chat = AsyncMock(
        return_value=ChatResult(
            content="# Verdict: Price ₹29,999\n\nConfidence high with price concerns.",
            usage={"prompt_tokens": 50, "completion_tokens": 20, "cost_usd": "0.002"},
            model="report-model",
        )
    )
    with patch("app.services.verdict.chat", new=fake_chat), SessionLocal() as session:
        verdict = await build_verdict(session, sim_id)
        item_ids = {it["item_id"] for it in fixture["items"]}
        all_quotes = [q for obj in verdict.objections for q in obj["quotes"]]
        real_quotes = [q for q in all_quotes if q["origin"] == "real"]
        sim_quotes = [q for q in all_quotes if q["origin"] == "sim"]
        assert real_quotes and all(q["ref"] in item_ids for q in real_quotes)
        assert sim_quotes and all(str(run_id) in q["ref"] for q in sim_quotes)


@pytest.mark.asyncio
async def test_no_consensus_markdown_has_no_ranked_data(verdict_project):
    proj_id, panel_id, _ = verdict_project
    var_id = uuid.uuid4()
    sim_id = uuid.uuid4()

    with SessionLocal() as session:
        session.add(
            Simulation(
                id=sim_id,
                project_id=proj_id,
                panel_id=panel_id,
                request={"variants": [{"variant_id": str(var_id), "label": "Price ₹29,999"}]},
            )
        )
        session.flush()
        session.add(
            SimRun(
                id=uuid.uuid4(),
                simulation_id=sim_id,
                variant_id=var_id,
                variant_label="Price ₹29,999",
                ensemble_index=0,
                status="done",
                results={"final_sentiment": {"positive": 0.5, "neutral": 0.3, "negative": 0.2}},
            )
        )
        session.add(
            Verdict(
                project_id=proj_id,
                simulation_id=sim_id,
                outcome="no_consensus",
                agreement_score=Decimal("0.571"),
                confidence=None,
            )
        )
        session.commit()

    fake_chat = AsyncMock(
        return_value=ChatResult(
            content="# No consensus\n\nEnsemble reached 7 runs without convergence (agreement 0.571).",
            usage={"prompt_tokens": 40, "completion_tokens": 15, "cost_usd": "0.001"},
            model="report-model",
        )
    )
    with patch("app.services.verdict.chat", new=fake_chat), SessionLocal() as session:
        verdict = await build_verdict(session, sim_id)
        assert verdict.outcome == "no_consensus"
        assert verdict.ranked_variants is None
        assert verdict.confidence is None
        assert "no consensus" in verdict.report_markdown.lower()


def test_get_verdict_serves_latest(verdict_project):
    proj_id, panel_id, _ = verdict_project
    sim_1 = uuid.uuid4()
    sim_2 = uuid.uuid4()
    now = datetime.now(timezone.utc)

    with SessionLocal() as session:
        session.add(Simulation(id=sim_1, project_id=proj_id, panel_id=panel_id, request={"variants": []}))
        session.add(Simulation(id=sim_2, project_id=proj_id, panel_id=panel_id, request={"variants": []}))
        session.flush()
        session.add(
            Verdict(
                project_id=proj_id,
                simulation_id=sim_1,
                outcome="verdict",
                agreement_score=Decimal("0.833"),
                confidence="medium",
                report_markdown="# Older",
                created_at=now - timedelta(minutes=5),
            )
        )
        session.add(
            Verdict(
                project_id=proj_id,
                simulation_id=sim_2,
                outcome="verdict",
                agreement_score=Decimal("0.933"),
                confidence="high",
                report_markdown="# Newer",
                created_at=now,
            )
        )
        session.commit()

    with TestClient(app) as client:
        resp = client.get(f"/api/v1/projects/{proj_id}/verdict")
    assert resp.status_code == 200
    body = resp.json()
    assert body["simulation_id"] == str(sim_2)
    assert body["confidence"] == "high"
    assert body["report_markdown"] == "# Newer"


def test_get_verdict_404_before_any_simulation(verdict_project):
    proj_id, _, _ = verdict_project
    with TestClient(app) as client:
        resp = client.get(f"/api/v1/projects/{proj_id}/verdict")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_verdict_cost_logged(verdict_project):
    proj_id, panel_id, _ = verdict_project
    var_id = uuid.uuid4()
    sim_id = uuid.uuid4()

    with SessionLocal() as session:
        session.add(
            Simulation(
                id=sim_id,
                project_id=proj_id,
                panel_id=panel_id,
                request={"variants": [{"variant_id": str(var_id), "label": "Price ₹29,999"}]},
            )
        )
        session.flush()
        session.add(
            SimRun(
                id=uuid.uuid4(),
                simulation_id=sim_id,
                variant_id=var_id,
                variant_label="Price ₹29,999",
                ensemble_index=0,
                status="done",
                results={"final_sentiment": {"positive": 0.7, "neutral": 0.2, "negative": 0.1}},
            )
        )
        session.add(
            Verdict(
                project_id=proj_id,
                simulation_id=sim_id,
                outcome="verdict",
                agreement_score=Decimal("0.900"),
                confidence="high",
            )
        )
        session.commit()

    fake_chat = AsyncMock(
        return_value=ChatResult(
            content="# Verdict: Price ₹29,999\n\nHigh confidence verdict.",
            usage={"prompt_tokens": 100, "completion_tokens": 40, "cost_usd": "0.0042"},
            model="report-model",
        )
    )
    with patch("app.services.verdict.chat", new=fake_chat), SessionLocal() as session:
        await build_verdict(session, sim_id)
        rows = (
            session.execute(
                select(CostLedger).where(
                    CostLedger.project_id == proj_id,
                    CostLedger.component == "verdict",
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1
        assert float(rows[0].cost_usd) == pytest.approx(0.0042)
