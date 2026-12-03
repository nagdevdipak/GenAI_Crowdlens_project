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

from app.deps import get_current_user, get_db, get_miroshark_adapter
from app.main import app
from app.models import Project, SimRun, Simulation, User, Verdict
from app.services.budget import BudgetExceededError, estimate_simulation_cost, preflight
from app.services.ensemble import compute_agreement, objection_overlap, run_direction


def _run(direction: str, themes: list[str]) -> dict:
    if direction == "support":
        stance = [{"archetype": "Buyers", "support": 0.7, "oppose": 0.2, "neutral": 0.1}]
    elif direction == "oppose":
        stance = [{"archetype": "Buyers", "support": 0.1, "oppose": 0.8, "neutral": 0.1}]
    else:
        stance = [{"archetype": "Buyers", "support": 0.2, "oppose": 0.2, "neutral": 0.6}]
    return {
        "stance_by_archetype": stance,
        "top_objections": [{"theme": t, "quote_refs": ["a:1:p1"]} for t in themes],
    }


def test_run_direction_and_agreement_rules():
    assert run_direction(_run("support", ["a"])) == "support"
    assert run_direction(_run("oppose", ["a"])) == "oppose"
    assert run_direction(_run("neutral", ["a"])) == "neutral"

    assert objection_overlap(["a", "b", "c"], ["a", "b", "d"]) >= (2.0 / 3.0) - 1e-9
    assert objection_overlap(["a", "b", "c"], ["a", "d", "e"]) < (2.0 / 3.0) - 1e-9

    runs_agree = [
        _run("support", ["price", "camera", "battery"]),
        _run("support", ["price", "camera", "display"]),
        _run("support", ["price", "battery", "camera"]),
    ]
    assert compute_agreement(runs_agree) == 1.0

    # Strict tie in modal direction cannot converge
    runs_tie = [
        _run("support", ["price", "camera", "battery"]),
        _run("oppose", ["price", "camera", "battery"]),
    ]
    assert compute_agreement(runs_tie) == 0.0


def test_budget_estimate_and_preflight_halts():
    est = estimate_simulation_cost({"agent_count": 120, "rounds": 18}, variant_count=2, ensemble_runs=3)
    assert est > Decimal("0")

    project = Project(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        name="P",
        question="Q",
        spend_cap_usd=Decimal("1.00"),
        status="grounded",
    )
    session = MagicMock()
    session.get.return_value = project
    session.execute.return_value.scalar_one.return_value = Decimal("0.90")

    with pytest.raises(BudgetExceededError):
        preflight(session, project.id, Decimal("0.20"))
    assert project.status == "halted_budget"
    session.commit.assert_called_once()


def test_simulation_router_validation_and_409_results():
    proj_id = uuid.uuid4()
    sim_id = uuid.uuid4()
    user = User(id=uuid.uuid4(), email="u@test.local", display_name="Tester")
    project = Project(
        id=proj_id,
        workspace_id=uuid.uuid4(),
        name="P",
        question="Q",
        spend_cap_usd=Decimal("25.00"),
        status="grounded",
    )
    sim = Simulation(
        id=sim_id,
        project_id=proj_id,
        panel_id=uuid.uuid4(),
        request={"variants": [{"variant_id": str(uuid.uuid4()), "label": "V1"}], "config": {"rounds": 18}},
    )

    mock_db = MagicMock()

    def _get(model, obj_id):
        if model is Project and obj_id == proj_id:
            return project
        if model is Simulation and obj_id == sim_id:
            return sim
        return None

    mock_db.get.side_effect = _get
    mock_db.execute.return_value.scalars.return_value.first.return_value = None
    mock_db.execute.return_value.scalars.return_value.all.return_value = []

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_miroshark_adapter] = lambda: MagicMock()
    try:
        with TestClient(app) as client:
            # 4 variants -> 400 VALIDATION
            r_val = client.post(
                f"/api/v1/projects/{proj_id}/simulations",
                json={"variants": [{"label": f"V{i}", "seed_patch_md": "x"} for i in range(4)]},
            )
            assert r_val.status_code == 400
            assert r_val.json()["error"]["code"] == "VALIDATION"

            # Unverified baseline -> 422 INSUFFICIENT_GROUNDING
            r_ungrounded = client.post(
                f"/api/v1/projects/{proj_id}/simulations",
                json={"variants": [{"label": "V1", "seed_patch_md": "x"}]},
            )
            assert r_ungrounded.status_code == 422
            assert r_ungrounded.json()["error"]["code"] == "INSUFFICIENT_GROUNDING"

            # Results before verdict -> 409 CONFLICT
            r_res = client.get(f"/api/v1/simulations/{sim_id}/results")
            assert r_res.status_code == 409
            assert r_res.json()["error"]["code"] == "CONFLICT"
    finally:
        app.dependency_overrides.clear()


def test_ask_endpoint_requires_simulated_true():
    sim_id = uuid.uuid4()
    run_id = uuid.uuid4()
    user = User(id=uuid.uuid4(), email="u@test.local", display_name="Tester")
    sim = Simulation(id=sim_id, project_id=uuid.uuid4(), panel_id=uuid.uuid4(), request={})
    run = SimRun(
        id=run_id,
        simulation_id=sim_id,
        variant_id=uuid.uuid4(),
        variant_label="V1",
        ensemble_index=0,
        status="done",
    )

    mock_db = MagicMock()
    mock_db.get.side_effect = lambda model, obj_id: sim if model is Simulation else (run if model is SimRun else None)
    adapter = MagicMock()
    adapter.ask = AsyncMock(return_value={"answer": "hi", "simulated": False, "run_id": str(run_id), "round_context": []})

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_miroshark_adapter] = lambda: adapter
    try:
        with TestClient(app) as client:
            resp = client.post(
                f"/api/v1/simulations/{sim_id}/ask",
                json={"run_id": str(run_id), "agent_id": "agent_001", "question": "Why?"},
            )
        assert resp.status_code == 502
        assert resp.json()["error"]["code"] == "INTERNAL"

        adapter.ask = AsyncMock(return_value={"answer": "hi", "simulated": True, "run_id": str(run_id), "round_context": [2]})
        with TestClient(app) as client:
            resp_ok = client.post(
                f"/api/v1/simulations/{sim_id}/ask",
                json={"run_id": str(run_id), "agent_id": "agent_001", "question": "Why?"},
            )
        assert resp_ok.status_code == 200
        assert resp_ok.json()["simulated"] is True
    finally:
        app.dependency_overrides.clear()
