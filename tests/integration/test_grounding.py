import os
import uuid
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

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
from app.deps import get_bettafish_adapter, get_db
from app.main import app
from app.models import CollectedItem, GroundingJob, Project, Workspace
from app.services.grounding import run_grounding, upsert_items
from adapters.bettafish import BettaFishAdapter


class MockBettaFishAdapter:
    def __init__(self, items=None, fail=False):
        self.collect_calls = []
        self.fail = fail
        self.items = items or [
            {
                "item_id": "item1-sha256",
                "source": "reddit",
                "url": "https://reddit.com/r/test/comments/1",
                "published_at": "2026-08-11T14:23:07Z",
                "text": "First sample item",
                "language": "en",
                "metrics": {"score": 10},
                "region": "global",
            },
            {
                "item_id": "item2-sha256",
                "source": "youtube",
                "url": "https://youtube.com/watch?v=1",
                "published_at": "2026-08-11T15:00:00Z",
                "text": "Second sample item",
                "language": "en",
                "metrics": {"views": 100},
                "region": "global",
            },
        ]

    async def start_collect(self, payload: dict) -> dict:
        self.collect_calls.append(payload)
        return {"job_id": payload["job_id"], "status": "queued"}

    async def get_status(self, job_id: str) -> dict:
        if self.fail:
            return {"job_id": job_id, "status": "failed", "progress": None, "error": {"code": "UPSTREAM_FAILURE"}}
        return {
            "job_id": job_id,
            "status": "done",
            "progress": {"reddit": {"collected": 1, "target": 500}, "youtube": {"collected": 1, "target": 500}},
            "error": None,
        }

    async def get_items(self, job_id: str, offset: int = 0, limit: int = 100, source: str = None) -> dict:
        filtered = self.items
        if source:
            filtered = [it for it in filtered if it["source"] == source]
        return {"items": filtered, "total": len(filtered)}


@pytest.fixture
def mock_adapter():
    return MockBettaFishAdapter()


@pytest.fixture
def client(check_db, mock_adapter):
    app.dependency_overrides[get_bettafish_adapter] = lambda: mock_adapter
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def test_project(check_db):
    with SessionLocal() as session:
        ws = Workspace(name="Grounding Test Workspace")
        session.add(ws)
        session.flush()

        proj = Project(
            workspace_id=ws.id,
            name="Grounding Test Project",
            question="Is this groundable?",
            spend_cap_usd=25.00,
            status="draft",
        )
        session.add(proj)
        session.commit()
        session.refresh(proj)
        proj_id = proj.id

    yield proj_id

    with SessionLocal() as session:
        p = session.get(Project, proj_id)
        if p:
            session.delete(p)
            session.commit()


def test_launch_sets_status_grounding_immediately(client, test_project):
    res = client.post(
        f"/api/v1/projects/{test_project}/grounding",
        json={
            "keywords": ["Nothing Phone 3"],
            "sources": ["reddit", "youtube"],
            "region": "global",
            "languages": ["en"],
            "time_window_days": 30,
            "max_items_per_source": 100,
        },
    )
    assert res.status_code == 202
    data = res.json()
    assert "job_id" in data

    with SessionLocal() as session:
        p = session.get(Project, test_project)
        assert p.status == "grounding"


@pytest.mark.asyncio
async def test_full_grounding_flow(check_db, test_project, mock_adapter):
    job_id = uuid.uuid4()
    with SessionLocal() as session:
        job = GroundingJob(
            id=job_id,
            project_id=test_project,
            request={"topic": "Test"},
            status="queued",
        )
        session.add(job)
        session.commit()

    # Run background poller directly
    await run_grounding(job_id, mock_adapter, poll_interval=0.01)

    with SessionLocal() as session:
        job = session.get(GroundingJob, job_id)
        assert job.status == "done"

        p = session.get(Project, test_project)
        assert p.status == "grounded"

        items = session.query(CollectedItem).filter(CollectedItem.job_id == job_id).all()
        assert len(items) == 2


def test_items_upsert_deduplicates(check_db, test_project):
    job_id = uuid.uuid4()
    with SessionLocal() as session:
        job = GroundingJob(
            id=job_id,
            project_id=test_project,
            request={},
            status="queued",
        )
        session.add(job)
        session.commit()

        duplicate_items = [
            {
                "item_id": "dup-item-1",
                "source": "reddit",
                "url": "http://reddit.com/1",
                "published_at": "2026-08-11T14:23:07Z",
                "text": "Text 1",
            },
            {
                "item_id": "dup-item-1",
                "source": "reddit",
                "url": "http://reddit.com/1",
                "published_at": "2026-08-11T14:23:07Z",
                "text": "Text 1 duplicate",
            },
        ]
        inserted = upsert_items(session, job_id, duplicate_items)
        assert inserted == 1

        count = session.query(CollectedItem).filter(CollectedItem.job_id == job_id).count()
        assert count == 1


def test_items_endpoint_limit_capped_at_200(client, check_db, test_project):
    job_id = uuid.uuid4()
    with SessionLocal() as session:
        job = GroundingJob(
            id=job_id,
            project_id=test_project,
            request={},
            status="done",
        )
        session.add(job)
        session.commit()

    res = client.get(f"/api/v1/grounding/{job_id}/items?limit=500")
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "VALIDATION"


def test_items_endpoint_filters_by_source(client, check_db, test_project):
    job_id = uuid.uuid4()
    with SessionLocal() as session:
        job = GroundingJob(
            id=job_id,
            project_id=test_project,
            request={},
            status="done",
        )
        session.add(job)
        session.flush()

        upsert_items(
            session,
            job_id,
            [
                {"item_id": "r-1", "source": "reddit", "url": "http://r", "text": "Reddit"},
                {"item_id": "y-1", "source": "youtube", "url": "http://y", "text": "YouTube"},
            ],
        )

    res = client.get(f"/api/v1/grounding/{job_id}/items?source=reddit")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 1
    assert data["items"][0]["source"] == "reddit"


@pytest.mark.asyncio
async def test_adapter_failure_flips_status_failed(check_db, test_project):
    failing_adapter = MockBettaFishAdapter(fail=True)
    job_id = uuid.uuid4()
    with SessionLocal() as session:
        job = GroundingJob(
            id=job_id,
            project_id=test_project,
            request={},
            status="queued",
        )
        session.add(job)
        session.commit()

    await run_grounding(job_id, failing_adapter, poll_interval=0.01)

    with SessionLocal() as session:
        j = session.get(GroundingJob, job_id)
        assert j.status == "failed"
        p = session.get(Project, test_project)
        assert p.status == "failed"


def test_unknown_job_id_404(client, check_db):
    random_id = uuid.uuid4()
    res = client.get(f"/api/v1/grounding/{random_id}")
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "NOT_FOUND"


def test_grounding_launch_unknown_project_404(client, check_db):
    random_id = uuid.uuid4()
    res = client.post(
        f"/api/v1/projects/{random_id}/grounding",
        json={
            "keywords": ["test"],
            "sources": ["reddit"],
            "region": "global",
            "languages": ["en"],
            "time_window_days": 30,
            "max_items_per_source": 100,
        },
    )
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "NOT_FOUND"
