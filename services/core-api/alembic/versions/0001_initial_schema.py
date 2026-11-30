"""0001_initial_schema

Revision ID: 0001
Revises:
Create Date: 2026-11-29 20:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0001'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Extensions: migration 0001 must run CREATE EXTENSION IF NOT EXISTS citext;
    op.execute("CREATE EXTENSION IF NOT EXISTS citext;")

    # 1. workspaces
    op.execute("""
    CREATE TABLE workspaces (
      id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      name          text NOT NULL,
      logto_org_id  text UNIQUE,
      spend_cap_usd numeric(10,2) NOT NULL DEFAULT 100.00,
      created_at    timestamptz NOT NULL DEFAULT now()
    );
    """)

    # 2. users
    op.execute("""
    CREATE TABLE users (
      id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      email         citext UNIQUE NOT NULL,
      display_name  text,
      logto_user_id text UNIQUE,
      created_at    timestamptz NOT NULL DEFAULT now()
    );
    """)

    # 3. workspace_members
    op.execute("""
    CREATE TABLE workspace_members (
      workspace_id  uuid REFERENCES workspaces(id) ON DELETE CASCADE,
      user_id       uuid REFERENCES users(id) ON DELETE CASCADE,
      role          text NOT NULL CHECK (role IN ('owner','analyst','viewer')),
      PRIMARY KEY (workspace_id, user_id)
    );
    """)

    # 4. projects
    op.execute("""
    CREATE TABLE projects (
      id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
      name          text NOT NULL,
      question      text NOT NULL,
      status        text NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft','grounding','grounded','simulating',
                                      'verdict_ready','no_consensus','failed','halted_budget')),
      spend_cap_usd numeric(10,2) NOT NULL,
      litellm_key   text,
      created_by    uuid REFERENCES users(id),
      created_at    timestamptz NOT NULL DEFAULT now()
    );
    """)

    # 5. seed_documents
    op.execute("""
    CREATE TABLE seed_documents (
      id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      project_id   uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
      version      int  NOT NULL,
      storage_key  text NOT NULL,
      filename     text NOT NULL,
      created_at   timestamptz NOT NULL DEFAULT now(),
      UNIQUE (project_id, version)
    );
    """)

    # 6. grounding_jobs
    op.execute("""
    CREATE TABLE grounding_jobs (
      id          uuid PRIMARY KEY,
      project_id  uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
      request     jsonb NOT NULL,
      status      text NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('queued','running','done','failed')),
      progress    jsonb,
      created_at  timestamptz NOT NULL DEFAULT now()
    );
    """)

    # 7. collected_items
    op.execute("""
    CREATE TABLE collected_items (
      item_id       text PRIMARY KEY,
      job_id        uuid NOT NULL REFERENCES grounding_jobs(id) ON DELETE CASCADE,
      source        text NOT NULL,
      url           text NOT NULL,
      published_at  timestamptz,
      text          text NOT NULL,
      language      text,
      metrics       jsonb,
      region        text
    );
    """)
    op.execute("CREATE INDEX idx_items_job ON collected_items(job_id);")
    op.execute("CREATE INDEX idx_items_source ON collected_items(source);")

    # 8. baseline_reports
    op.execute("""
    CREATE TABLE baseline_reports (
      id          uuid PRIMARY KEY,
      job_id      uuid NOT NULL REFERENCES grounding_jobs(id),
      summary     jsonb NOT NULL,
      verified    boolean NOT NULL DEFAULT false,
      created_at  timestamptz NOT NULL DEFAULT now()
    );
    """)

    # 9. persona_panels
    op.execute("""
    CREATE TABLE persona_panels (
      id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      project_id  uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
      version     int  NOT NULL,
      panel       jsonb NOT NULL,
      edited_by   uuid REFERENCES users(id),
      created_at  timestamptz NOT NULL DEFAULT now(),
      UNIQUE (project_id, version)
    );
    """)

    # 10. simulations
    op.execute("""
    CREATE TABLE simulations (
      id           uuid PRIMARY KEY,
      project_id   uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
      panel_id     uuid NOT NULL REFERENCES persona_panels(id),
      request      jsonb NOT NULL,
      created_at   timestamptz NOT NULL DEFAULT now()
    );
    """)

    # 11. sim_runs
    op.execute("""
    CREATE TABLE sim_runs (
      id             uuid PRIMARY KEY,
      simulation_id  uuid NOT NULL REFERENCES simulations(id) ON DELETE CASCADE,
      variant_id     uuid NOT NULL,
      variant_label  text NOT NULL,
      ensemble_index int  NOT NULL,
      status         text NOT NULL DEFAULT 'running'
                     CHECK (status IN ('running','done','failed','checkpointed')),
      results        jsonb,
      cost_usd       numeric(10,4) NOT NULL DEFAULT 0,
      created_at     timestamptz NOT NULL DEFAULT now()
    );
    """)

    # 12. verdicts
    op.execute("""
    CREATE TABLE verdicts (
      id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      project_id        uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
      simulation_id     uuid NOT NULL REFERENCES simulations(id),
      outcome           text NOT NULL CHECK (outcome IN ('verdict','no_consensus')),
      agreement_score   numeric(4,3),
      ranked_variants   jsonb,
      objections        jsonb,
      risk_flags        jsonb,
      confidence        text CHECK (confidence IN ('low','medium','high')),
      report_markdown   text,
      created_at        timestamptz NOT NULL DEFAULT now()
    );
    """)

    # 13. cost_ledger
    op.execute("""
    CREATE TABLE cost_ledger (
      id          bigserial PRIMARY KEY,
      project_id  uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
      component   text NOT NULL,
      model_alias text,
      tokens_in   bigint,
      tokens_out  bigint,
      cost_usd    numeric(10,6) NOT NULL,
      recorded_at timestamptz NOT NULL DEFAULT now()
    );
    """)
    op.execute("CREATE INDEX idx_ledger_project ON cost_ledger(project_id);")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS cost_ledger CASCADE;")
    op.execute("DROP TABLE IF EXISTS verdicts CASCADE;")
    op.execute("DROP TABLE IF EXISTS sim_runs CASCADE;")
    op.execute("DROP TABLE IF EXISTS simulations CASCADE;")
    op.execute("DROP TABLE IF EXISTS persona_panels CASCADE;")
    op.execute("DROP TABLE IF EXISTS baseline_reports CASCADE;")
    op.execute("DROP TABLE IF EXISTS collected_items CASCADE;")
    op.execute("DROP TABLE IF EXISTS grounding_jobs CASCADE;")
    op.execute("DROP TABLE IF EXISTS seed_documents CASCADE;")
    op.execute("DROP TABLE IF EXISTS projects CASCADE;")
    op.execute("DROP TABLE IF EXISTS workspace_members CASCADE;")
    op.execute("DROP TABLE IF EXISTS users CASCADE;")
    op.execute("DROP TABLE IF EXISTS workspaces CASCADE;")
    op.execute("DROP EXTENSION IF EXISTS citext;")
