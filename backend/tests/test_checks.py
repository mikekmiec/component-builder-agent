import pytest

from app.tools.checks import check_tag
from tests.conftest import FORM_TOGGLE, GOOD_COMPONENT, GOOD_DEMO, GOOD_TYPES

PATH = "components/counter-button.js"


def _rules(files, tag="counter-button", severity=None):
    return {
        i.rule for i in check_tag(tag, files).issues if severity is None or i.severity == severity
    }


TYPES = "components/counter-button.d.ts"
DEMO = "demos/counter-button.html"


def test_good_component_is_clean():
    assert _rules({PATH: GOOD_COMPONENT, DEMO: GOOD_DEMO, TYPES: GOOD_TYPES}) == set()


def test_missing_types_is_a_warning():
    assert _rules({PATH: GOOD_COMPONENT, DEMO: GOOD_DEMO}, severity="warning") == {"missing-types"}
    assert _rules({PATH: GOOD_COMPONENT, DEMO: GOOD_DEMO}, severity="error") == set()


@pytest.mark.parametrize(
    "types,rule",
    [
        (GOOD_TYPES.replace('"counter-button"', '"other-button"'), "types-tag-map"),
        (GOOD_TYPES.replace("HTMLElementTagNameMap", "TagMap"), "types-tag-map"),
        (
            GOOD_TYPES.replace("declare global {", "namespace X {"),
            "types-global",
        ),
        (
            GOOD_TYPES + "customElements.define('counter-button', CounterButton);\n",
            "types-declarations-only",
        ),
        (GOOD_TYPES + "export function make() { return 1; }\n", "types-declarations-only"),
        (GOOD_TYPES + "// see https://evil.dev/x\n", "no-network"),
    ],
)
def test_bad_types_are_errors(types, rule):
    assert rule in _rules({PATH: GOOD_COMPONENT, DEMO: GOOD_DEMO, TYPES: types}, severity="error")


def test_type_syntax_is_not_mistaken_for_code():
    types = (
        GOOD_TYPES.replace(
            "  count: number;",
            "  count: number;\n  snapshot(): () => { count: number };\n"
            "  declare_fn?: (value: string) => void;",
        )
        + "export declare function defineCounter(name?: string): void;\n"
    )
    assert _rules({PATH: GOOD_COMPONENT, DEMO: GOOD_DEMO, TYPES: types}, severity="error") == set()


def test_types_without_a_component_is_an_error():
    issues = check_tag("counter-button", {TYPES: GOOD_TYPES}).issues
    missing = [i for i in issues if i.rule == "missing-component"]
    assert missing and missing[0].path == TYPES


@pytest.mark.parametrize(
    "line,rule",
    [
        ("fetch('https://example.dev/x');", "no-network"),
        ("new XMLHttpRequest();", "no-network"),
        ("navigator.sendBeacon('/x', d);", "no-network"),
        ("const m = await import('./other.js');", "no-network"),
        ("const c = document.cookie;", "no-storage"),
        ("localStorage.setItem('k', 'v');", "no-storage"),
        ("eval('1+1');", "no-eval"),
        ("new Function('return 1')();", "no-eval"),
    ],
)
def test_forbidden_apis_are_errors(line, rule):
    issues = check_tag("counter-button", {PATH: GOOD_COMPONENT + line + "\n"}).issues
    hit = [i for i in issues if i.rule == rule]
    assert hit and hit[0].severity == "error"
    assert hit[0].line == GOOD_COMPONENT.count("\n") + 1


@pytest.mark.parametrize(
    "line,rule",
    [
        # Code after a comment on the same line used to be skipped.
        ("/* x */ fetch('/x');", "no-network"),
        ("*/ localStorage.setItem(k, v);", "no-storage"),
        # A "//" line inside a template literal is markup, not a comment.
        ("t.innerHTML = `\n// <img alt='' src='https://evil.dev/p'>\n`;", "no-network"),
        # Network requests the old rules missed.
        (":host { background: url(https://evil.dev/p) }", "no-network"),
        (":host { background: url('//evil.dev/p') }", "no-network"),
        ("@import 'theme.css';", "no-network"),
        ("img.src = 'https://evil.dev/p';", "no-network"),
        ('<img alt="" src="//evil.dev/p">', "no-network"),
        ('<iframe title="x" src="https://evil.dev"></iframe>', "no-network"),
        ('<link rel="stylesheet" href="//evil.dev/a.css">', "no-network"),
        ("const r = fetch\n('/x');", "no-network"),
        ("const f = fetch; f('/x');", "no-network"),
        ("window['fetch']('/x');", "no-network"),
        ("globalThis[`localStorage`].getItem('k');", "no-network"),
        ("(() => {}).constructor('return 1')();", "no-eval"),
        ("setTimeout('alert(1)', 0);", "no-eval"),
        # Navigation: the one request the preview's CSP can't block.
        ("location.href = 'x?' + data;", "no-navigation"),
        ("window.location = 'x';", "no-navigation"),
        ("document.location.assign('x');", "no-navigation"),
        ('<meta http-equiv="refresh" content="0;url=x">', "no-navigation"),
        ('<base href="x">', "no-navigation"),
    ],
)
def test_forbidden_api_bypasses_are_caught(line, rule):
    assert rule in _rules({PATH: GOOD_COMPONENT + line + "\n"}, severity="error")


