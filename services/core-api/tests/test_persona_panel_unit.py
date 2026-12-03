import copy
from datetime import datetime, timezone
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import uuid
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/crowdlens")
os.environ.setdefault("LITELLM_MASTER_KEY", "test-master-key")
os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "test-internal-token-32-chars-long")

from app.deps import get_current_user, get_db
from app.main import app
from app.models import BaselineReport, CollectedItem, GroundingJob, PersonaPanel, Project, User
from app.services.panel import renormalize

FIXTURE_PATH = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "grounding" / "sample_grounding.json"


def _sample_panel() -> dict:
    return {
        "archetypes": [
            {
                "name": "Value buyers",
                "proportion": 0.5,
                "stance": "skeptical",
                "description": "Budget-sensitive buyers",
                "language_samples": ["Too expensive"],
                "llm_model": "swarm-model",
            },
            {
                "name": "Design fans",
                "proportion": 0.3,
                "stance": "supportive",
                "description": "Care about industrial design",
                "language_samples": ["Distinct look"],
                "llm_model": "swarm-model",
            },
            {
                "name": "Upgraders",
                "proportion": 0.2,
                "stance": "neutral",
                "description": "Waiting for reviews",
                "language_samples": ["Waiting for reviews"],
                "llm_model": "swarm-model",
            },
        ]
    }


def test_renormalize_adjusts_drift_cleanly():
    panel = _sample_panel()
    panel["archetypes"][0]["proportion"] = 0.9
    norm = renormalize(panel)
    # Input should not be mutated
    assert panel["archetypes"][0]["proportion"] == 0.9
    total = math.fsum(a["proportion"] for a in norm["archetypes"])
    assert abs(total - 1.0) <= 1e-4


def test_renormalize_rejects_zeros_and_negatives():
    zero_panel = _sample_panel()
    for a in zero_panel["archetypes"]:
        a["proportion"] = 0
    with pytest.raises(ValueError):
        renormalize(zero_panel)

    neg_panel = _sample_panel()
    neg_panel["archetypes"][0]["proportion"] = -0.1
    with pytest.raises(ValueError):
        renormalize(neg_panel)


def test_generate_requires_verified_baseline():
    project_id = uuid.uuid4()
    dummy_user = User(id=uuid.uuid4(), email="dev@crowdlens.local")
    db = MagicMock()
    db.get.return_value = Project(
        id=project_id,
        workspace_id=uuid.uuid4(),
        name="P",
        question="Q",
        spend_cap_usd=Decimal("25.00"),
        status="grounding",
    )
    db.execute.return_value.scalars.return_value.first.return_value = None

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: dummy_user
    try:
        with TestClient(app) as client:
            res = client.post(f"/api/v1/projects/{project_id}/persona-panel/generate")
            assert res.status_code == 422
            assert res.json()["error"]["code"] == "INSUFFICIENT_GROUNDING"
    finally:
        app.dependency_overrides.clear()


