"""The agent loop: a hand-written, streaming tool-use loop with a confirmation gate.

One request (a user message, or an approve/decline decision) runs the
loop until the model answers, asks for confirmation, refuses, or runs out
of steps. Each concern is handled in one visible place:

- streaming: model text and tool activity are yielded as events, which
  the API layer sends to the browser over SSE
- human-in-the-loop: action tools (export) are never run inline. The loop
  stops with `awaiting_confirmation`, and resumes when the user
  approves or declines that call. A decline goes back to the model as a
  normal tool result, so it can adapt
- validation: every tool input is checked against its contract before it
  runs; bad input becomes an `is_error` result the model can fix
- step budget: at most `max_steps` model calls per request
- consistency: the history is checkpointed after each complete step. If
  the API fails or the client disconnects, the history rolls back to the
  last checkpoint, so it never ends in a tool call without a result
- tracing: every model and tool call is recorded in a TurnTrace
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

from app.agent.model import (
    InvalidToolJSON,
    ModelClient,
    StepDone,
    TextDelta,
    history_content,
)
from app.agent.prompts import system_prompt
from app.observability import ModelCallTrace, ToolCallTrace, TraceSink, TurnTrace, cost_usd
from app.tools.contracts import (
    TOOLS,
    SideEffect,
    ToolContext,
    ToolError,
    export_preview,
    prefetch_searches,
    run_tool,
    tool_definitions,
)

MAX_STEPS = 16
MAX_JSON_RETRIES = 2
RESULT_PREVIEW_CHARS = 400

Event = dict[str, Any]


class SessionBusy(Exception):
    """A request arrived while another is running, or while a confirmation
    is pending."""


class RequestRunning(SessionBusy):
    """Another request is already running for this session."""


class ExportPending(SessionBusy):
    """An export is waiting on the user's approve or decline decision."""


@dataclass
class PendingStep:
    """A model step whose tool calls are partly waiting on the user."""

    order: list[str]  # tool_use ids, in the order the model made them
    results: dict[str, dict[str, Any]]  # tool_use id -> finished tool_result
    awaiting: dict[str, dict[str, Any]]  # tool_use id -> {"name", "input"}


@dataclass
class Session:
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    messages: list[dict[str, Any]] = field(default_factory=list)
    ctx: ToolContext = field(default_factory=ToolContext)
    pending: PendingStep | None = None
    traces: list[TurnTrace] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


