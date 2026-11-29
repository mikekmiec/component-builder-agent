"""A scripted model, so the agent loop and API can be tested with no API calls."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.loop import ComponentAgent, Session
from app.agent.model import StepDone, TextDelta, Usage
from app.tools.contracts import ToolContext

GOOD_COMPONENT = """\
const template = document.createElement('template');
template.innerHTML = `
  <style>
    button { font: inherit; }
    button:focus-visible { outline: 2px solid currentColor; }
  </style>
  <button part="button" type="button"><slot></slot></button>
`;

class CounterButton extends HTMLElement {
  static observedAttributes = ['count'];
  constructor() {
    super();
    this.attachShadow({ mode: 'open' }).append(template.content.cloneNode(true));
    this.shadowRoot.querySelector('button').addEventListener('click', () => {
      this.count += 1;
      this.dispatchEvent(new Event('change', { bubbles: true, composed: true }));
    });
  }
  get count() { return Number(this.getAttribute('count') ?? 0); }
  set count(v) { this.setAttribute('count', String(v)); }
}

if (!customElements.get('counter-button')) {
  customElements.define('counter-button', CounterButton);
}
"""

GOOD_DEMO = "<counter-button>Clicks</counter-button>\n"

GOOD_TYPES = """\
export declare class CounterButton extends HTMLElement {
  /** Number of clicks so far. Reflects the `count` attribute. */
  count: number;
  addEventListener<K extends keyof HTMLElementEventMap>(
    type: K,
    listener: (this: CounterButton, ev: HTMLElementEventMap[K]) => void,
    options?: boolean | AddEventListenerOptions,
  ): void;
}

declare global {
  interface HTMLElementTagNameMap {
    "counter-button": CounterButton;
  }
}
"""


def text(t: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=t)


def tool_use(id: str, name: str, input: Any) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=id, name=name, input=input)


def write(id: str, path: str, content: str) -> SimpleNamespace:
    return tool_use(id, "write_file", {"path": path, "content": content})


class Step:
    def __init__(self, *blocks, stop_reason: str | None = None, error: Exception | None = None):
        self.blocks = list(blocks)
        self.error = error
        if stop_reason is None:
            stop_reason = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
        self.stop_reason = stop_reason


class FakeModel:
    """Replays a fixed list of steps and records what it was sent."""

    def __init__(self, steps: list[Step]):
        self.steps = list(steps)
        self.requests: list[list[dict[str, Any]]] = []

    async def stream_step(self, *, system, tools, messages):
        self.requests.append(list(messages))
        step = self.steps.pop(0)
        for b in step.blocks:
            if b.type == "text":
                yield TextDelta(b.text)
        if step.error:
            raise step.error
        yield StepDone(
            content=step.blocks,
            stop_reason=step.stop_reason,
            model="claude-opus-5-5",
            usage=Usage(input_tokens=1000, output_tokens=100),
        )


async def collect(gen) -> list[dict[str, Any]]:
    return [event async for event in gen]


@pytest.fixture
def ctx(tmp_path) -> ToolContext:
    return ToolContext(export_root=tmp_path / "exports")


@pytest.fixture
def session(ctx) -> Session:
    return Session(ctx=ctx)


def make_agent(*steps: Step) -> tuple[ComponentAgent, FakeModel]:
    model = FakeModel(list(steps))
    return ComponentAgent(model), model
