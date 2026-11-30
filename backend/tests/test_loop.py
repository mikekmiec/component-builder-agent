from types import SimpleNamespace

import pytest

from app.agent.loop import ComponentAgent, Session, SessionBusy
from app.agent.model import history_content
from app.tools.contracts import run_tool
from tests.conftest import (
    GOOD_COMPONENT,
    GOOD_DEMO,
    FakeModel,
    Step,
    collect,
    make_agent,
    text,
    tool_use,
    write,
)

COMPONENT = "components/counter-button.js"
DEMO = "demos/counter-button.html"


def _types(events):
    return [e["type"] for e in events]


async def test_text_answer(session):
    agent, _ = make_agent(Step(text("What should the component do?")))
    events = await collect(agent.send(session, "Make me a component"))
    assert _types(events) == ["text_delta", "turn_end"]
    assert events[-1]["status"] == "complete"
    assert [m["role"] for m in session.messages] == ["user", "assistant"]
    assert len(session.traces) == 1


async def test_parallel_writes_return_in_one_message_in_order(session):
    agent, model = make_agent(
        Step(write("t1", COMPONENT, GOOD_COMPONENT), write("t2", DEMO, GOOD_DEMO)),
        Step(text("Built <counter-button>.")),
    )
    events = await collect(agent.send(session, "a counter button"))
    workspace_events = [e for e in events if e["type"] == "workspace"]
    assert workspace_events[-1]["workspace"]["error_count"] == 0
    results = session.messages[2]
    assert [r["tool_use_id"] for r in results["content"]] == ["t1", "t2"]
    assert not any(r.get("is_error") for r in results["content"])
    assert model.requests[1][-1] is results


async def test_bad_path_goes_back_as_error(session):
    agent, _ = make_agent(
        Step(write("t1", "../../.bashrc", "echo hi")),
        Step(text("Let me use the right path.")),
    )
    await collect(agent.send(session, "go"))
    result = session.messages[2]["content"][0]
    assert result["is_error"] is True
    assert "not allowed" in result["content"]
    assert session.ctx.workspace.files == {}


def _built(session):
    run_tool("write_file", {"path": COMPONENT, "content": GOOD_COMPONENT}, session.ctx)
    run_tool("write_file", {"path": DEMO, "content": GOOD_DEMO}, session.ctx)


async def test_export_waits_for_approval(session):
    _built(session)
    agent, _ = make_agent(
        Step(text("Exporting."), tool_use("x1", "export_package", {"package_name": "kit"})),
        Step(text("Exported to kit/.")),
    )
    events = await collect(agent.send(session, "export it as kit"))
    confirm = events[-2]
    assert confirm["type"] == "confirmation_required"
    assert confirm["package_name"] == "kit"
    assert confirm["problems"] == []
    assert events[-1]["status"] == "awaiting_confirmation"
    assert not session.ctx.export_root.exists()  # nothing written yet

    with pytest.raises(SessionBusy):
        await collect(agent.send(session, "hello?"))

    events = await collect(agent.resolve(session, "x1", approved=True))
    assert (session.ctx.export_root / "kit" / COMPONENT).exists()
    assert events[-1]["status"] == "complete"
    assert session.pending is None
    assert [m["role"] for m in session.messages] == ["user", "assistant", "user", "assistant"]


async def test_declined_export_writes_nothing(session):
    _built(session)
    agent, _ = make_agent(
        Step(tool_use("x1", "export_package", {"package_name": "kit"})),
        Step(text("No problem.")),
    )
    await collect(agent.send(session, "export"))
    await collect(agent.resolve(session, "x1", approved=False))
    assert not session.ctx.export_root.exists()
    assert "declined" in session.messages[2]["content"][0]["content"]
    assert session.traces[-1].tool_calls[0].approved is False


async def test_approved_export_still_blocked_by_check_errors(session):
    run_tool(
        "write_file", {"path": COMPONENT, "content": GOOD_COMPONENT + "fetch('/x')\n"}, session.ctx
    )
    agent, _ = make_agent(
        Step(tool_use("x1", "export_package", {"package_name": "kit"})),
        Step(text("The checks are failing.")),
    )
    events = await collect(agent.send(session, "export"))
    assert events[-2]["problems"] == ["check errors in: counter-button"]
    events = await collect(agent.resolve(session, "x1", approved=True))
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["ok"] is False
    assert not session.ctx.export_root.exists()


async def test_api_error_rolls_back_to_last_checkpoint(session):
    agent, _ = make_agent(
        Step(write("t1", COMPONENT, GOOD_COMPONENT)),
        Step(text("partial"), error=RuntimeError("overloaded")),
    )
    events = await collect(agent.send(session, "build"))
    assert events[-2]["type"] == "error"
    assert events[-1]["status"] == "error"
    assert [m["role"] for m in session.messages] == ["user", "assistant", "user"]
    assert COMPONENT in session.ctx.workspace.files


async def _disconnect_at(gen, event_type):
    """Read events until `event_type`, then drop the stream like a closed tab."""
    seen = []
    async for event in gen:
        seen.append(event)
        if event["type"] == event_type:
            await gen.aclose()
            return seen
    raise AssertionError(f"no {event_type} event")


