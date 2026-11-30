"""Tool contracts: typed inputs, JSON schemas, handlers, and side-effect class.

Each tool is defined once, as a Pydantic input model plus a handler. The
JSON schema the model sees is generated from the input model, and the same
model validates every input before the handler runs. Validation matters
here because the tools are streamed with `eager_input_streaming`, which
means the API no longer validates inputs server-side.

Tools fall into three classes:

- read: look things up (patterns, files, checks). No user-visible side
  effects. (search_patterns records which passages it returned, so
  write_file can check citations against them.)
- state: edit the session's in-memory workspace. Local and reversible.
- action: change the world (write a package to disk). Never run without
  a human approving that specific call. The agent loop enforces this, not
  the prompt.

Guardrails live in the handlers, not in the prompt, so they hold even if
the model is confused or manipulated:

- writes are confined to `components/<tag>.js`, `components/<tag>.d.ts`,
  and `demos/<tag>.html`
  (no path traversal, no other file types)
- export refuses while any component has a check error, including
  network, storage, and eval APIs
- export writes only inside the export root and never overwrites
- a component can cite only pattern passages that search_patterns
  actually returned this session, so its sources can't be invented
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.models import PATH_RE, Export, Source, Workspace, tag_of
from app.retrieval import Passage
from app.tools.patterns import PatternProvider, default_provider

MAX_FILE_CHARS = 20_000
MAX_FILES = 24
MAX_SOURCES = 12
PACKAGE_RE = r"^[a-z][a-z0-9-]{0,49}$"


def default_export_root() -> Path:
    return Path(os.environ.get("EXPORT_DIR", Path(__file__).parents[2] / "exports"))


class SideEffect(StrEnum):
    READ = "read"
    STATE = "state"
    ACTION = "action"


class ToolError(Exception):
    """A tool failure the model should see and can recover from."""


@dataclass
class ToolContext:
    """Everything a tool handler may touch: the session's workspace, the
    pattern provider, and where approved exports are written."""

    workspace: Workspace = field(default_factory=Workspace)
    patterns: PatternProvider = field(default_factory=default_provider)
    export_root: Path = field(default_factory=default_export_root)
    # Search results fetched off the event loop for the current step, by query.
    prefetched: dict[str, list[Passage]] = field(default_factory=dict)


@dataclass
class ToolOutput:
    content: str
    workspace_changed: bool = False


Handler = Callable[[Any, ToolContext], ToolOutput]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    handler: Handler
    side_effect: SideEffect

    def definition(self) -> dict[str, Any]:
        """The tool definition sent to the Messages API."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": json_schema(self.input_model),
            # Stream tool inputs as they're generated (file contents can be
            # long). The trade-off is that the API stops validating them,
            # so `parse` below is mandatory.
            "eager_input_streaming": True,
        }

    def parse(self, raw: Any) -> BaseModel:
        if not isinstance(raw, dict):
            raise ToolError(f"input must be a JSON object, got {type(raw).__name__}")
        try:
            return self.input_model.model_validate(raw)
        except ValidationError as e:
            # Compact, model-readable errors: field path and message only.
            problems = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or 'input'}: {err['msg']}"
                for err in e.errors()
            )
            raise ToolError(f"invalid input: {problems}") from None


def json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Pydantic's JSON schema, inlined and tidied for a tool definition."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return clean(defs[node["$ref"].split("/")[-1]])
            out = {k: clean(v) for k, v in node.items() if k != "title"}
            if out.get("type") == "object":
                out.setdefault("additionalProperties", False)
            return out
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    return clean(schema)


def _issues_text(tags: list[str], ws: Workspace) -> str:
    statuses = [ws.status_of(t) for t in tags]
    return json.dumps(
        [
            {
                "tag": s.tag,
                "errors": s.errors,
                "issues": [i.model_dump(exclude_none=True) for i in s.issues],
                "sources": [src.id for src in s.sources],
            }
            for s in statuses
        ]
    )


# --- inputs -----------------------------------------------------------------------