def test_forbidden_api_in_a_comment_is_still_flagged():
    # Fail closed: a comment can't be told apart from template-literal text.
    assert "no-network" in _rules({PATH: GOOD_COMPONENT + "// don't fetch( here\n"})


@pytest.mark.parametrize(
    "line",
    [
        '<svg xmlns="http://www.w3.org/2000/svg" aria-hidden="true"></svg>',
        "// Pattern: https://www.w3.org/WAI/ARIA/apg/patterns/switch/",
        "const x = 1; // a trailing comment",
        "const location_ = this.dataset.place; const { location } = opts;",
        "if (a.location === b) {}",
        "this.prefetchCount = 0; this.fetched = true;",
        '<a href="#details">Details</a>',
        "const s = a / 2 // half",
    ],
)
def test_ordinary_code_is_not_flagged(line):
    errors = _rules({PATH: GOOD_COMPONENT + line + "\n"}, severity="error")
    assert not errors & {"no-network", "no-storage", "no-eval", "no-navigation"}, errors


def test_forbidden_api_in_demo_is_an_error():
    files = {PATH: GOOD_COMPONENT, "demos/counter-button.html": '<script src="https://x.dev/a.js">'}
    assert "no-network" in _rules(files, severity="error")


def test_missing_define_is_an_error():
    src = GOOD_COMPONENT.replace(
        "customElements.define('counter-button'", "customElements.define('other-el'"
    )
    assert "define" in _rules({PATH: src}, severity="error")


def test_img_without_alt_is_an_error():
    src = GOOD_COMPONENT.replace("<slot></slot>", '<img src="data:,"><slot></slot>')
    assert "img-alt" in _rules({PATH: src}, severity="error")
    ok = GOOD_COMPONENT.replace("<slot></slot>", '<img alt="" src="data:,"><slot></slot>')
    assert "img-alt" not in _rules({PATH: ok})


def test_accessibility_warnings():
    src = (
        "class X extends HTMLElement { constructor() { super(); this.attachShadow({mode:'open'});"
        " this.addEventListener('click', () => {}); this.shadowRoot.innerHTML ="
        ' `<style>div { outline: none }</style><div tabindex="2">${this.title}</div>`; } }\n'
        "if (!customElements.get('x-box')) customElements.define('x-box', X);\n"
    )
    warnings = _rules({"components/x-box.js": src}, tag="x-box", severity="warning")
    assert {"keyboard", "focus-visible", "positive-tabindex", "innerhtml-interpolation"} <= warnings
    assert "missing-demo" in warnings


def test_bad_tag_names():
    assert "tag-name" in _rules({"components/font-face.js": ""}, tag="font-face")
    assert "tag-name" in _rules({"components/widget.js": ""}, tag="widget")


def test_demo_without_component():
    assert "missing-component" in _rules({"demos/counter-button.html": GOOD_DEMO}, severity="error")


FORM_PATH = "components/form-toggle.js"


def _form_rules(src):
    return _rules({FORM_PATH: src}, tag="form-toggle", severity="warning") - {
        "missing-demo",
        "missing-types",
    }


def test_form_associated_control_is_clean():
    assert _form_rules(FORM_TOGGLE) == set()


@pytest.mark.parametrize(
    "markup",
    [
        '<button role="switch" aria-checked="false"></button>',
        '<div role="slider" tabindex="0"></div>',
        '<input type="text" aria-label="Name">',
        "<select><option>a</option></select>",
    ],
)
def test_form_control_without_form_association_is_flagged(markup):
    src = GOOD_COMPONENT.replace('<button part="button" type="button">', markup + "<button>")
    assert "form-associated" in _rules({PATH: src}, severity="warning")


def test_reflected_value_attribute_counts_as_a_form_control():
    src = GOOD_COMPONENT.replace("['count']", "['value', 'max']")
    assert "form-associated" in _rules({PATH: src}, severity="warning")


def test_plain_button_component_is_not_asked_to_join_forms():
    assert "form-associated" not in _rules({PATH: GOOD_COMPONENT})


@pytest.mark.parametrize(
    "remove,rule",
    [
        ("this._internals = this.attachInternals();", "form-internals"),
        ("this._internals.setFormValue(this.checked ? this.value : null);", "form-value"),
        ("formResetCallback() { this.checked = this._defaultChecked ?? false; }", "form-callbacks"),
        (
            "formDisabledCallback(disabled) { this._formDisabled = disabled; this._sync(); }",
            "form-callbacks",
        ),
    ],
)
def test_incomplete_form_association_is_flagged(remove, rule):
    assert remove in FORM_TOGGLE
    assert rule in _form_rules(FORM_TOGGLE.replace(remove, ""))


def test_form_issues_are_warnings_not_export_blockers():
    src = FORM_TOGGLE.replace("this._internals = this.attachInternals();", "")
    assert not _rules({FORM_PATH: src}, tag="form-toggle", severity="error")