async def test_disconnect_mid_stream_rolls_back(session):
    agent, _ = make_agent(Step(text("Thinking about it")))
    await _disconnect_at(agent.send(session, "build"), "text_delta")
    assert session.messages == []
    assert session.traces[-1].status == "error"


async def test_disconnect_after_final_answer_keeps_it(session):
    agent, _ = make_agent(Step(text("Here's your component.")))
    await _disconnect_at(agent.send(session, "build"), "turn_end")
    assert [m["role"] for m in session.messages] == ["user", "assistant"]
    assert session.traces[-1].status == "complete"


async def test_disconnect_while_awaiting_export_keeps_the_pending_step(session):
    _built(session)
    agent, _ = make_agent(
        Step(
            write("w1", COMPONENT, GOOD_COMPONENT + "// v2\n"),
            tool_use("x1", "export_package", {"package_name": "kit"}),
        ),
        Step(text("Exported.")),
    )
    await _disconnect_at(agent.send(session, "update and export"), "confirmation_required")

    # The write ran, so its tool_use and the pending export must survive with it.
    assert session.ctx.workspace.files[COMPONENT].endswith("// v2\n")
    assert [m["role"] for m in session.messages] == ["user", "assistant"]
    assert session.pending is not None and "x1" in session.pending.awaiting

    # The user can still answer the card after reconnecting.
    events = await collect(agent.resolve(session, "x1", approved=True))
    assert events[-1]["status"] == "complete"
    assert (session.ctx.export_root / "kit" / COMPONENT).exists()
    assert [m["role"] for m in session.messages] == ["user", "assistant", "user", "assistant"]


async def test_error_on_first_step_drops_the_user_message(session):
    agent, _ = make_agent(Step(error=RuntimeError("boom")))
    await collect(agent.send(session, "build"))
    assert session.messages == []


async def test_max_tokens_tool_call_is_not_run(session):
    agent, _ = make_agent(Step(write("t1", COMPONENT, "class X extends"), stop_reason="max_tokens"))
    await collect(agent.send(session, "build"))
    assert session.ctx.workspace.files == {}
    result = session.messages[-1]["content"][0]
    assert result["is_error"] and result["tool_use_id"] == "t1"


async def test_step_limit(ctx):
    steps = [Step(tool_use(f"t{i}", "list_files", {})) for i in range(3)]
    agent = ComponentAgent(FakeModel(steps), max_steps=3)
    events = await collect(agent.send(Session(ctx=ctx), "go"))
    assert events[-1]["status"] == "step_limit"


def test_history_drops_declined_models_blocks_before_fallback():
    b = SimpleNamespace
    content = [
        b(type="thinking"),
        b(type="text", text="partial"),
        b(type="tool_use", id="x"),
        b(type="fallback"),
        b(type="thinking"),
        b(type="text", text="rest"),
        b(type="tool_use", id="y"),
    ]
    kept = history_content(content)
    assert [x.type for x in kept] == ["text", "fallback", "thinking", "text", "tool_use"]
    assert kept[-1].id == "y"
    no_fallback = [b(type="thinking"), b(type="text", text="hi")]
    assert history_content(no_fallback) is no_fallback


class _RecordingPatterns:
    """A pattern provider that records which thread each search ran on."""

    def __init__(self):
        self.threads: list[int] = []

    def search(self, query):
        import threading

        from app.retrieval import load_apg

        self.threads.append(threading.get_ident())
        return [p for p in load_apg() if p.pattern == "switch"][:2]


async def test_pattern_search_runs_off_the_event_loop_once(session):
    import threading

    patterns = _RecordingPatterns()
    session.ctx.patterns = patterns
    agent, _ = make_agent(
        Step(
            tool_use("s1", "search_patterns", {"query": "switch"}),
            tool_use("s2", "search_patterns", {"query": "switch"}),
        ),
        Step(text("Found it.")),
    )
    await collect(agent.send(session, "a switch"))
    # Prefetched once in a worker thread; both calls used that result.
    assert len(patterns.threads) == 1
    assert patterns.threads[0] != threading.get_ident()
    results = session.messages[2]["content"]
    assert [r.get("is_error") for r in results] == [None, None]
    assert "switch/" in results[0]["content"]


async def test_failed_prefetch_is_reported_by_the_tool_call(session):
    class Broken:
        def search(self, query):
            raise RuntimeError("index unavailable")

    session.ctx.patterns = Broken()
    agent, _ = make_agent(
        Step(tool_use("s1", "search_patterns", {"query": "switch"})),
        Step(text("Search failed.")),
    )
    await collect(agent.send(session, "a switch"))
    result = session.messages[2]["content"][0]
    assert result["is_error"] is True
    assert "index unavailable" in result["content"]


async def test_prefetched_results_do_not_outlive_their_step(session):
    agent, _ = make_agent(
        Step(tool_use("s1", "search_patterns", {"query": "switch"})),
        Step(text("Done.")),
    )
    await collect(agent.send(session, "a switch"))
    assert session.ctx.prefetched == {}