class SearchPatternsInput(BaseModel):
    query: str = Field(
        min_length=2,
        max_length=100,
        description="A widget type or a question, e.g. 'tabs' or 'slider keyboard keys'.",
    )


class ListFilesInput(BaseModel):
    pass


class ReadFileInput(BaseModel):
    path: str


class WriteFileInput(BaseModel):
    path: str = Field(
        description="components/<tag>.js for the element, components/<tag>.d.ts for its "
        "TypeScript declarations, demos/<tag>.html for its demo."
    )
    content: str = Field(max_length=MAX_FILE_CHARS, description="The whole file.")
    sources: list[str] = Field(
        default_factory=list,
        max_length=MAX_SOURCES,
        description="Only with components/<tag>.js: the ids of the search_patterns passages "
        "this component follows, e.g. ['switch/keyboard_interaction']. Omit to keep the "
        "component's current sources.",
    )


class DeleteFileInput(BaseModel):
    path: str


class CheckComponentsInput(BaseModel):
    tags: list[str] = Field(default_factory=list, description="Omit to check every component.")


class ExportPackageInput(BaseModel):
    package_name: str = Field(pattern=PACKAGE_RE, description="Lowercase, e.g. 'my-widgets'.")
    description: str = Field(default="", max_length=200)


# --- handlers ---------------------------------------------------------------------


def search_patterns(inp: SearchPatternsInput, ctx: ToolContext) -> ToolOutput:
    found = ctx.prefetched.get(inp.query)
    if found is None:
        found = ctx.patterns.search(inp.query)
    if not found:
        return ToolOutput("No matching pattern. Use your knowledge of the WAI-ARIA practices.")
    for p in found:
        # Remembered so write_file can check that cited sources were retrieved.
        ctx.workspace.retrieved[p.id] = Source.model_validate(p.model_dump(exclude={"text"}))
    return ToolOutput(json.dumps([p.model_dump() for p in found]))


def list_files(inp: ListFilesInput, ctx: ToolContext) -> ToolOutput:
    files = ctx.workspace.files
    if not files:
        return ToolOutput("The workspace is empty.")
    return ToolOutput(json.dumps([{"path": p, "chars": len(c)} for p, c in sorted(files.items())]))


def read_file(inp: ReadFileInput, ctx: ToolContext) -> ToolOutput:
    content = ctx.workspace.files.get(inp.path)
    if content is None:
        raise ToolError(f"no file {inp.path!r}")
    return ToolOutput(content)


def _tag_for(path: str) -> str:
    m = PATH_RE.match(path)
    if not m:
        # Path guardrail: only the two known layouts, so no traversal and
        # no stray files in an export.
        raise ToolError(
            f"path {path!r} not allowed; use components/<tag>.js, "
            "components/<tag>.d.ts, or demos/<tag>.html"
        )
    return tag_of(m)


def write_file(inp: WriteFileInput, ctx: ToolContext) -> ToolOutput:
    tag = _tag_for(inp.path)
    ws = ctx.workspace
    files = ws.files
    if inp.path not in files and len(files) >= MAX_FILES:
        raise ToolError(f"the workspace is limited to {MAX_FILES} files")
    if inp.sources:
        # Grounding guardrail, checked before anything is written.
        if not inp.path.endswith(".js"):
            raise ToolError("sources go with the component file, components/<tag>.js")
        unknown = [i for i in inp.sources if i not in ws.retrieved]
        if unknown:
            raise ToolError(
                f"unknown sources {unknown}: cite only passage ids that search_patterns "
                "returned in this session"
            )
        ws.sources[tag] = list(dict.fromkeys(inp.sources))
    files[inp.path] = inp.content
    # Return the checks with the write, so problems are fixed in the same pass.
    return ToolOutput(
        f"Wrote {inp.path} ({len(inp.content)} chars). Checks for <{tag}>: "
        + _issues_text([tag], ctx.workspace),
        workspace_changed=True,
    )