class ComponentAgent:
    def __init__(
        self,
        model: ModelClient,
        traces: TraceSink | None = None,
        max_steps: int = MAX_STEPS,
    ):
        self.model = model
        self.sink = traces or TraceSink(None)
        self.max_steps = max_steps
        self.tools = tool_definitions()

    # --- public entry points --------------------------------------------------------

    async def send(self, session: Session, text: str) -> AsyncIterator[Event]:
        """Run one user message to completion, yielding events."""
        if session.lock.locked():
            raise RequestRunning("a request is already running for this session")
        if session.pending:
            raise ExportPending("approve or decline the pending export first")
        async with session.lock:
            trace = TurnTrace(session_id=session.id, kind="message")
            session.messages.append({"role": "user", "content": text})
            # aclosing: closing this stream (a disconnect) closes the inner
            # generators now, so rollback finishes before the lock is released.
            async with aclosing(
                self._guarded(session, trace, checkpoint=len(session.messages) - 1)
            ) as events:
                async for event in events:
                    yield event

    async def resolve(
        self, session: Session, tool_use_id: str, approved: bool
    ) -> AsyncIterator[Event]:
        """Apply the user's decision on a pending action and resume."""
        if session.lock.locked():
            raise RequestRunning("a request is already running for this session")
        pending = session.pending
        if pending is None or tool_use_id not in pending.awaiting:
            raise KeyError(tool_use_id)
        async with session.lock:
            trace = TurnTrace(session_id=session.id, kind="confirmation")
            call = pending.awaiting.pop(tool_use_id)
            # Run and commit the decision before yielding anything, so a
            # client disconnect can't leave a half-applied state.
            result, events = self._run_call(
                session, trace, tool_use_id, call["name"], call["input"], approved=approved
            )
            pending.results[tool_use_id] = result
            if not pending.awaiting:
                self._append_results(session, pending)
                session.pending = None
            for event in events:
                yield event
            if session.pending:
                # Several actions in one step: ask about the next one.
                next_id, next_call = next(iter(pending.awaiting.items()))
                yield self.confirmation_event(session, next_id, next_call)
                trace.finish("awaiting_confirmation")
                yield self._turn_end(session, trace)
                return
            async with aclosing(
                self._guarded(session, trace, checkpoint=len(session.messages))
            ) as events:
                async for event in events:
                    yield event

    # --- the loop -------------------------------------------------------------------

    async def _guarded(self, session: Session, trace: TurnTrace, checkpoint: int):
        """Run the loop; on any failure, roll back to the last checkpoint."""
        state = {"checkpoint": checkpoint}
        try:
            async with aclosing(self._loop(session, trace, state)) as events:
                async for event in events:
                    yield event
        except BaseException as e:
            # API error, cancelled request, or client disconnect. Drop the
            # incomplete step so the history stays valid for the next call.
            # A committed step is behind the checkpoint and survives, and so
            # does a pending export: it's only set once its step is committed
            # (the other tools in that step have already run).
            del session.messages[state["checkpoint"] :]
            if trace.status == "running":
                # A disconnect while the final turn_end was being delivered
                # doesn't turn a finished turn into an error.
                trace.finish("error")
            self._record(session, trace)
            if isinstance(e, Exception):
                yield {"type": "error", "message": "The builder hit an error. Please retry."}
                yield {"type": "turn_end", "status": "error", "trace": trace.summary()}
                return
            raise

    async def _loop(self, session: Session, trace: TurnTrace, state: dict[str, int]):
        system = system_prompt()
        for _ in range(self.max_steps):
            done = None
            for attempt in range(MAX_JSON_RETRIES + 1):
                t0 = time.perf_counter()
                try:
                    # Closed with the loop, so a disconnect ends the API stream too.
                    async with aclosing(
                        self.model.stream_step(
                            system=system, tools=self.tools, messages=session.messages
                        )
                    ) as step_events:
                        async for ev in step_events:
                            if isinstance(ev, TextDelta):
                                yield {"type": "text_delta", "text": ev.text}
                            elif isinstance(ev, StepDone):
                                done = ev
                    break
                except InvalidToolJSON:
                    # No tool_use id to answer, so re-issue the step. Tell the
                    # client to discard the text it streamed for this step.
                    if attempt == MAX_JSON_RETRIES:
                        raise
                    yield {"type": "text_reset"}
            assert done is not None
            trace.model_calls.append(
                ModelCallTrace(
                    model=done.model,
                    stop_reason=done.stop_reason,
                    latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                    input_tokens=done.usage.input_tokens,
                    output_tokens=done.usage.output_tokens,
                    cache_read_input_tokens=done.usage.cache_read_input_tokens,
                    cache_creation_input_tokens=done.usage.cache_creation_input_tokens,
                    cost_usd=cost_usd(done.model, done.usage),
                )
            )

            content = history_content(done.content)
            tool_uses = [b for b in content if b.type == "tool_use"]
            if content:
                # Empty assistant turns (a refusal before any output) are
                # rejected on the next request, so they're skipped.
                session.messages.append({"role": "assistant", "content": content})

            if done.stop_reason in ("refusal", "max_tokens") or (
                tool_uses and done.stop_reason != "tool_use"
            ):
                # A refusal or max_tokens can cut a tool call off mid-input:
                # never run it, but every tool_use needs a result.
                if tool_uses:
                    session.messages.append(
                        {
                            "role": "user",
                            "content": [
                                _error_result(b.id, f"Not run: stop_reason={done.stop_reason}.")
                                for b in tool_uses
                            ],
                        }
                    )
                state["checkpoint"] = len(session.messages)  # the turn is final
                status = "refused" if done.stop_reason == "refusal" else "complete"
                if done.stop_reason == "refusal":
                    yield {
                        "type": "text_delta",
                        "text": "\n\nI can't help with that request.",
                    }
                trace.finish(status)
                yield self._turn_end(session, trace)
                return

            if done.stop_reason == "pause_turn":
                continue

            if done.stop_reason != "tool_use":
                state["checkpoint"] = len(session.messages)  # the final answer is in
                trace.finish("complete")
                yield self._turn_end(session, trace)
                return

            # Announce, run, commit, then report. Tools run without a yield
            # in between, so their side effects and the history commit
            # together; a disconnect before this point rolls back cleanly.
            for block in tool_uses:
                yield _tool_call_event(block.id, block.name, block.input)
            # Slow, side-effect-free work goes off the event loop first.
            await prefetch_searches(session.ctx, [(b.name, b.input) for b in tool_uses])
            pending = PendingStep(order=[b.id for b in tool_uses], results={}, awaiting={})
            events: list[Event] = []
            for block in tool_uses:
                spec = TOOLS.get(block.name)
                if spec is not None and spec.side_effect is SideEffect.ACTION:
                    pending.awaiting[block.id] = {"name": block.name, "input": block.input}
                    continue
                result, call_events = self._run_call(
                    session, trace, block.id, block.name, block.input
                )
                pending.results[block.id] = result
                events.extend(call_events)
            session.ctx.prefetched.clear()  # results are for this step only

            if pending.awaiting:
                # Committed: the tool_use stays in the history, waiting on the
                # user's decision, and the other tools' side effects are done.
                session.pending = pending
            else:
                self._append_results(session, pending)
            state["checkpoint"] = len(session.messages)
            for event in events:
                yield event

            if pending.awaiting:
                next_id, next_call = next(iter(pending.awaiting.items()))
                yield self.confirmation_event(session, next_id, next_call)  # one at a time
                trace.finish("awaiting_confirmation")
                yield self._turn_end(session, trace)
                return

        trace.finish("step_limit")
        yield {
            "type": "text_delta",
            "text": "\n\nI ran out of steps for this request. Tell me what to focus on next.",
        }
        yield self._turn_end(session, trace)

    # --- tools ----------------------------------------------------------------------

    def _run_call(
        self,
        session: Session,
        trace: TurnTrace,
        tool_use_id: str,
        name: str,
        raw_input: Any,
        approved: bool | None = None,
    ) -> tuple[dict[str, Any], list[Event]]:
        """Run one tool call (or record a declined one). Returns the
        tool_result block for the model and the events for the client."""
        spec = TOOLS.get(name)
        side_effect = spec.side_effect.value if spec else "unknown"
        t0 = time.perf_counter()
        changed = False
        error = None
        content = ""
        if approved is False:
            content = (
                "The user declined this export, so nothing was written. "
                "Don't retry unless they ask."
            )
        else:
            try:
                out = run_tool(name, raw_input, session.ctx)
                content, changed = out.content, out.workspace_changed
            except ToolError as e:
                error = str(e)
            except Exception as e:  # noqa: BLE001 - provider failures go back to the model
                error = f"{type(e).__name__}: {e}"
        latency = round((time.perf_counter() - t0) * 1000, 1)

        trace.tool_calls.append(
            ToolCallTrace(
                tool_use_id=tool_use_id,
                name=name,
                side_effect=side_effect,
                input=raw_input,
                ok=error is None,
                latency_ms=latency,
                approved=approved,
                error=error,
            )
        )
        result = (
            _error_result(tool_use_id, f"Error: {error}")
            if error
            else {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
        )
        events: list[Event] = []
        if approved is not None:
            events.append(_tool_call_event(tool_use_id, name, raw_input))
        events.append(
            {
                "type": "tool_result",
                "id": tool_use_id,
                "name": name,
                "ok": error is None,
                "approved": approved,
                "preview": (error or content)[:RESULT_PREVIEW_CHARS],
                "latency_ms": latency,
            }
        )
        if changed:
            events.append({"type": "workspace", "workspace": session.ctx.workspace.snapshot()})
        return result, events

    def _append_results(self, session: Session, pending: PendingStep) -> None:
        # All results go back in one user message, in the model's order
        # (splitting parallel results across messages degrades tool use).
        session.messages.append(
            {"role": "user", "content": [pending.results[i] for i in pending.order]}
        )

    # --- events ---------------------------------------------------------------------

    def confirmation_event(self, session: Session, tool_use_id: str, call: dict) -> Event:
        return {
            "type": "confirmation_required",
            "id": tool_use_id,
            "name": call["name"],
            "input": call["input"],
            **export_preview(session.ctx, call["input"]),
        }

    def _turn_end(self, session: Session, trace: TurnTrace) -> Event:
        self._record(session, trace)
        return {"type": "turn_end", "status": trace.status, "trace": trace.summary()}

    def _record(self, session: Session, trace: TurnTrace) -> None:
        if trace not in session.traces:
            session.traces.append(trace)
            self.sink.write(trace)


def _tool_call_event(tool_use_id: str, name: str, raw_input: Any) -> Event:
    spec = TOOLS.get(name)
    return {
        "type": "tool_call",
        "id": tool_use_id,
        "name": name,
        "input": raw_input,
        "side_effect": spec.side_effect.value if spec else "unknown",
    }


def _error_result(tool_use_id: str, message: str) -> dict[str, Any]:
    return {"type": "tool_result", "tool_use_id": tool_use_id, "content": message, "is_error": True}


def encode_sse(event: Event) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event, default=str)}\n\n"
