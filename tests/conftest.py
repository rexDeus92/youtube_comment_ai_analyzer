import pytest
from app.database import database

@pytest.fixture(autouse=True)
def memory_database(monkeypatch, tmp_path):
    db = database.__class__(str(tmp_path / "test.db"))
    monkeypatch.setattr("app.services.analyzer_service.database", db)
    monkeypatch.setattr("app.routers.analyze.database", db)
    monkeypatch.setattr("app.routers.youtube.database", db)
    monkeypatch.setattr("app.cli.database", db)
    monkeypatch.setattr("app.mcp_server.database", db)
    yield db
