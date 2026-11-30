import json

import pytest
from fastapi.testclient import TestClient

from app.agent.loop import ExportPending, RequestRunning, SessionBusy
from app.main import REJECTION_FALLBACK, create_app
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


SECRET = "/srv/app/internal.py line 42: token=abc123"


class _RejectingAgent:
    """Passes the route's pre-checks, then loses the race inside the stream."""

    def __init__(self, error: Exception):
        self.error = error

    async def send(self, session, text):
        raise self.error
        yield  # makes this an async generator

    async def resolve(self, session, tool_use_id, approved):
        raise self.error
        yield


@pytest.mark.parametrize(
    "error,message",
    [
        (RequestRunning(SECRET), "A request is already running for this session."),
        (ExportPending(SECRET), "Approve or decline the pending export first."),
        (KeyError(SECRET), "That export is no longer waiting for a decision."),
        (SessionBusy(SECRET), REJECTION_FALLBACK),
    ],
)
def test_rejections_send_fixed_text_not_exception_details(error, message, caplog):
    client = TestClient(create_app(_RejectingAgent(error)))
    sid = client.post("/api/sessions").json()["id"]
    with caplog.at_level("INFO", logger="app.main"):
        r = client.post(f"/api/sessions/{sid}/messages", json={"text": "hi"})
    events = _events(r)
    assert events[0] == {"type": "error", "message": message}
    assert events[1]["status"] == "rejected"
    assert "abc123" not in r.text and "internal.py" not in r.text
    assert "abc123" in caplog.text  # the details stay in the server log


def test_bad_search_config_fails_at_startup(monkeypatch):
    from app.tools.patterns import default_provider

    monkeypatch.setenv("PATTERN_SEARCH", "nonsense")
    default_provider.cache_clear()
    try:
        with pytest.raises(ValueError, match="unknown search mode"):
            with TestClient(create_app(_RejectingAgent(KeyError("x")))):
                pass
    finally:
        default_provider.cache_clear()
