from datetime import datetime, timezone
from decimal import Decimal
import os
import uuid
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/crowdlens")
os.environ.setdefault("LITELLM_MASTER_KEY", "test-master-key")
os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "test-internal-token-32-chars-long")
os.environ.setdefault("LITELLM_BASE_URL", "http://localhost:4000")

from app.deps import get_bettafish_adapter, get_current_user, get_db
from app.main import app
from app.models import BaselineReport, CostLedger, GroundingJob, Project, User
from app.services.citation_check import verify_report
from app.services.grounding import run_analysis
from app.services.llm import chat, record_cost


def _mock_session_with_items(existing_ids: set[str], report: BaselineReport | None = None):
    session = MagicMock()
    execute_result = MagicMock()
    execute_result.scalars.return_value.all.return_value = list(existing_ids)
    session.execute.return_value = execute_result
    session.get.return_value = report
    return session


def test_verify_report_happy_path():
    job_id = uuid.uuid4()
    report_id = uuid.uuid4()
    report = BaselineReport(id=report_id, job_id=job_id, summary={}, verified=False)
    session = _mock_session_with_items({"item-1", "item-2"}, report=report)

    summary = {
        "sentiment": {"positive": 0.5, "neutral": 0.3, "negative": 0.2},
        "themes": [
            {
                "label": "price",
                "item_ids": ["item-1"],
                "claim": "Price is high.",
                "citation_item_ids": ["item-1", "item-2"],
            }
        ],
        "key_entities": ["Phone 3"],
    }

    assert verify_report(session, job_id, summary, report_id=report_id) is True
    assert report.verified is True
    session.commit.assert_called_once()
    assert session.execute.call_count == 1


def test_verify_report_tampered_citation_false():
    job_id = uuid.uuid4()
    report_id = uuid.uuid4()
    report = BaselineReport(id=report_id, job_id=job_id, summary={}, verified=True)
    session = _mock_session_with_items({"item-1"}, report=report)

    summary = {
        "themes": [
            {
                "label": "price",
                "claim": "Price is high.",
                "citation_item_ids": ["item-1", "fake-id"],
            }
        ]
    }

    assert verify_report(session, job_id, summary, report_id=report_id) is False
    assert report.verified is False
    session.commit.assert_called_once()


def test_verify_report_empty_citations_false():
    job_id = uuid.uuid4()
    report = BaselineReport(id=uuid.uuid4(), job_id=job_id, summary={}, verified=False)
    session = _mock_session_with_items({"item-1"}, report=report)
    summary = {"themes": [{"label": "t", "claim": "Some claim", "citation_item_ids": []}]}
    assert verify_report(session, job_id, summary, report_id=report.id) is False
    assert report.verified is False


def test_verify_report_missing_claim_false():
    job_id = uuid.uuid4()
    report = BaselineReport(id=uuid.uuid4(), job_id=job_id, summary={}, verified=False)
    session = _mock_session_with_items({"item-1"}, report=report)
    summary = {"themes": [{"label": "t", "citation_item_ids": ["item-1"]}]}
    assert verify_report(session, job_id, summary, report_id=report.id) is False
    assert report.verified is False


def test_verify_report_empty_themes_vacuously_true():
    job_id = uuid.uuid4()
    report = BaselineReport(id=uuid.uuid4(), job_id=job_id, summary={}, verified=False)
    session = _mock_session_with_items(set(), report=report)
    summary = {"sentiment": {"positive": 0.34, "neutral": 0.33, "negative": 0.33}, "themes": [], "key_entities": []}
    assert verify_report(session, job_id, summary, report_id=report.id) is True
    assert report.verified is True


