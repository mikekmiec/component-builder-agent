"""The model boundary.

The agent loop depends on this small streaming interface rather than on
the Anthropic SDK directly, so tests and offline evals can run the loop
against a scripted model with no API calls.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol

from anthropic import AsyncAnthropic

MODEL = "claude-opus-5-5"
MAX_TOKENS = 64000
EFFORT = "medium"

# Server-side refusal fallback: if a safety classifier declines a request,
# the API re-runs it on a fallback model chosen by refusal category.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass
class TextDelta:
    text: str


@dataclass
class StepDone:
    content: list[Any]  # content blocks, passed back to the API unchanged
    stop_reason: str | None
    model: str
    usage: Usage


StepEvent = TextDelta | StepDone


class InvalidToolJSON(Exception):
    """The model streamed tool input the SDK couldn't parse at all."""


class ModelClient(Protocol):
    def stream_step(
        self, *, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]
    ) -> AsyncIterator[StepEvent]: ...


class AnthropicModel:
    def __init__(self, client: AsyncAnthropic | None = None, model: str = MODEL):
        self.client = client or AsyncAnthropic()
        self.model = model

    async def stream_step(self, *, system, tools, messages):
        try:
            async with self.client.beta.messages.stream(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=system,
                tools=tools,
                messages=messages,
                output_config={"effort": EFFORT},
                betas=[FALLBACK_BETA],
                fallbacks="default",
                # Each step resends the system prompt, tools, and the growing
                # history; automatic caching bills that prefix at cache rates.
                cache_control={"type": "ephemeral"},
            ) as stream:
                async for event in stream:
                    if event.type == "text":
                        yield TextDelta(event.text)
                message = await stream.get_final_message()
        except ValueError as e:
            # With eager_input_streaming the SDK raises ValueError for tool
            # JSON it can't parse. API errors are not ValueError and propagate.
            raise InvalidToolJSON(str(e)) from e

        u = message.usage
        yield StepDone(
            content=list(message.content),
            stop_reason=message.stop_reason,
            model=message.model,
            usage=Usage(
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read_input_tokens=u.cache_read_input_tokens or 0,
                cache_creation_input_tokens=u.cache_creation_input_tokens or 0,
            ),
        )


# Blocks that must not be echoed back when they precede a mid-output
# fallback boundary (they came from the model that declined).
_PRE_FALLBACK_DROP = {"thinking", "redacted_thinking", "tool_use", "server_tool_use"}


def history_content(content: list[Any]) -> list[Any]:
    """The assistant content to append to the history.

    Normally the response unchanged: the API validates replayed thinking
    blocks, so history must be append-only. After a mid-output refusal
    fallback, thinking and tool-use blocks from before the last `fallback`
    block are dropped (the declined model's work); the fallback block itself
    stays where it is, because the API uses its position for validation.
    """
    boundary = max((i for i, b in enumerate(content) if b.type == "fallback"), default=-1)
    if boundary < 0:
        return content
    return [b for i, b in enumerate(content) if i >= boundary or b.type not in _PRE_FALLBACK_DROP]
