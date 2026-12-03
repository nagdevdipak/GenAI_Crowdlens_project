from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import uuid
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/crowdlens")
os.environ.setdefault("LITELLM_MASTER_KEY", "test-master-key")
os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "test-internal-token-32-chars-long")
os.environ.setdefault("LITELLM_BASE_URL", "http://localhost:4000")

from adapters.miroshark import validate_handoff
from app.models import BaselineReport, CollectedItem, CostLedger, GroundingJob, Project
from app.services.handoff import (
    InsufficientGroundingError,
    SeedVerificationError,
    build_handoff,
    derive_panel,
    draft_reality_seed,
    verify_seed,
)

FIXTURE_PATH = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "grounding" / "sample_grounding.json"


def _load_fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _make_collected_rows(job_id: uuid.UUID, items: list[dict]) -> list[CollectedItem]:
    rows = []
    for it in items:
        rows.append(
            CollectedItem(
                item_id=it["item_id"],
                job_id=job_id,
                source=it["source"],
                url=it["url"],
                published_at=datetime.now(timezone.utc),
                text=it["text"],
                language=it.get("language"),
                metrics=it.get("metrics"),
                region=it.get("region"),
            )
        )
    return rows


def _mock_session_for_handoff(
    project: Project | None,
    job: GroundingJob | None,
    report: BaselineReport | None,
    collected_rows: list[CollectedItem],
):
    session = MagicMock()
    session.get.return_value = project

    # Build sequential execute() results:
    # 1) latest_job, 2) verified_report, 3) sample_items top rows
    r_job = MagicMock()
    r_job.scalars.return_value.first.return_value = job

    r_rep = MagicMock()
    r_rep.scalars.return_value.first.return_value = report

    r_items = MagicMock()
    r_items.scalars.return_value.all.return_value = collected_rows

    session.execute.side_effect = [r_job, r_rep, r_items]
    return session


@pytest.mark.asyncio
@respx.mock
async def test_payload_passes_validator():
    fixture = _load_fixture()
    project_id = uuid.uuid4()
    job_id = uuid.uuid4()
    report_id = uuid.uuid4()

    project = Project(
        id=project_id,
        workspace_id=uuid.uuid4(),
        name="Phone 3",
        question="Should we launch at ₹34,999?",
        spend_cap_usd=Decimal("25.00"),
        status="grounded",
    )
    job = GroundingJob(id=job_id, project_id=project_id, request={}, status="done")
    report = BaselineReport(id=report_id, job_id=job_id, summary=fixture["summary"], verified=True)
    rows = _make_collected_rows(job_id, fixture["items"])
    session = _mock_session_for_handoff(project, job, report, rows)

    seed_markdown = (
        "# Reality Seed\n\n"
        "## Facts\n"
        "- Buyers say ₹34,999 feels too steep. [item_01]\n\n"
        "## Verbatim Quotes\n"
        '> "34,999 for what is basically a 2a refresh? Hard pass until camera reviews land." [item_01]\n'
        '> "Glyph lights and transparent back still look genuinely distinct." [item_16]\n'
    )

    respx.post("http://localhost:4000/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            headers={"x-litellm-response-cost": "0.015"},
            json={
                "model": "report-model",
                "choices": [{"message": {"content": seed_markdown}}],
                "usage": {"prompt_tokens": 800, "completion_tokens": 150},
            },
        )
    )

    variants = [
        {"label": "Price ₹29,999", "seed_patch_md": "Launch price is ₹29,999."},
        {"label": "Price ₹39,999", "seed_patch_md": "Launch price is ₹39,999."},
    ]

    payload = await build_handoff(session, project_id, variants)
    validate_handoff(payload)
    assert payload["config"]["agent_count"] == 120
    assert payload["config"]["rounds"] == 18
    assert len(payload["variants"]) == 2
    assert "low_confidence_panel" not in payload