def test_reports_endpoint_404_422_and_200():
    report_id = uuid.uuid4()
    job_id = uuid.uuid4()
    dummy_user = User(id=uuid.uuid4(), email="dev@crowdlens.local")

    db = MagicMock()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: dummy_user

    try:
        with TestClient(app) as client:
            # 404
            db.get.return_value = None
            res = client.get(f"/api/v1/reports/baseline/{report_id}")
            assert res.status_code == 404
            assert res.json()["error"]["code"] == "NOT_FOUND"

            # running
            db.get.return_value = BaselineReport(
                id=report_id, job_id=job_id, summary={"_status": "running"}, verified=False
            )
            res = client.get(f"/api/v1/reports/baseline/{report_id}")
            assert res.status_code == 200
            assert res.json() == {"report_id": str(report_id), "status": "running"}

            # unverified -> 422 even with ?force=true
            db.get.return_value = BaselineReport(
                id=report_id,
                job_id=job_id,
                summary={"themes": [{"claim": "x", "citation_item_ids": ["fake"]}]},
                verified=False,
            )
            res = client.get(f"/api/v1/reports/baseline/{report_id}?force=true")
            assert res.status_code == 422
            assert res.json()["error"]["code"] == "INSUFFICIENT_GROUNDING"

            # failed -> 422 verbatim
            db.get.return_value = BaselineReport(
                id=report_id,
                job_id=job_id,
                summary={"_status": "failed", "error": "upstream model timeout"},
                verified=False,
            )
            res = client.get(f"/api/v1/reports/baseline/{report_id}")
            assert res.status_code == 422
            assert res.json()["error"]["code"] == "INSUFFICIENT_GROUNDING"
            assert "upstream model timeout" in res.json()["error"]["message"]

            # verified -> 200
            valid_summary = {"sentiment": {"positive": 1.0, "neutral": 0.0, "negative": 0.0}, "themes": [], "key_entities": []}
            db.get.return_value = BaselineReport(
                id=report_id, job_id=job_id, summary=valid_summary, verified=True
            )
            res = client.get(f"/api/v1/reports/baseline/{report_id}")
            assert res.status_code == 200
            assert res.json() == {
                "report_id": str(report_id),
                "status": "done",
                "verified": True,
                "summary": valid_summary,
            }
    finally:
        app.dependency_overrides.clear()


def test_costs_endpoint_groups_and_404():
    project_id = uuid.uuid4()
    dummy_user = User(id=uuid.uuid4(), email="dev@crowdlens.local")

    db = MagicMock()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: dummy_user

    try:
        with TestClient(app) as client:
            db.get.return_value = None
            res = client.get(f"/api/v1/projects/{project_id}/costs")
            assert res.status_code == 404
            assert res.json()["error"]["code"] == "NOT_FOUND"

            db.get.return_value = Project(
                id=project_id,
                workspace_id=uuid.uuid4(),
                name="P",
                question="Q",
                spend_cap_usd=Decimal("25.00"),
                status="grounded",
                created_at=datetime.now(timezone.utc),
            )
            query_chain = MagicMock()
            query_chain.filter.return_value = query_chain
            query_chain.group_by.return_value = query_chain
            query_chain.all.return_value = [
                ("analysis", Decimal("0.410000"), 1200, 300),
                ("grounding", Decimal("0.120000"), None, None),
            ]
            db.query.return_value = query_chain

            res = client.get(f"/api/v1/projects/{project_id}/costs")
            assert res.status_code == 200
            data = res.json()
            assert data["total"] == pytest.approx(0.53)
            assert data["by_component"]["analysis"] == pytest.approx(0.41)
            assert data["by_component"]["grounding"] == pytest.approx(0.12)
            assert data["by_component"]["simulation"] == 0.0
            assert data["cap"] == pytest.approx(25.0)
            assert data["remaining"] == pytest.approx(24.47)
    finally:
        app.dependency_overrides.clear()


