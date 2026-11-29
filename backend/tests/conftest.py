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

# A form-associated control: the shape the prompt asks for.
FORM_TOGGLE = """\
const template = document.createElement('template');
template.innerHTML = `
  <style>
    button:focus-visible { outline: 2px solid currentColor; }
  </style>
  <button part="control" type="button" role="switch" aria-checked="false"><slot></slot></button>
`;

class FormToggle extends HTMLElement {
  static formAssociated = true;
  static observedAttributes = ['checked', 'disabled', 'required', 'value'];

  constructor() {
    super();
    this._internals = this.attachInternals();
    const root = this.attachShadow({ mode: 'open', delegatesFocus: true });
    root.append(template.content.cloneNode(true));
    this._button = this.shadowRoot.querySelector('button');
    this._button.addEventListener('click', () => {
      if (this._formDisabled || this.disabled) return;
      this.checked = !this.checked;
      this.dispatchEvent(new Event('change', { bubbles: true, composed: true }));
    });
    this._formDisabled = false;
  }

  connectedCallback() {
    if (this._defaultChecked === undefined) this._defaultChecked = this.checked;
    this._sync();
  }

  attributeChangedCallback() { this._sync(); }

  get checked() { return this.hasAttribute('checked'); }
  set checked(v) { this.toggleAttribute('checked', Boolean(v)); }
  get disabled() { return this.hasAttribute('disabled'); }
  set disabled(v) { this.toggleAttribute('disabled', Boolean(v)); }
  get required() { return this.hasAttribute('required'); }
  set required(v) { this.toggleAttribute('required', Boolean(v)); }
  get value() { return this.getAttribute('value') ?? 'on'; }
  set value(v) { this.setAttribute('value', String(v)); }
  get name() { return this.getAttribute('name') ?? ''; }
  set name(v) { this.setAttribute('name', String(v)); }
  get form() { return this._internals.form; }
  get validity() { return this._internals.validity; }
  checkValidity() { return this._internals.checkValidity(); }
  reportValidity() { return this._internals.reportValidity(); }

  formResetCallback() { this.checked = this._defaultChecked ?? false; }
  formDisabledCallback(disabled) { this._formDisabled = disabled; this._sync(); }
  formStateRestoreCallback(state) { this.checked = state === this.value; }

  _sync() {
    if (!this._button) return;
    this._button.setAttribute('aria-checked', String(this.checked));
    this._button.disabled = this.disabled || this._formDisabled;
    this._internals.setFormValue(this.checked ? this.value : null);
    if (this.required && !this.checked) {
      const message = 'Turn this on to continue.';
      this._internals.setValidity({ valueMissing: true }, message, this._button);
    } else {
      this._internals.setValidity({});
    }
  }
}

if (!customElements.get('form-toggle')) {
  customElements.define('form-toggle', FormToggle);
}
"""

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
