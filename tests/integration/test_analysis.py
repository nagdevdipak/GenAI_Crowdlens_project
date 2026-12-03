import os
import uuid
import pytest
from decimal import Decimal
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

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
from app.deps import get_bettafish_adapter
from app.main import app
from app.models import BaselineReport, CollectedItem, CostLedger, GroundingJob, Project, Workspace
from app.services.citation_check import verify_report
from app.services.grounding import run_analysis, upsert_items


class MockAnalyzeAdapter:
    def __init__(self, report_id=None, summary=None, fail=False, usage=None):
        self.report_id = report_id or str(uuid.uuid4())
        self.summary = summary
        self.fail = fail
        self.usage = usage

    async def start_analyze(self, job_id: str) -> dict:
        return {"report_id": self.report_id, "status": "running"}

    async def get_analysis(self, report_id: str) -> dict:
        if self.fail:
            return {
                "report_id": report_id,
                "status": "failed",
                "summary": None,
                "error": {"code": "UPSTREAM_FAILURE", "message": "analysis failed upstream"},
            }
        payload = {
            "report_id": report_id,
            "status": "done",
            "summary": self.summary,
        }
        if self.usage is not None:
            payload["usage"] = self.usage
        return payload


@pytest.fixture
def test_project(check_db):
    with SessionLocal() as session:
        ws = Workspace(name="Analysis Test Workspace")
        session.add(ws)
        session.flush()

        proj = Project(
            workspace_id=ws.id,
            name="Analysis Test Project",
            question="Should we launch at ₹34,999?",
            spend_cap_usd=Decimal("25.00"),
            status="grounded",
        )
        session.add(proj)
        session.commit()
        session.refresh(proj)
        proj_id = proj.id
        ws_id = ws.id

    yield proj_id

    with SessionLocal() as session:
        # Clean baseline_reports before project cascade since baseline_reports.job_id has no ON DELETE CASCADE
        job_ids = [
            j.id
            for j in session.query(GroundingJob).filter(GroundingJob.project_id == proj_id).all()
        ]
        if job_ids:
            session.query(BaselineReport).filter(BaselineReport.job_id.in_(job_ids)).delete(
                synchronize_session=False
            )
            session.commit()
        p = session.get(Project, proj_id)
        if p:
            session.delete(p)
            session.commit()
        ws = session.get(Workspace, ws_id)
        if ws:
            session.delete(ws)
            session.commit()


def _seed_job_with_items(project_id: uuid.UUID, item_ids: list[str]) -> uuid.UUID:
    job_id = uuid.uuid4()
    with SessionLocal() as session:
        job = GroundingJob(
            id=job_id,
            project_id=project_id,
            request={"topic": "Test"},
            status="done",
        )
        session.add(job)
        session.flush()
        upsert_items(
            session,
            job_id,
            [
                {
                    "item_id": iid,
                    "source": "reddit",
                    "url": f"https://reddit.com/r/test/comments/{iid}",
                    "published_at": "2026-08-11T14:23:07Z",
                    "text": f"Sample evidence for {iid}",
                }
                for iid in item_ids
            ],
        )
    return job_id


def test_analyze_happy_path_verified_true(check_db, test_project):
    job_id = _seed_job_with_items(test_project, ["item-valid-1", "item-valid-2"])
    report_uuid = uuid.uuid4()
    summary = {
        "sentiment": {"positive": 0.4, "neutral": 0.3, "negative": 0.3},
        "themes": [
            {
                "label": "price concerns",
                "item_ids": ["item-valid-1", "item-valid-2"],
                "claim": "Users say the price is too high.",
                "citation_item_ids": ["item-valid-1"],
            }
        ],
        "key_entities": ["Phone 3"],
    }
    adapter = MockAnalyzeAdapter(
        report_id=str(report_uuid),
        summary=summary,
        usage={"tokens_in": 1200, "tokens_out": 300, "cost_usd": 0.41},
    )

    app.dependency_overrides[get_bettafish_adapter] = lambda: adapter
    try:
        with TestClient(app) as client:
            res = client.post(f"/api/v1/grounding/{job_id}/analyze")
            assert res.status_code == 202
            assert res.json()["report_id"] == str(report_uuid)

            report_res = client.get(f"/api/v1/reports/baseline/{report_uuid}")
            assert report_res.status_code == 200
            body = report_res.json()
            assert body["status"] == "done"
            assert body["verified"] is True
            assert body["summary"] == summary
    finally:
        app.dependency_overrides.clear()


def test_tampered_citation_sets_verified_false(check_db, test_project):
    job_id = _seed_job_with_items(test_project, ["item-real-1"])
    report_id = uuid.uuid4()
    summary = {
        "sentiment": {"positive": 0.5, "neutral": 0.2, "negative": 0.3},
        "themes": [
            {
                "label": "tampered",
                "item_ids": ["item-real-1"],
                "claim": "Claim citing a nonexistent item.",
                "citation_item_ids": ["nonexistent-item-id"],
            }
        ],
        "key_entities": [],
    }
    with SessionLocal() as session:
        session.add(BaselineReport(id=report_id, job_id=job_id, summary=summary, verified=False))
        session.commit()
        verified = verify_report(session, job_id, summary, report_id=report_id)
        assert verified is False

    with TestClient(app) as client:
        res = client.get(f"/api/v1/reports/baseline/{report_id}")
        assert res.status_code == 422
        assert res.json()["error"]["code"] == "INSUFFICIENT_GROUNDING"


