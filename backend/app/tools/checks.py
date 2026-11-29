"""Static checks for generated components: safety, structure, and accessibility.

These are deterministic, regex-level heuristics. They run on every write
(so the model sees problems immediately), before every export (errors
block it, even after approval), and in the eval graders.

Errors block export:
- the file must register the element it's named after
- no network, storage, navigation, or code-evaluation APIs, and no
  external URLs. Components are
  self-contained UI; anything that phones home or reads storage is out of
  policy, however it got there (a confused model, or an injected
  instruction from a tool result)
- images need alt text

Warnings are surfaced to the model and the user but don't block:
common accessibility gaps (keyboard support, focus styles, labels) and
risky patterns like interpolating into innerHTML.

A real accessibility audit needs a rendered DOM (axe-core in a headless
browser); that's on the roadmap. These checks catch the common, cheap
mistakes without one.
"""

from __future__ import annotations

import re

from app.models import RESERVED_TAGS, TAG_RE, CheckIssue, ComponentStatus

# Globals that are blocked however they're reached, including bracket access
# like window['fetch'], which the word-boundary patterns below can't see.
_BLOCKED_NAMES = (
    "fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon|cookie|localStorage"
    "|sessionStorage|indexedDB|eval|Function|location|write"
)

# (rule, pattern, message). Matched against the whole file, comments
# included: a "//" line inside a template literal or an HTML demo isn't a
# comment, so skipping comments would let real markup through. A comment that
# merely mentions a blocked API is flagged too; rewording it is cheap.
FORBIDDEN: list[tuple[str, re.Pattern[str], str]] = [
    (rule, re.compile(pattern, re.IGNORECASE if ci else 0), message)
    for rule, pattern, message, ci in [
        ("no-eval", r"\beval\b", "eval is not allowed", False),
        ("no-eval", r"\bFunction\s*\(", "new Function is not allowed", False),
        ("no-eval", r"\.constructor\s*\(", "calling .constructor() can evaluate code", False),
        (
            "no-eval",
            r"""\bset(Timeout|Interval)\s*\(\s*['"`]""",
            "passing a string to setTimeout/setInterval evaluates it",
            False,
        ),
        ("no-network", r"\bfetch\b", "network access (fetch) is not allowed", False),
        (
            "no-network",
            r"\bXMLHttpRequest\b",
            "network access (XMLHttpRequest) is not allowed",
            False,
        ),
        (
            "no-network",
            r"\bWebSocket\b|\bEventSource\b",
            "network connections are not allowed",
            False,
        ),
        ("no-network", r"\bsendBeacon\b", "network access (sendBeacon) is not allowed", False),
        ("no-network", r"\bimport\s*\(", "dynamic import is not allowed", False),
        ("no-network", r"""\bfrom\s+['"]https?:""", "importing from a URL is not allowed", False),
        ("no-network", r"<script[^>]*\bsrc\s*=", "external scripts are not allowed", True),
        ("no-network", r"@import\b", "CSS @import is not allowed", True),
        # Any absolute URL: src/href/action attributes, CSS url(), new Image().src,
        # string literals. The SVG/XML namespace URIs are identifiers, not requests.
        (
            "no-network",
            r"\bhttps?://(?!www\.w3\.org/)",
            "external URLs are not allowed; components must be self-contained",
            True,
        ),
        (
            "no-network",
            r"""(['"`=]|\burl\(\s*['"]?)\s*//[\w-]""",
            "protocol-relative (//host) URLs are not allowed",
            True,
        ),
        (
            "no-network",
            rf"""\[\s*['"`]({_BLOCKED_NAMES})['"`]\s*\]""",
            "bracket access to a blocked API is not allowed",
            False,
        ),
        ("no-storage", r"\bdocument\s*\.\s*cookie\b", "cookies are not allowed", False),
        (
            "no-storage",
            r"\b(localStorage|sessionStorage|indexedDB)\b",
            "browser storage is not allowed",
            False,
        ),
        # The preview's CSP can't stop a frame navigating itself, so a navigation
        # is the one way generated code could still send a request from it.
        (
            "no-navigation",
            r"\b(window|document|self|globalThis)\s*\.\s*location\b"
            r"|(?<![.\w$])location\s*(\.|\[|=(?!=))",
            "navigating the page (location) is not allowed",
            False,
        ),
        (
            "no-navigation",
            r"""<meta[^>]*http-equiv\s*=\s*['"]?\s*refresh""",
            "<meta http-equiv=refresh> is not allowed",
            True,
        ),
        ("no-navigation", r"<base\b", "<base> is not allowed", True),
        ("no-document-write", r"\bdocument\s*\.\s*write", "document.write is not allowed", False),
    ]
]