def test_post_analyze_conflicts_and_accepted():
    job_id = uuid.uuid4()
    report_id = uuid.uuid4()
    dummy_user = User(id=uuid.uuid4(), email="dev@crowdlens.local")

    db = MagicMock()
    adapter = MagicMock()

    async def fake_start_analyze(jid: str):
        return {"report_id": str(report_id), "status": "running"}

    adapter.start_analyze = fake_start_analyze

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: dummy_user
    app.dependency_overrides[get_bettafish_adapter] = lambda: adapter

    try:
        with TestClient(app) as client:
            # Job not done -> 409
            db.get.return_value = GroundingJob(
                id=job_id, project_id=uuid.uuid4(), request={}, status="running"
            )
            res = client.post(f"/api/v1/grounding/{job_id}/analyze")
            assert res.status_code == 409
            assert res.json()["error"]["code"] == "CONFLICT"

            # Job done, no running analysis -> 202
            db.get.return_value = GroundingJob(
                id=job_id, project_id=uuid.uuid4(), request={}, status="done"
            )
            db.query.return_value.filter.return_value.all.return_value = []
            with patch("app.routers.grounding.run_analysis") as mock_bg:
                res = client.post(f"/api/v1/grounding/{job_id}/analyze")
                assert res.status_code == 202
                assert res.json() == {"report_id": str(report_id)}
                mock_bg.assert_called_once()
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
@respx.mock
async def test_llm_chat_extracts_header_cost_and_records():
    route = respx.post("http://localhost:4000/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            headers={"x-litellm-response-cost": "0.0025"},
            json={
                "model": "report-model",
                "choices": [{"message": {"content": "Analysis complete"}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )
    )

    result = await chat("report-model", [{"role": "user", "content": "Summarize"}])
    assert route.called
    assert result.content == "Analysis complete"
    assert result.usage["tokens_in"] == 100
    assert result.usage["tokens_out"] == 50
    assert result.usage["cost_usd"] == pytest.approx(0.0025)

    session = MagicMock()
    row = record_cost(session, uuid.uuid4(), "analysis", "report-model", result.usage)
    assert isinstance(row, CostLedger)
    assert row.cost_usd == Decimal("0.0025")
    session.add.assert_called_once_with(row)
    session.commit.assert_called_once()


@pytest.mark.asyncio
async def test_run_analysis_records_summary_verification_and_cost():
    job_id = uuid.uuid4()
    report_id = uuid.uuid4()
    project_id = uuid.uuid4()

    report = BaselineReport(id=report_id, job_id=job_id, summary={"_status": "running"}, verified=False)
    job = GroundingJob(id=job_id, project_id=project_id, request={}, status="done")

    mock_session = MagicMock()
    mock_session.__enter__ = MagicMock(return_value=mock_session)
    mock_session.__exit__ = MagicMock(return_value=False)

    def fake_get(model_cls, obj_id):
        if model_cls is BaselineReport:
            return report
        if model_cls is GroundingJob:
            return job
        return None

    mock_session.get.side_effect = fake_get
    mock_session.execute.return_value.scalars.return_value.all.return_value = ["item-1"]

    adapter = MagicMock()

    async def fake_get_analysis(rid: str):
        return {
            "report_id": rid,
            "status": "done",
            "summary": {
                "sentiment": {"positive": 0.6, "neutral": 0.2, "negative": 0.2},
                "themes": [
                    {
                        "label": "design",
                        "item_ids": ["item-1"],
                        "claim": "Users like the design.",
                        "citation_item_ids": ["item-1"],
                    }
                ],
                "key_entities": ["Glyph"],
            },
            "usage": {"prompt_tokens": 500, "completion_tokens": 120, "cost_usd": 0.042},
        }

    adapter.get_analysis = fake_get_analysis

    with patch("app.services.grounding.SessionLocal", return_value=mock_session):
        await run_analysis(job_id, report_id, adapter, poll_interval=0.001)

    assert report.verified is True
    assert report.summary["themes"][0]["label"] == "design"
    # CostLedger row should have been added
    added_objs = [call.args[0] for call in mock_session.add.call_args_list]
    assert any(isinstance(o, CostLedger) and o.component == "analysis" for o in added_objs)
