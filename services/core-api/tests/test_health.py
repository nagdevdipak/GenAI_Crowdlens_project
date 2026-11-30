from unittest.mock import AsyncMock, patch
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

# Set dummy env vars for Settings instantiation before importing app
import os
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/crowdlens")
os.environ.setdefault("LITELLM_MASTER_KEY", "test-master-key")
os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "test-internal-token-32-chars-long")

from app.config import Settings
from app.main import app

client = TestClient(app)


def test_health_returns_ok():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_api_health_all_ok():
    with patch("app.main.probe_db", return_value=True), \
         patch("app.main.probe_litellm", new_callable=AsyncMock, return_value=True):
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json() == {"api": "ok", "db": "ok", "litellm": "ok"}


def test_api_health_db_down():
    with patch("app.main.probe_db", return_value=False), \
         patch("app.main.probe_litellm", new_callable=AsyncMock, return_value=True):
        response = client.get("/api/v1/health")
        assert response.status_code == 503
        data = response.json()
        assert data["api"] == "ok"
        assert data["db"] == "down"
        assert data["litellm"] == "ok"


def test_api_health_litellm_down():
    with patch("app.main.probe_db", return_value=True), \
         patch("app.main.probe_litellm", new_callable=AsyncMock, return_value=False):
        response = client.get("/api/v1/health")
        assert response.status_code == 503
        data = response.json()
        assert data["api"] == "ok"
        assert data["db"] == "ok"
        assert data["litellm"] == "down"


def test_settings_require_database_url():
    with patch.dict(os.environ, {}, clear=True):
        with pytest.raises(ValidationError):
            Settings(_env_file=None)