def test_proportions_track_theme_frequency():
    fixture = _load_fixture()
    # Theme 0 has 15 items; Themes 1, 2, 3 have 5 items each (3x ratio)
    panel, low_conf = derive_panel(fixture["summary"], fixture["items"])
    assert low_conf is False
    archetypes = {a["name"]: a["proportion"] for a in panel["archetypes"]}
    assert archetypes["price concerns"] == pytest.approx(3 * archetypes["design appreciation"], rel=0.05)


def test_thin_data_two_archetypes_low_confidence():
    fixture = _load_fixture()
    thin_items = fixture["items"][:10]
    thin_summary = {
        "sentiment": {"positive": 0.3, "neutral": 0.3, "negative": 0.4},
        "themes": [
            {
                "label": "price concerns",
                "item_ids": [it["item_id"] for it in thin_items[:7]],
                "claim": "Price is high.",
                "citation_item_ids": ["item_01"],
            },
            {
                "label": "other feedback",
                "item_ids": [it["item_id"] for it in thin_items[7:]],
                "claim": "Mixed reactions.",
                "citation_item_ids": ["item_08"],
            },
        ],
        "key_entities": ["Nothing Phone 3"],
    }
    panel, low_conf = derive_panel(thin_summary, thin_items)
    assert low_conf is True
    assert len(panel["archetypes"]) == 2
    assert panel["archetypes"][0]["proportion"] > panel["archetypes"][1]["proportion"]


def test_language_samples_are_verbatim():
    fixture = _load_fixture()
    all_texts = [it["text"] for it in fixture["items"]]
    panel, _ = derive_panel(fixture["summary"], fixture["items"])
    for arch in panel["archetypes"]:
        assert arch["llm_model"] == "swarm-model"
        assert len(arch["language_samples"]) >= 1
        for sample in arch["language_samples"]:
            assert any(sample in txt for txt in all_texts)


def test_seed_quotes_verbatim_postcheck():
    fixture = _load_fixture()
    doctored_seed = (
        "# Reality Seed\n\n"
        "## Verbatim Quotes\n"
        '> "34,999 is way too expensive for a slightly updated phone." [item_01]\n'
    )
    with pytest.raises(SeedVerificationError):
        verify_seed(doctored_seed, fixture["items"])


def test_seed_rejects_invented_item_ids():
    fixture = _load_fixture()
    invented_seed = (
        "# Reality Seed\n\n"
        "## Facts\n"
        "- Users demand a lower price [invented_999]\n"
    )
    with pytest.raises(SeedVerificationError):
        verify_seed(invented_seed, fixture["items"])


@pytest.mark.asyncio
@respx.mock
async def test_seed_quote_cap_20():
    items = [
        {
            "item_id": f"item_{i:02d}",
            "source": "reddit",
            "url": f"https://reddit.com/{i}",
            "text": f"Distinct opinion number {i}",
            "metrics": {"score": 100 - i},
        }
        for i in range(50)
    ]
    summary = {"sentiment": {"positive": 0.5, "neutral": 0.2, "negative": 0.3}, "themes": [], "key_entities": []}

    captured_prompt = {}

    def _capture(request):
        body = json.loads(request.content.decode("utf-8"))
        captured_prompt["user"] = body["messages"][1]["content"]
        # Draft echoes all quotes from the pool
        quotes = "\n".join(f'> "{it["text"]}" [{it["item_id"]}]' for it in items[:20])
        return httpx.Response(
            200,
            headers={"x-litellm-response-cost": "0.01"},
            json={
                "model": "report-model",
                "choices": [{"message": {"content": f"# Seed\n\n## Verbatim Quotes\n{quotes}"}}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 100},
            },
        )

    respx.post("http://localhost:4000/v1/chat/completions").mock(side_effect=_capture)
    seed_md = await draft_reality_seed(summary, items, None, False)
    verify_seed(seed_md, items)

    # Confirm the pool sent to LLM was capped at 20 items
    assert captured_prompt["user"].count("id=item_") == 20

    # Confirm verify_seed itself rejects >20 quote attributions
    over_cap_quotes = "\n".join(f'> "{it["text"]}" [{it["item_id"]}]' for it in items[:21])
    with pytest.raises(SeedVerificationError):
        verify_seed(over_cap_quotes, items)


