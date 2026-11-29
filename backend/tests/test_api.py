import json

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import GOOD_COMPONENT, Step, make_agent, text, tool_use, write


@pytest.fixture(autouse=True)
def _export_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPORT_DIR", str(tmp_path / "exports"))


def _events(response) -> list[dict]:
    return [
        json.loads(line[len("data: ") :])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


def test_message_streams_sse():
    agent, _ = make_agent(Step(text("What should it do?")))
    client = TestClient(create_app(agent))
    sid = client.post("/api/sessions").json()["id"]

    r = client.post(f"/api/sessions/{sid}/messages", json={"text": "hello"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    events = _events(r)
    assert events[0] == {"type": "text_delta", "text": "What should it do?"}
    assert events[-1]["type"] == "turn_end"

    view = client.get(f"/api/sessions/{sid}").json()
    assert view["traces"][0]["model_calls"] == 1
    assert view["workspace"]["files"] == []


def test_pending_confirmation_blocks_messages():
    agent, _ = make_agent(
        Step(write("t1", "components/counter-button.js", GOOD_COMPONENT + "fetch('/x')\n")),
        Step(tool_use("x1", "export_package", {"package_name": "kit"})),
        Step(text("Export was refused by the checks.")),
    )
    client = TestClient(create_app(agent))
    sid = client.post("/api/sessions").json()["id"]
    events = _events(client.post(f"/api/sessions/{sid}/messages", json={"text": "export"}))
    confirm = next(e for e in events if e["type"] == "confirmation_required")
    assert confirm["problems"] == ["check errors in: counter-button"]

    assert client.post(f"/api/sessions/{sid}/messages", json={"text": "hi"}).status_code == 409
    assert client.get(f"/api/sessions/{sid}").json()["pending_confirmation"]["id"] == "x1"
    assert (
        client.post(f"/api/sessions/{sid}/confirmations/nope", json={"approved": True}).status_code
        == 404
    )

    events = _events(client.post(f"/api/sessions/{sid}/confirmations/x1", json={"approved": True}))
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["ok"] is False  # the handler's own check still runs after approval
    assert events[-1]["status"] == "complete"


def test_unknown_session_and_bad_input():
    agent, _ = make_agent()
    client = TestClient(create_app(agent))
    assert client.get("/api/sessions/nope").status_code == 404
    sid = client.post("/api/sessions").json()["id"]
    assert client.post(f"/api/sessions/{sid}/messages", json={"text": ""}).status_code == 422