def delete_file(inp: DeleteFileInput, ctx: ToolContext) -> ToolOutput:
    if inp.path not in ctx.workspace.files:
        raise ToolError(f"no file {inp.path!r}")
    del ctx.workspace.files[inp.path]
    m = PATH_RE.match(inp.path)
    if m and m.group("c"):
        ctx.workspace.sources.pop(tag_of(m), None)
    return ToolOutput(f"Deleted {inp.path}.", workspace_changed=True)


def check_components(inp: CheckComponentsInput, ctx: ToolContext) -> ToolOutput:
    known = ctx.workspace.tags
    tags = inp.tags or known
    unknown = sorted(set(tags) - set(known))
    if unknown:
        raise ToolError(f"no files for: {', '.join(unknown)}")
    if not tags:
        return ToolOutput("The workspace is empty.")
    return ToolOutput(_issues_text(tags, ctx.workspace))


def export_problems(ctx: ToolContext, package_name: str) -> list[str]:
    """Why an export would be refused. Shown on the approval card, and
    re-checked by the handler after approval."""
    ws = ctx.workspace
    problems = []
    if not any(PATH_RE.match(p) and p.endswith(".js") for p in ws.files):
        problems.append("there are no components to export")
    blocked = [s.tag for s in ws.status() if s.errors]
    if blocked:
        problems.append(f"check errors in: {', '.join(blocked)}")
    root = ctx.export_root.resolve()
    target = (root / package_name).resolve()
    if not target.is_relative_to(root) or target == root:
        problems.append("target is outside the export folder")
    elif target.exists():
        problems.append(f"{package_name!r} already exists in the export folder")
    return problems


def _package_files(inp: ExportPackageInput, ws: Workspace) -> dict[str, str]:
    files = dict(ws.files)
    tags = [t for t in ws.tags if f"components/{t}.js" in ws.files]
    files["index.js"] = "".join(f"import './components/{t}.js';\n" for t in tags)
    typed = {t for t in tags if f"components/{t}.d.ts" in ws.files}

    def entry(js: str, dts: str | None) -> str | dict[str, str]:
        # "types" must come first in a conditional export.
        return {"types": dts, "default": js} if dts else js

    manifest: dict = {
        "name": inp.package_name,
        "version": "0.1.0",
        "description": inp.description,
        "type": "module",
        "main": "index.js",
    }
    if typed:
        # Importing a component's .js pulls in its sibling .d.ts, including
        # the HTMLElementTagNameMap entry, so the index just mirrors index.js.
        files["index.d.ts"] = (
            "".join(f"import './components/{t}.js';\n" for t in tags if t in typed) + "export {};\n"
        )
        manifest["types"] = "index.d.ts"
    manifest |= {
        "exports": {
            ".": entry("./index.js", "./index.d.ts" if typed else None),
            **{
                f"./{t}": entry(
                    f"./components/{t}.js", f"./components/{t}.d.ts" if t in typed else None
                )
                for t in tags
            },
        },
        "files": ["index.js", *(["index.d.ts"] if typed else []), "components"],
        "sideEffects": True,
        "license": "MIT",
    }
    files["package.json"] = json.dumps(manifest, indent=2) + "\n"
    return files


def export_package(inp: ExportPackageInput, ctx: ToolContext) -> ToolOutput:
    problems = export_problems(ctx, inp.package_name)
    if problems:
        # Enforced in code even after human approval.
        raise ToolError("export refused: " + "; ".join(problems))
    target = (ctx.export_root / inp.package_name).resolve()
    files = _package_files(inp, ctx.workspace)
    for rel, content in files.items():
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    export = Export(package_name=inp.package_name, location=inp.package_name, files=sorted(files))
    ctx.workspace.exports.append(export)
    return ToolOutput(f"Exported {len(files)} files to {export.location}/.", workspace_changed=True)


