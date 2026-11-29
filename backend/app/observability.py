"""Per-turn traces: every model call and tool call, with latency, tokens, and cost.

Traces are the raw material for debugging, the eval graders, and cost
monitoring. They hold tool names, inputs (including the file contents
the agent wrote), and outcomes, but not the user's chat text.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.agent.model import Usage

# USD per million tokens (input, output). Cache reads bill at 0.1x input,
# 5-minute cache writes at 1.25x. Update when pricing changes.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-sonnet-5-5": (2.00, 10.00),
}
DEFAULT_PRICE = PRICES["claude-opus-5-5"]


def cost_usd(model: str, usage: Usage) -> float:
    in_price, out_price = PRICES.get(model, DEFAULT_PRICE)
    return (
        usage.input_tokens * in_price
        + usage.cache_read_input_tokens * in_price * 0.1
        + usage.cache_creation_input_tokens * in_price * 1.25
        + usage.output_tokens * out_price
    ) / 1_000_000


@dataclass
class ModelCallTrace:
    model: str
    stop_reason: str | None
    latency_ms: float
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int
    cache_creation_input_tokens: int
    cost_usd: float


@dataclass
class ToolCallTrace:
    tool_use_id: str
    name: str
    side_effect: str
    input: Any
    ok: bool
    latency_ms: float
    approved: bool | None = None  # None: no approval needed
    error: str | None = None


@dataclass
class TurnTrace:
    session_id: str
    kind: str  # "message" or "confirmation"
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    status: str = "running"
    model_calls: list[ModelCallTrace] = field(default_factory=list)
    tool_calls: list[ToolCallTrace] = field(default_factory=list)
    latency_ms: float = 0.0
    _t0: float = field(default_factory=time.perf_counter, repr=False)

    @property
    def cost_usd(self) -> float:
        return round(sum(c.cost_usd for c in self.model_calls), 6)

    def finish(self, status: str) -> None:
        self.status = status
        self.latency_ms = round((time.perf_counter() - self._t0) * 1000, 1)

    def summary(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "model_calls": len(self.model_calls),
            "tool_calls": len(self.tool_calls),
            "input_tokens": sum(c.input_tokens for c in self.model_calls),
            "output_tokens": sum(c.output_tokens for c in self.model_calls),
            "cost_usd": self.cost_usd,
            "latency_ms": self.latency_ms,
        }

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("_t0", None)
        data["cost_usd"] = self.cost_usd
        return data


class TraceSink:
    """Appends finished traces to a JSONL file. Swap for OpenTelemetry or
    Langfuse in production; the TurnTrace shape maps onto spans directly."""

    def __init__(self, path: Path | None):
        self.path = path

    def write(self, trace: TurnTrace) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(trace.to_dict()) + "\n")
