"""HTTP API. Agent output streams to the browser as Server-Sent Events.

    POST /api/sessions                                  start a session
    GET  /api/sessions/{id}                             workspace, pending export, traces
    POST /api/sessions/{id}/messages                    send a message (SSE)
    POST /api/sessions/{id}/confirmations/{tool_use_id} approve or decline an export (SSE)

Run with:  uv run uvicorn app.main:app --reload
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agent.loop import (
    ComponentAgent,
    Event,
    ExportPending,
    RequestRunning,
    Session,
    SessionBusy,
    encode_sse,
)
from app.observability import TraceSink
from app.tools.patterns import default_provider

MAX_SESSIONS = 500

logger = logging.getLogger(__name__)

# Client-safe text for each way a stream can be rejected after it starts. The
# text is picked by exception type and never built from the exception, so
# nothing internal can reach the client (CodeQL py/stack-trace-exposure).
REJECTIONS: tuple[tuple[type[Exception], str], ...] = (
    (RequestRunning, "A request is already running for this session."),
    (ExportPending, "Approve or decline the pending export first."),
    (KeyError, "That export is no longer waiting for a decision."),
)
REJECTION_FALLBACK = "This request couldn't be started. Please retry."


def rejection_message(error: Exception) -> str:
    for kind, message in REJECTIONS:
        if isinstance(error, kind):
            return message
    return REJECTION_FALLBACK


class SessionStore:
    """In-memory, bounded, least-recently-used. A stand-in for Redis or a
    database; sessions are lost on restart."""

    def __init__(self, capacity: int = MAX_SESSIONS):
        self.capacity = capacity
        self._sessions: OrderedDict[str, Session] = OrderedDict()

    def create(self) -> Session:
        session = Session()
        self._sessions[session.id] = session
        while len(self._sessions) > self.capacity:
            self._sessions.popitem(last=False)
        return session

    def get(self, session_id: str) -> Session:
        session = self._sessions.get(session_id)
        if session is None:
            raise HTTPException(404, "session not found")
        self._sessions.move_to_end(session_id)
        return session


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


class DecisionIn(BaseModel):
    approved: bool


def _default_agent() -> ComponentAgent:
    from app.agent.model import AnthropicModel

    trace_dir = os.environ.get("TRACE_DIR", str(Path(__file__).parent.parent / "traces"))
    return ComponentAgent(AnthropicModel(), traces=TraceSink(Path(trace_dir) / "turns.jsonl"))


def create_app(agent: ComponentAgent | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Build the shared pattern index before serving, so a bad
        # PATTERN_SEARCH fails at launch, and dense mode's embedding (and its
        # first model download) doesn't land on the first user's request.
        await asyncio.to_thread(default_provider)
        yield

    app = FastAPI(title="Component Builder Agent", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=os.environ.get("FRONTEND_ORIGIN", "http://localhost:3000").split(","),
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )
    store = SessionStore()
    state: dict[str, ComponentAgent] = {}

    def get_agent() -> ComponentAgent:
        # Built lazily so importing the app (tests, tooling) needs no API key.
        if "agent" not in state:
            state["agent"] = agent or _default_agent()
        return state["agent"]

    def stream(events: AsyncIterator[Event]) -> StreamingResponse:
        async def body():
            try:
                # aclosing: when the client disconnects, the agent's stream is
                # closed (and rolled back) right away, not whenever it's collected.
                async with aclosing(events) as stream_events:
                    async for event in stream_events:
                        yield encode_sse(event)
            except (SessionBusy, KeyError) as e:
                # Lost a race with a concurrent request on this session. The
                # details go to the server log; the client gets fixed text.
                logger.info("stream rejected: %r", e)
                yield encode_sse({"type": "error", "message": rejection_message(e)})
                yield encode_sse({"type": "turn_end", "status": "rejected", "trace": None})

        return StreamingResponse(
            body(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def session_view(session: Session) -> dict:
        pending = None
        if session.pending:
            tool_use_id, call = next(iter(session.pending.awaiting.items()))
            pending = get_agent().confirmation_event(session, tool_use_id, call)
        return {
            "id": session.id,
            "workspace": session.ctx.workspace.snapshot(),
            "pending_confirmation": pending,
            "traces": [t.summary() for t in session.traces],
        }

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.post("/api/sessions")
    def create_session() -> dict:
        return session_view(store.create())

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: str) -> dict:
        return session_view(store.get(session_id))

    @app.get("/api/sessions/{session_id}/traces")
    def get_traces(session_id: str) -> list[dict]:
        return [t.to_dict() for t in store.get(session_id).traces]

    @app.post("/api/sessions/{session_id}/messages")
    def post_message(session_id: str, body: MessageIn) -> StreamingResponse:
        session = store.get(session_id)
        if session.lock.locked():
            raise HTTPException(409, "a request is already running for this session")
        if session.pending:
            raise HTTPException(409, "approve or decline the pending export first")
        return stream(get_agent().send(session, body.text))

    @app.post("/api/sessions/{session_id}/confirmations/{tool_use_id}")
    def post_decision(session_id: str, tool_use_id: str, body: DecisionIn) -> StreamingResponse:
        session = store.get(session_id)
        if session.lock.locked():
            raise HTTPException(409, "a request is already running for this session")
        if session.pending is None or tool_use_id not in session.pending.awaiting:
            raise HTTPException(404, "no pending confirmation with that id")
        return stream(get_agent().resolve(session, tool_use_id, body.approved))

    return app


app = create_app()