@pytest.mark.asyncio
@respx.mock
async def test_cost_logged_with_component_analysis():
    fixture = _load_fixture()
    project_id = uuid.uuid4()
    job_id = uuid.uuid4()
    report_id = uuid.uuid4()

    project = Project(
        id=project_id,
        workspace_id=uuid.uuid4(),
        name="Phone 3",
        question="Launch?",
        spend_cap_usd=Decimal("25.00"),
        status="grounded",
    )
    job = GroundingJob(id=job_id, project_id=project_id, request={}, status="done")
    report = BaselineReport(id=report_id, job_id=job_id, summary=fixture["summary"], verified=True)
    rows = _make_collected_rows(job_id, fixture["items"])
    session = _mock_session_for_handoff(project, job, report, rows)

    respx.post("http://localhost:4000/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            headers={"x-litellm-response-cost": "0.0234"},
            json={
                "model": "report-model",
                "choices": [
                    {
                        "message": {
                            "content": '> "34,999 for what is basically a 2a refresh? Hard pass until camera reviews land." [item_01]'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 600, "completion_tokens": 80},
            },
        )
    )

    await build_handoff(session, project_id, [{"label": "V1", "seed_patch_md": "Patch 1"}])
    added = [call.args[0] for call in session.add.call_args_list]
    ledger_rows = [r for r in added if isinstance(r, CostLedger)]
    assert len(ledger_rows) == 1
    assert ledger_rows[0].component == "analysis"
    assert ledger_rows[0].cost_usd == Decimal("0.0234")
    assert ledger_rows[0].tokens_in == 600
    assert ledger_rows[0].tokens_out == 80


@pytest.mark.asyncio
async def test_no_verified_report_raises_insufficient_grounding():
    project_id = uuid.uuid4()
    job_id = uuid.uuid4()
    project = Project(
        id=project_id,
        workspace_id=uuid.uuid4(),
        name="P",
        question="Q",
        spend_cap_usd=Decimal("25.00"),
        status="grounded",
    )
    job = GroundingJob(id=job_id, project_id=project_id, request={}, status="done")
    session = _mock_session_for_handoff(project, job, None, [])

    with pytest.raises(InsufficientGroundingError):
        await build_handoff(session, project_id, [{"label": "V1", "seed_patch_md": "Patch"}])


@pytest.mark.asyncio
@respx.mock
async def test_seed_document_optional():
    fixture = _load_fixture()
    project_id = uuid.uuid4()
    job_id = uuid.uuid4()
    report_id = uuid.uuid4()

    project = Project(
        id=project_id,
        workspace_id=uuid.uuid4(),
        name="Phone 3",
        question="Should we launch at ₹34,999?",
        spend_cap_usd=Decimal("25.00"),
        status="grounded",
    )
    job = GroundingJob(id=job_id, project_id=project_id, request={}, status="done")
    report = BaselineReport(id=report_id, job_id=job_id, summary=fixture["summary"], verified=True)
    rows = _make_collected_rows(job_id, fixture["items"])
    session = _mock_session_for_handoff(project, job, report, rows)

    captured = {}

    def _mock_llm(request):
        body = json.loads(request.content.decode("utf-8"))
        captured["prompt"] = body["messages"][1]["content"]
        return httpx.Response(
            200,
            headers={"x-litellm-response-cost": "0.01"},
            json={
                "model": "report-model",
                "choices": [
                    {
                        "message": {
                            "content": '> "34,999 for what is basically a 2a refresh? Hard pass until camera reviews land." [item_01]'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 400, "completion_tokens": 50},
            },
        )

    respx.post("http://localhost:4000/v1/chat/completions").mock(side_effect=_mock_llm)
    payload = await build_handoff(
        session, project_id, [{"label": "V1", "seed_patch_md": "Patch"}], seed_text=None
    )
    validate_handoff(payload)
    assert "Should we launch at ₹34,999?" in captured["prompt"]
    assert "Customer seed context" not in captured["prompt"]