def test_claim_with_empty_citation_list_fails(check_db, test_project):
    job_id = _seed_job_with_items(test_project, ["item-empty-test-1"])
    report_id = uuid.uuid4()
    summary = {
        "sentiment": {"positive": 0.5, "neutral": 0.5, "negative": 0.0},
        "themes": [
            {
                "label": "no citations",
                "item_ids": ["item-empty-test-1"],
                "claim": "Uncited claim.",
                "citation_item_ids": [],
            }
        ],
        "key_entities": [],
    }
    with SessionLocal() as session:
        session.add(BaselineReport(id=report_id, job_id=job_id, summary=summary, verified=False))
        session.commit()
        assert verify_report(session, job_id, summary, report_id=report_id) is False


def test_citation_from_other_job_fails(check_db, test_project):
    other_job_id = _seed_job_with_items(test_project, ["item-other-job-1"])
    target_job_id = _seed_job_with_items(test_project, ["item-target-job-1"])
    report_id = uuid.uuid4()
    summary = {
        "sentiment": {"positive": 0.5, "neutral": 0.5, "negative": 0.0},
        "themes": [
            {
                "label": "cross-job bleed",
                "item_ids": ["item-other-job-1"],
                "claim": "Claim citing another job's item.",
                "citation_item_ids": ["item-other-job-1"],
            }
        ],
        "key_entities": [],
    }
    with SessionLocal() as session:
        session.add(BaselineReport(id=report_id, job_id=target_job_id, summary=summary, verified=False))
        session.commit()
        assert verify_report(session, target_job_id, summary, report_id=report_id) is False


def test_theme_without_claim_fails(check_db, test_project):
    job_id = _seed_job_with_items(test_project, ["item-no-claim-1"])
    report_id = uuid.uuid4()
    summary = {
        "sentiment": {"positive": 0.5, "neutral": 0.5, "negative": 0.0},
        "themes": [
            {
                "label": "missing claim",
                "item_ids": ["item-no-claim-1"],
                "citation_item_ids": ["item-no-claim-1"],
            }
        ],
        "key_entities": [],
    }
    with SessionLocal() as session:
        session.add(BaselineReport(id=report_id, job_id=job_id, summary=summary, verified=False))
        session.commit()
        assert verify_report(session, job_id, summary, report_id=report_id) is False


def test_report_not_found_404(check_db):
    random_id = uuid.uuid4()
    with TestClient(app) as client:
        res = client.get(f"/api/v1/reports/baseline/{random_id}")
        assert res.status_code == 404
        assert res.json()["error"]["code"] == "NOT_FOUND"


def test_unverified_report_never_served_even_with_flag(check_db, test_project):
    job_id = _seed_job_with_items(test_project, ["item-unverified-1"])
    report_id = uuid.uuid4()
    summary = {
        "sentiment": {"positive": 0.5, "neutral": 0.5, "negative": 0.0},
        "themes": [
            {
                "label": "unverified",
                "item_ids": ["item-unverified-1"],
                "claim": "Claim",
                "citation_item_ids": ["missing-id"],
            }
        ],
        "key_entities": [],
    }
    with SessionLocal() as session:
        session.add(BaselineReport(id=report_id, job_id=job_id, summary=summary, verified=False))
        session.commit()

    with TestClient(app) as client:
        res = client.get(f"/api/v1/reports/baseline/{report_id}?force=true")
        assert res.status_code == 422
        assert res.json()["error"]["code"] == "INSUFFICIENT_GROUNDING"


def test_costs_endpoint_groups_by_component(check_db, test_project):
    with SessionLocal() as session:
        session.add_all(
            [
                CostLedger(
                    project_id=test_project,
                    component="analysis",
                    model_alias="report-model",
                    tokens_in=1000,
                    tokens_out=200,
                    cost_usd=Decimal("0.410000"),
                ),
                CostLedger(
                    project_id=test_project,
                    component="grounding",
                    model_alias=None,
                    tokens_in=None,
                    tokens_out=None,
                    cost_usd=Decimal("0.120000"),
                ),
            ]
        )
        session.commit()

    with TestClient(app) as client:
        res = client.get(f"/api/v1/projects/{test_project}/costs")
        assert res.status_code == 200
        body = res.json()
        assert body["by_component"]["analysis"] == pytest.approx(0.41)
        assert body["by_component"]["grounding"] == pytest.approx(0.12)
        assert body["total"] == pytest.approx(0.53)
        assert body["cap"] == pytest.approx(25.00)
        assert body["remaining"] == pytest.approx(24.47)
