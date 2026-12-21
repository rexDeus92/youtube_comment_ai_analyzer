from fastapi.testclient import TestClient

from app.main import app


def test_app_starts_and_serves_dashboard(monkeypatch, tmp_path):
    monkeypatch.setattr("app.main.database.path", str(tmp_path / "smoke.db"))
    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        page = client.get("/")
        assert page.status_code == 200
        assert "comment" in page.text.lower()


def test_analyze_stream_reports_unexpected_exception_type_and_message(monkeypatch, tmp_path):
    import json

    async def boom(*args, **kwargs):
        raise RuntimeError("gateway exploded")

    monkeypatch.setattr("app.routers.analyze.analyze", boom)
    payload = {
        "video_id": "abcdefghijk",
        "comments": [{"comment_id": "c1", "video_id": "abcdefghijk", "text": "hello"}],
        "llm": {"provider": "openai", "model": "gpt-5-mini", "api_key": ""},
        "use_cache": False,
    }
    with TestClient(app) as client:
        response = client.post("/api/analyze", json=payload)

    assert response.status_code == 200
    events = [
        json.loads(line[6:])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    error = next(event for event in events if event.get("stage") == "error")
    assert "Error (RuntimeError): gateway exploded" in error["message"]
    assert error["meta"]["error_type"] == "RuntimeError"
