import os
import subprocess
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/crowdlens"
)
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)

EXPECTED_TABLES = {
    "workspaces",
    "users",
    "workspace_members",
    "projects",
    "seed_documents",
    "grounding_jobs",
    "collected_items",
    "baseline_reports",
    "persona_panels",
    "simulations",
    "sim_runs",
    "verdicts",
    "cost_ledger",
}


@pytest.fixture(scope="module")
def db_engine():
    try:
        engine = create_engine(DATABASE_URL)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"Database not available at {DATABASE_URL}: {exc}")
    return engine


def test_upgrade_creates_all_tables(db_engine):
    inspector = inspect(db_engine)
    tables = set(inspector.get_table_names())
    missing = EXPECTED_TABLES - tables
    assert not missing, f"Missing expected tables in database: {missing}"


def test_check_constraints_enforced(db_engine):
    with db_engine.connect() as conn:
        trans = conn.begin()
        try:
            res = conn.execute(
                text("INSERT INTO workspaces (name) VALUES ('Test Workspace') RETURNING id")
            )
            workspace_id = res.scalar()

            with pytest.raises(IntegrityError):
                conn.execute(
                    text(
                        """
                        INSERT INTO projects (workspace_id, name, question, status, spend_cap_usd)
                        VALUES (:ws_id, 'Test Project', 'Will this fail?', 'bogus', 50.00)
                        """
                    ),
                    {"ws_id": workspace_id},
                )
        finally:
            trans.rollback()


def test_unique_constraints_enforced(db_engine):
    with db_engine.connect() as conn:
        trans = conn.begin()
        try:
            ws_res = conn.execute(
                text("INSERT INTO workspaces (name) VALUES ('Unique Test Workspace') RETURNING id")
            )
            workspace_id = ws_res.scalar()

            p_res = conn.execute(
                text(
                    """
                    INSERT INTO projects (workspace_id, name, question, status, spend_cap_usd)
                    VALUES (:ws_id, 'Project Unique', 'Question', 'draft', 50.00)
                    RETURNING id
                    """
                ),
                {"ws_id": workspace_id},
            )
            project_id = p_res.scalar()

            conn.execute(
                text(
                    """
                    INSERT INTO seed_documents (project_id, version, storage_key, filename)
                    VALUES (:p_id, 1, 'keys/doc1.pdf', 'doc1.pdf')
                    """
                ),
                {"p_id": project_id},
            )

            # Duplicate (project_id, version) must raise IntegrityError
            with pytest.raises(IntegrityError):
                conn.execute(
                    text(
                        """
                        INSERT INTO seed_documents (project_id, version, storage_key, filename)
                        VALUES (:p_id, 1, 'keys/doc2.pdf', 'doc2.pdf')
                        """
                    ),
                    {"p_id": project_id},
                )
        finally:
            trans.rollback()


def test_indexes_exist(db_engine):
    with db_engine.connect() as conn:
        res = conn.execute(
            text(
                """
                SELECT indexname FROM pg_indexes
                WHERE indexname IN ('idx_items_job', 'idx_items_source', 'idx_ledger_project')
                """
            )
        )
        found_indexes = {row[0] for row in res}
        expected_indexes = {'idx_items_job', 'idx_items_source', 'idx_ledger_project'}
        assert expected_indexes.issubset(found_indexes), f"Missing indexes: {expected_indexes - found_indexes}"


def test_downgrade_base_clean(db_engine):
    # Test downgrade to base and upgrade back to head
    downgrade_res = subprocess.run(
        ["alembic", "downgrade", "base"],
        cwd="services/core-api",
        capture_output=True,
        text=True,
    )
    assert downgrade_res.returncode == 0, f"Alembic downgrade failed: {downgrade_res.stderr}"

    inspector = inspect(db_engine)
    remaining_app_tables = set(inspector.get_table_names()) - {"alembic_version"}
    assert len(remaining_app_tables) == 0, f"Tables remained after downgrade: {remaining_app_tables}"

    upgrade_res = subprocess.run(
        ["alembic", "upgrade", "head"],
        cwd="services/core-api",
        capture_output=True,
        text=True,
    )
    assert upgrade_res.returncode == 0, f"Alembic upgrade failed: {upgrade_res.stderr}"
