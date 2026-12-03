import copy
from decimal import Decimal
import json
import os
from pathlib import Path
import uuid
import pytest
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
from app.main import app
from app.models import BaselineReport, GroundingJob, PersonaPanel, Project, Workspace
from app.services.grounding import upsert_items

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "grounding" / "sample_grounding.json"


@pytest.fixture
def grounded_project(check_db):
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    with SessionLocal() as session:
        ws = Workspace(name="Persona Test Workspace")
        session.add(ws)
        session.flush()

        proj = Project(
            workspace_id=ws.id,
            name="Persona Test Project",
            question="Should we launch at ₹34,999?",
            spend_cap_usd=Decimal("25.00"),
            status="grounded",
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
        session.commit()
        proj_id = proj.id
        ws_id = ws.id

    yield proj_id

    with SessionLocal() as session:
        job_ids = [
            j.id for j in session.query(GroundingJob).filter(GroundingJob.project_id == proj_id).all()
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


@pytest.fixture
def client_check(check_db):
    with TestClient(app) as client:
        yield client


def test_generate_creates_version_1(client_check, grounded_project):
    res = client_check.post(f"/api/v1/projects/{grounded_project}/persona-panel/generate")
    assert res.status_code == 201
    body = res.json()
    assert body["version"] == 1
    assert "panel_id" in body

    with SessionLocal() as session:
        row = session.get(PersonaPanel, uuid.UUID(body["panel_id"]))
        assert row is not None
        assert row.edited_by is None
        assert row.version == 1


def test_put_creates_version_2_old_row_unchanged(client_check, grounded_project):
    gen_res = client_check.post(f"/api/v1/projects/{grounded_project}/persona-panel/generate")
    assert gen_res.status_code == 201
    v1_id = uuid.UUID(gen_res.json()["panel_id"])

    with SessionLocal() as session:
        v1_before = copy.deepcopy(session.get(PersonaPanel, v1_id).panel)

    edited_panel = copy.deepcopy(v1_before)
    edited_panel["archetypes"][0]["description"] = "Updated description for v2"

    put_res = client_check.put(
        f"/api/v1/persona-panels/{v1_id}",
        json={"panel": edited_panel},
    )
    assert put_res.status_code == 201
    put_body = put_res.json()
    assert put_body["version"] == 2
    v2_id = uuid.UUID(put_body["panel_id"])
    assert v2_id != v1_id

    with SessionLocal() as session:
        v1_after = session.get(PersonaPanel, v1_id)
        v2_row = session.get(PersonaPanel, v2_id)
        assert v1_after.panel == v1_before
        assert v2_row.version == 2
        assert v2_row.edited_by is not None
        assert v2_row.panel["archetypes"][0]["description"] == "Updated description for v2"


def test_put_renormalizes_proportions(client_check, grounded_project):
    gen_res = client_check.post(f"/api/v1/projects/{grounded_project}/persona-panel/generate")
    assert gen_res.status_code == 201
    v1_id = uuid.UUID(gen_res.json()["panel_id"])

    get_res = client_check.get(f"/api/v1/projects/{grounded_project}/persona-panel")
    panel = copy.deepcopy(get_res.json()["panel"])
    panel["archetypes"][0]["proportion"] = 0.9

    put_res = client_check.put(
        f"/api/v1/persona-panels/{v1_id}",
        json={"panel": panel},
    )
    assert put_res.status_code == 201

    latest = client_check.get(f"/api/v1/projects/{grounded_project}/persona-panel").json()
    total = sum(a["proportion"] for a in latest["panel"]["archetypes"])
    assert abs(total - 1.0) <= 0.01


def test_put_rejects_unfixable_panel(client_check, grounded_project):
    gen_res = client_check.post(f"/api/v1/projects/{grounded_project}/persona-panel/generate")
    v1_id = uuid.UUID(gen_res.json()["panel_id"])
    panel = client_check.get(f"/api/v1/projects/{grounded_project}/persona-panel").json()["panel"]

    bad_panel = copy.deepcopy(panel)
    for arch in bad_panel["archetypes"]:
        arch["proportion"] = 0

    put_res = client_check.put(
        f"/api/v1/persona-panels/{v1_id}",
        json={"panel": bad_panel},
    )
    assert put_res.status_code == 400
    assert put_res.json()["error"]["code"] == "VALIDATION"

    latest = client_check.get(f"/api/v1/projects/{grounded_project}/persona-panel").json()
    assert latest["version"] == 1


def test_get_returns_latest_version(client_check, grounded_project):
    gen_res = client_check.post(f"/api/v1/projects/{grounded_project}/persona-panel/generate")
    v1_id = gen_res.json()["panel_id"]
    v1_panel = client_check.get(f"/api/v1/projects/{grounded_project}/persona-panel").json()["panel"]

    v2_panel = copy.deepcopy(v1_panel)
    v2_panel["archetypes"][0]["name"] = "Edited segment"
    client_check.put(f"/api/v1/persona-panels/{v1_id}", json={"panel": v2_panel})

    latest = client_check.get(f"/api/v1/projects/{grounded_project}/persona-panel")
    assert latest.status_code == 200
    assert latest.json()["version"] == 2
    assert latest.json()["panel"]["archetypes"][0]["name"] == "Edited segment"


def test_put_unknown_panel_404(client_check):
    res = client_check.put(
        f"/api/v1/persona-panels/{uuid.uuid4()}",
        json={"panel": {"archetypes": []}},
    )
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "NOT_FOUND"