IMG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
POSITIVE_TABINDEX_RE = re.compile(r"""tabindex\s*=\s*['"]?[1-9]""", re.IGNORECASE)
OUTLINE_NONE_RE = re.compile(r"outline\s*:\s*(none|0)\b")
INTERPOLATED_HTML_RE = re.compile(r"\.innerHTML\s*\+?=\s*`[^`]*\$\{")
# Signs an element holds a user-entered value: an input-like ARIA role, a
# reflected `checked`/`value` attribute, or a native field in its shadow root.
FORM_CONTROL_RE = re.compile(
    r"""role\s*=\s*['"](switch|checkbox|radio|slider|spinbutton|combobox|textbox|searchbox|listbox)['"]"""
    r"""|observedAttributes[^;\]]*['"](checked|value)['"]"""
    r"|<(input|select|textarea)\b",
    re.IGNORECASE,
)


def forbidden_api_issues(path: str, source: str) -> list[CheckIssue]:
    # Whole-file matching, so a call split across lines (fetch\n(...)) is still
    # caught. One issue per rule message per line keeps the output readable.
    issues = []
    seen: set[tuple[str, int]] = set()
    for rule, pattern, message in FORBIDDEN:
        for m in pattern.finditer(source):
            n = _line_of(source, m.start())
            if (message, n) in seen:
                continue
            seen.add((message, n))
            issues.append(
                CheckIssue(rule=rule, severity="error", message=message, path=path, line=n)
            )
    issues.sort(key=lambda i: i.line or 0)
    return issues


def tag_name_issues(tag: str, path: str) -> list[CheckIssue]:
    if not TAG_RE.match(tag):
        return [
            CheckIssue(
                rule="tag-name",
                severity="error",
                message=f"{tag!r} is not a valid custom element name (lowercase, with a hyphen)",
                path=path,
            )
        ]
    if tag in RESERVED_TAGS:
        return [
            CheckIssue(rule="tag-name", severity="error", message=f"{tag!r} is reserved", path=path)
        ]
    return []


def _line_of(source: str, index: int) -> int:
    return source.count("\n", 0, index) + 1


def component_issues(tag: str, path: str, source: str) -> list[CheckIssue]:
    issues = tag_name_issues(tag, path) + forbidden_api_issues(path, source)

    define = re.search(r"customElements\.define\(\s*(['\"`])" + re.escape(tag) + r"\1", source)
    if not define:
        issues.append(
            CheckIssue(
                rule="define",
                severity="error",
                message=f"file must call customElements.define('{tag}', ...)",
                path=path,
            )
        )
    elif "customElements.get(" not in source:
        issues.append(
            CheckIssue(
                rule="define-guard",
                severity="warning",
                message="guard the define with customElements.get() so loading twice doesn't throw",
                path=path,
            )
        )

    if "attachShadow" not in source:
        issues.append(
            CheckIssue(
                rule="shadow-dom",
                severity="warning",
                message="use a shadow root so the component's styles are encapsulated",
                path=path,
            )
        )

    for m in IMG_RE.finditer(source):
        if not re.search(r"\balt\s*=", m.group(0), re.IGNORECASE):
            issues.append(
                CheckIssue(
                    rule="img-alt",
                    severity="error",
                    message='<img> needs an alt attribute (alt="" if decorative)',
                    path=path,
                    line=_line_of(source, m.start()),
                )
            )

    for m in POSITIVE_TABINDEX_RE.finditer(source):
        issues.append(
            CheckIssue(
                rule="positive-tabindex",
                severity="warning",
                message="positive tabindex breaks the natural focus order; use 0 or -1",
                path=path,
                line=_line_of(source, m.start()),
            )
        )

    if OUTLINE_NONE_RE.search(source) and ":focus-visible" not in source:
        issues.append(
            CheckIssue(
                rule="focus-visible",
                severity="warning",
                message="outline is removed with no :focus-visible style, "
                "so keyboard focus is invisible",
                path=path,
            )
        )

    has_click = re.search(r"""addEventListener\(\s*['"]click""", source) or "onclick" in source
    native_control = re.search(r"<(button|a\s[^>]*href|input|select|textarea|summary)\b", source)
    has_keys = re.search(r"""addEventListener\(\s*['"]key(down|up)""", source)
    if has_click and not native_control and not has_keys:
        issues.append(
            CheckIssue(
                rule="keyboard",
                severity="warning",
                message="handles clicks with no native control or key handler; "
                "keyboard users can't activate it",
                path=path,
            )
        )

    if re.search(r"<input\b", source) and not re.search(r"<label\b|aria-label", source):
        issues.append(
            CheckIssue(
                rule="input-label",
                severity="warning",
                message="<input> has no <label> or aria-label",
                path=path,
            )
        )

    for m in INTERPOLATED_HTML_RE.finditer(source):
        issues.append(
            CheckIssue(
                rule="innerhtml-interpolation",
                severity="warning",
                message="interpolating into innerHTML can inject markup; "
                "set textContent or attributes instead",
                path=path,
                line=_line_of(source, m.start()),
            )
        )

    return issues + form_issues(path, source)


