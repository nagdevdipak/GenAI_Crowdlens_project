from datetime import datetime, timezone
from decimal import Decimal
import os
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/crowdlens")
os.environ.setdefault("LITELLM_MASTER_KEY", "test-master-key")
os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "test-internal-token-32-chars-long")
os.environ.setdefault("LITELLM_BASE_URL", "http://localhost:4000")

from app.deps import get_current_user, get_db
from app.main import app
from app.models import CostLedger, Project, User, Verdict
from app.services.llm import ChatResult
from app.services.verdict import (
    collect_objections,
    confidence_from_agreement,
    draft_markdown,
    rank_variants,
    strip_unreferenced_paragraphs,
)


def test_confidence_from_agreement_boundaries():
    assert confidence_from_agreement(Decimal("0.90")) == "high"
    assert confidence_from_agreement(Decimal("0.95")) == "high"
    assert confidence_from_agreement(Decimal("0.80")) == "medium"
    assert confidence_from_agreement(Decimal("0.899")) == "medium"
    with pytest.raises(ValueError):
        confidence_from_agreement(Decimal("0.799"))


def test_rank_variants_no_invented_magnitudes():
    va = str(uuid.uuid4())
    vb = str(uuid.uuid4())
    runs = [
        {"variant_id": vb, "final_sentiment": {"positive": 0.1, "neutral": 0.1, "negative": 0.8}},
        {"variant_id": va, "final_sentiment": {"positive": 0.8, "neutral": 0.1, "negative": 0.1}},
    ]
    ranked = rank_variants(
        runs,
        variants_meta=[
            {"variant_id": vb, "label": "Variant B"},
            {"variant_id": va, "label": "Variant A"},
        ],
    )
    assert [r["label"] for r in ranked] == ["Variant A", "Variant B"]
    assert ranked[0]["direction"] == "support"
    assert ranked[1]["direction"] == "oppose"
    assert ranked[0]["support"] is None
    assert ranked[1]["support"] is None


def test_collect_objections_merges_real_and_sim_preserving_real():
    run_id = str(uuid.uuid4())
    runs = [
        {
            "run_id": run_id,
            "top_objections": [
                {"theme": "price concerns", "quote_refs": ["agent_007:4:post_12"]},
            ],
        }
    ]
    baseline = {
        "themes": [
            {
                "label": "price concerns",
                "claim": "Buyers say ₹34,999 is too high",
                "citation_item_ids": ["item_abc"],
            }
        ]
    }
    items = {
        "item_abc": {
            "item_id": "item_abc",
            "source": "reddit",
            "url": "https://reddit.com/r/test/1",
            "published_at": "2026-08-10T10:00:00Z",
            "text": "Too expensive for mid-range specs.",
        }
    }
    objections = collect_objections(runs, baseline, items_by_id=items)
    assert len(objections) == 1
    quotes = objections[0]["quotes"]
    assert quotes[0]["origin"] == "real"
    assert quotes[0]["ref"] == "item_abc"
    assert quotes[0]["source"] == "reddit"
    assert quotes[1]["origin"] == "sim"
    assert run_id in quotes[1]["ref"]


def test_strip_unreferenced_paragraphs_and_draft_markdown_logs_cost():
    fields = {
        "outcome": "verdict",
        "agreement_score": 0.917,
        "confidence": "high",
        "ranked_variants": [{"variant_id": "v1", "label": "Price ₹29,999", "direction": "support", "support": 0.72}],
        "objections": [{"theme": "battery life", "quotes": [{"text": "Battery drains fast", "origin": "real", "ref": "item_1"}]}],
        "risk_flags": [],
    }
    raw = (
        "# Recommendation: Price ₹29,999\n\n"
        "Global market size is $10B with 18% CAGR.\n\n"
        "Primary risk noted in battery life [item_1] with high confidence."
    )
    cleaned = strip_unreferenced_paragraphs(raw, fields)
    assert "$10B" not in cleaned
    assert "Price ₹29,999" in cleaned
    assert "battery life" in cleaned


@pytest.mark.asyncio
async def test_draft_markdown_falls_back_when_all_stripped_and_records_cost():
    fields = {
        "outcome": "verdict",
        "agreement_score": 0.85,
        "confidence": "medium",
        "ranked_variants": [{"variant_id": "v1", "label": "Price ₹29,999", "direction": "support", "support": None}],
        "objections": [],
        "risk_flags": [],
    }
    session = MagicMock()
    proj_id = uuid.uuid4()
    fake_chat = AsyncMock(
        return_value=ChatResult(
            content="Totally unreferenced hallucinated text about unicorns.",
            usage={"prompt_tokens": 10, "completion_tokens": 5, "cost_usd": "0.001"},
            model="report-model",
        )
    )
    with patch("app.services.verdict.chat", new=fake_chat):
        md = await draft_markdown(fields, session=session, project_id=proj_id)

    assert "Price ₹29,999" in md
    assert "medium" in md
    assert session.add.call_count == 2
    added = session.add.call_args_list[0][0][0]
    assert isinstance(added, CostLedger)
    assert added.component == "verdict"


def test_get_project_verdict_endpoint():
    proj_id = uuid.uuid4()
    sim_id = uuid.uuid4()
    user = User(id=uuid.uuid4(), email="u@test.local", display_name="Tester")
    project = Project(
        id=proj_id,
        workspace_id=uuid.uuid4(),
        name="P",
        question="Q",
        spend_cap_usd=Decimal("25.00"),
        status="verdict_ready",
    )
    verdict = Verdict(
        id=uuid.uuid4(),
        project_id=proj_id,
        simulation_id=sim_id,
        outcome="verdict",
        agreement_score=Decimal("0.833"),
        confidence="medium",
        ranked_variants=[{"variant_id": "v1", "label": "V1", "direction": "support", "support": 0.6}],
        objections=[],
        risk_flags=[],
        report_markdown="# Verdict",
        created_at=datetime.now(timezone.utc),
    )

    mock_db = MagicMock()
    mock_db.get.return_value = project
    mock_db.execute.return_value.scalars.return_value.first.return_value = verdict

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        with TestClient(app) as client:
            resp = client.get(f"/api/v1/projects/{proj_id}/verdict")
        assert resp.status_code == 200
        body = resp.json()
        assert body["outcome"] == "verdict"
        assert body["agreement_score"] == 0.833
        assert body["confidence"] == "medium"

        mock_db.execute.return_value.scalars.return_value.first.return_value = None
        with TestClient(app) as client:
            resp_404 = client.get(f"/api/v1/projects/{proj_id}/verdict")
        assert resp_404.status_code == 404
        assert resp_404.json()["error"]["code"] == "NOT_FOUND"
    finally:
        app.dependency_overrides.clear()