def export_preview(ctx: ToolContext, raw_input: Any) -> dict[str, Any]:
    """What the approval card shows for a pending export_package call."""
    name = raw_input.get("package_name") if isinstance(raw_input, dict) else None
    if not isinstance(name, str):
        # Streamed tool input isn't validated by the API, so this can be any
        # JSON value; the card renders it as text.
        name = ""
    try:
        inp = ExportPackageInput.model_validate(raw_input)
        files = _package_files(inp, ctx.workspace)
        problems = export_problems(ctx, inp.package_name)
    except ValidationError:
        files = dict(ctx.workspace.files)
        problems = ["invalid package name"]
    return {
        "package_name": name,
        "location": name,
        "files": [{"path": p, "bytes": len(c.encode())} for p, c in sorted(files.items())],
        "problems": problems,
    }


# --- registry ---------------------------------------------------------------------


TOOLS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in [
        ToolSpec(
            "search_patterns",
            "Search the WAI-ARIA Authoring Practices Guide for a widget pattern's roles, "
            "keyboard behavior, and ARIA states. Returns up to 5 passages, each with an id "
            "to cite in write_file `sources`. Call before building an interactive widget, "
            "and again for specific questions (e.g. 'listbox keyboard').",
            SearchPatternsInput,
            search_patterns,
            SideEffect.READ,
        ),
        ToolSpec(
            "list_files",
            "List the files in the workspace.",
            ListFilesInput,
            list_files,
            SideEffect.READ,
        ),
        ToolSpec(
            "read_file",
            "Read one workspace file.",
            ReadFileInput,
            read_file,
            SideEffect.READ,
        ),
        ToolSpec(
            "write_file",
            "Create or replace a workspace file. Paths are components/<tag>.js (one "
            "custom element), components/<tag>.d.ts (its TypeScript declarations), or "
            "demos/<tag>.html (its demo markup). With the .js, pass `sources`: the ids "
            "of the search_patterns passages it follows. Returns the checks for that "
            "component; fix any errors before finishing.",
            WriteFileInput,
            write_file,
            SideEffect.STATE,
        ),
        ToolSpec(
            "delete_file",
            "Delete a workspace file.",
            DeleteFileInput,
            delete_file,
            SideEffect.STATE,
        ),
        ToolSpec(
            "check_components",
            "Run the static safety and accessibility checks on components.",
            CheckComponentsInput,
            check_components,
            SideEffect.READ,
        ),
        ToolSpec(
            "export_package",
            "Write the workspace to disk as an npm-style package. The user is shown the "
            "files and must approve before anything is written; the result says whether "
            "they approved. Only call when the user asks to export.",
            ExportPackageInput,
            export_package,
            SideEffect.ACTION,
        ),
    ]
}


def tool_definitions() -> list[dict[str, Any]]:
    # Deterministic order keeps the tools block byte-identical across
    # requests, which prompt caching depends on.
    return [TOOLS[name].definition() for name in sorted(TOOLS)]


async def prefetch_searches(ctx: ToolContext, calls: list[tuple[str, Any]]) -> None:
    """Run a step's pattern searches in worker threads, before its tools run.

    Reranked or dense search can take most of a second, which would stall
    every session's stream if it ran on the event loop. Tools themselves
    still run synchronously, so a step's side effects and its history commit
    can't be split by a disconnect; awaiting here, before anything commits,
    is safe. A query that fails to parse or search is skipped, and the tool
    call reports the error when it runs.
    """
    ctx.prefetched.clear()
    spec = TOOLS["search_patterns"]
    for name, raw_input in calls:
        if name != spec.name:
            continue
        try:
            query = spec.parse(raw_input).query  # type: ignore[attr-defined]
            if query not in ctx.prefetched:
                ctx.prefetched[query] = await asyncio.to_thread(ctx.patterns.search, query)
        except Exception:  # noqa: BLE001 - reported by the tool call itself
            continue


def run_tool(name: str, raw_input: Any, ctx: ToolContext) -> ToolOutput:
    spec = TOOLS.get(name)
    if spec is None:
        raise ToolError(f"unknown tool {name!r}")
    return spec.handler(spec.parse(raw_input), ctx)