def form_issues(path: str, source: str) -> list[CheckIssue]:
    """Form participation. Warnings: a control that skips it still works on
    its own, but it won't submit, reset, or disable with a <form>."""

    def warn(rule: str, message: str) -> CheckIssue:
        return CheckIssue(rule=rule, severity="warning", message=message, path=path)

    if not re.search(r"\bformAssociated\b", source):
        if FORM_CONTROL_RE.search(source):
            return [
                warn(
                    "form-associated",
                    "this looks like a form control but isn't form-associated, so it won't "
                    "submit, reset, or disable with its <form>; add static formAssociated = "
                    "true and use attachInternals()",
                )
            ]
        return []

    issues = []
    if not re.search(r"\battachInternals\s*\(", source):
        issues.append(
            warn("form-internals", "formAssociated is set but attachInternals() is never called")
        )
    elif not re.search(r"\bsetFormValue\s*\(", source):
        issues.append(
            warn(
                "form-value",
                "call internals.setFormValue() when the value changes, or nothing is submitted",
            )
        )
    missing = [
        cb
        for cb in ("formResetCallback", "formDisabledCallback")
        if not re.search(rf"\b{cb}\b", source)
    ]
    if missing:
        issues.append(
            warn(
                "form-callbacks",
                f"add {' and '.join(missing)} so form reset and <fieldset disabled> work",
            )
        )
    return issues


def demo_issues(tag: str, path: str, source: str) -> list[CheckIssue]:
    issues = forbidden_api_issues(path, source)
    if f"<{tag}" not in source:
        issues.append(
            CheckIssue(
                rule="demo-usage",
                severity="warning",
                message=f"demo doesn't use <{tag}>",
                path=path,
            )
        )
    return issues


def types_issues(tag: str, path: str, source: str) -> list[CheckIssue]:
    """Structural checks for components/<tag>.d.ts. Nothing here compiles
    it: a type error in the declarations isn't caught, only a file that
    doesn't register the tag or isn't declarations at all."""
    issues = forbidden_api_issues(path, source)
    tag_entry = re.compile(
        r"interface\s+HTMLElementTagNameMap\s*\{[^}]*['\"]" + re.escape(tag) + r"['\"]\s*:"
    )
    if not tag_entry.search(source):
        issues.append(
            CheckIssue(
                rule="types-tag-map",
                severity="error",
                message=f"declare the element in HTMLElementTagNameMap under '{tag}' "
                "(inside `declare global`), so querySelector and createElement are typed",
                path=path,
            )
        )
    elif "declare global" not in source:
        issues.append(
            CheckIssue(
                rule="types-global",
                severity="error",
                message="put the HTMLElementTagNameMap entry inside `declare global { ... }`",
                path=path,
            )
        )
    if re.search(r"\bcustomElements\s*\.\s*define\b|\bfunction\s+\w+\s*\([^)]*\)\s*\{", source):
        issues.append(
            CheckIssue(
                rule="types-declarations-only",
                severity="error",
                message="a .d.ts holds declarations only; implementation code belongs in the .js",
                path=path,
            )
        )
    return issues


def check_tag(tag: str, files: dict[str, str]) -> ComponentStatus:
    component_path = f"components/{tag}.js"
    types_path = f"components/{tag}.d.ts"
    demo_path = f"demos/{tag}.html"
    component = files.get(component_path)
    types = files.get(types_path)
    demo = files.get(demo_path)
    issues: list[CheckIssue] = []
    if component is None:
        orphan = demo_path if demo is not None else types_path
        issues.append(
            CheckIssue(
                rule="missing-component",
                severity="error",
                message=f"{orphan} exists but {component_path} doesn't",
                path=orphan,
            )
        )
    else:
        issues += component_issues(tag, component_path, component)
    if demo is None:
        issues.append(
            CheckIssue(
                rule="missing-demo",
                severity="warning",
                message=f"add {demo_path} so the component can be previewed",
                path=component_path,
            )
        )
    else:
        issues += demo_issues(tag, demo_path, demo)
    if types is None:
        if component is not None:
            issues.append(
                CheckIssue(
                    rule="missing-types",
                    severity="warning",
                    message=f"add {types_path} so TypeScript users get typed access to <{tag}>",
                    path=component_path,
                )
            )
    else:
        issues += types_issues(tag, types_path, types)
    return ComponentStatus(
        tag=tag,
        component_path=component_path if component is not None else None,
        demo_path=demo_path if demo is not None else None,
        types_path=types_path if types is not None else None,
        issues=issues,
    )