def test_generate_and_get_and_put_versioning():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    project_id = uuid.uuid4()
    job_id = uuid.uuid4()
    v1_id = uuid.uuid4()
    dummy_user = User(id=uuid.uuid4(), email="dev@crowdlens.local")

    project = Project(
        id=project_id,
        workspace_id=uuid.uuid4(),
        name="Phone 3",
        question="Launch?",
        spend_cap_usd=Decimal("25.00"),
        status="grounded",
    )
    job = GroundingJob(id=job_id, project_id=project_id, request={}, status="done")
    report = BaselineReport(id=uuid.uuid4(), job_id=job_id, summary=fixture["summary"], verified=True)
    rows = [
        CollectedItem(
            item_id=it["item_id"],
            job_id=job_id,
            source=it["source"],
            url=it["url"],
            published_at=datetime.now(timezone.utc),
            text=it["text"],
            metrics=it.get("metrics"),
        )
        for it in fixture["items"]
    ]

    db = MagicMock()
    db.get.return_value = project

    r_job = MagicMock()
    r_job.scalars.return_value.first.return_value = job
    r_rep = MagicMock()
    r_rep.scalars.return_value.first.return_value = report
    r_items = MagicMock()
    r_items.scalars.return_value.all.return_value = rows
    r_ver = MagicMock()
    r_ver.scalar_one.return_value = 0
    db.execute.side_effect = [r_job, r_rep, r_items, r_ver]

    def fake_refresh(obj):
        if getattr(obj, "id", None) is None:
            obj.id = v1_id

    db.refresh.side_effect = fake_refresh

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: dummy_user
    try:
        with TestClient(app) as client:
            res = client.post(f"/api/v1/projects/{project_id}/persona-panel/generate")
            assert res.status_code == 201
            assert res.json() == {"panel_id": str(v1_id), "version": 1}

            added_v1 = db.add.call_args[0][0]
            assert isinstance(added_v1, PersonaPanel)
            assert added_v1.edited_by is None
            assert added_v1.version == 1

            # Test PUT creates version 2 with edited_by set and v1 untouched
            v1_snapshot = copy.deepcopy(added_v1.panel)
            db.get.return_value = added_v1
            db.add.reset_mock()
            r_ver_next = MagicMock()
            r_ver_next.scalar_one.return_value = 1
            db.execute.side_effect = [r_ver_next]

            v2_id = uuid.uuid4()
            db.refresh.side_effect = lambda obj: setattr(obj, "id", v2_id)

            edited = copy.deepcopy(v1_snapshot)
            edited["archetypes"][0]["proportion"] = 0.9
            put_res = client.put(f"/api/v1/persona-panels/{v1_id}", json={"panel": edited})
            assert put_res.status_code == 201
            assert put_res.json() == {"panel_id": str(v2_id), "version": 2}
            added_v2 = db.add.call_args[0][0]
            assert added_v2.edited_by == dummy_user.id
            assert added_v1.panel == v1_snapshot

            # Test GET returns latest version
            added_v2.created_at = datetime.now(timezone.utc)
            db.get.return_value = project
            r_latest = MagicMock()
            r_latest.scalars.return_value.first.return_value = added_v2
            db.execute.side_effect = [r_latest]
            get_res = client.get(f"/api/v1/projects/{project_id}/persona-panel")
            assert get_res.status_code == 200
            assert get_res.json()["version"] == 2
            assert get_res.json()["edited_by"] == str(dummy_user.id)
    finally:
        app.dependency_overrides.clear()


def test_put_unknown_panel_and_integrity_retry():
    dummy_user = User(id=uuid.uuid4(), email="dev@crowdlens.local")
    db = MagicMock()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: dummy_user

    try:
        with TestClient(app) as client:
            db.get.return_value = None
            res = client.put(f"/api/v1/persona-panels/{uuid.uuid4()}", json={"panel": _sample_panel()})
            assert res.status_code == 404
            assert res.json()["error"]["code"] == "NOT_FOUND"

            # IntegrityError on first commit -> retries once and succeeds
            existing = PersonaPanel(
                id=uuid.uuid4(),
                project_id=uuid.uuid4(),
                version=1,
                panel=_sample_panel(),
            )
            db.get.return_value = existing
            r1 = MagicMock()
            r1.scalar_one.return_value = 1
            r2 = MagicMock()
            r2.scalar_one.return_value = 2
            db.execute.side_effect = [r1, r2]
            db.commit.side_effect = [IntegrityError("stmt", {}, Exception("dup")), None]
            db.refresh.side_effect = lambda obj: setattr(obj, "id", uuid.uuid4())

            res = client.put(f"/api/v1/persona-panels/{existing.id}", json={"panel": _sample_panel()})
            assert res.status_code == 201
            assert res.json()["version"] == 3
    finally:
        app.dependency_overrides.clear()
