import json

import pytest

from app.tools.contracts import (
    TOOLS,
    SideEffect,
    ToolError,
    export_preview,
    run_tool,
    tool_definitions,
)
from tests.conftest import GOOD_COMPONENT, GOOD_DEMO, GOOD_TYPES


def _build(ctx):
    run_tool("write_file", {"path": "components/counter-button.js", "content": GOOD_COMPONENT}, ctx)
    run_tool("write_file", {"path": "demos/counter-button.html", "content": GOOD_DEMO}, ctx)


def test_definitions_are_sorted_strict_objects_and_streamed():
    defs = tool_definitions()
    assert [d["name"] for d in defs] == sorted(TOOLS)
    for d in defs:
        assert d["input_schema"]["type"] == "object"
        assert d["input_schema"]["additionalProperties"] is False
        assert d["eager_input_streaming"] is True


def test_only_export_is_an_action():
    actions = [s.name for s in TOOLS.values() if s.side_effect is SideEffect.ACTION]
    assert actions == ["export_package"]


@pytest.mark.parametrize(
    "path",
    [
        "../evil.js",
        "components/../../x.js",
        "components/Upper.js",
        "index.js",
        "demos/a.js",
        "/etc/passwd",
        "components/a-b.ts",
        "components/a-b.d.js",
        "types/a-b.d.ts",
    ],
)
def test_write_rejects_paths_outside_the_layout(ctx, path):
    with pytest.raises(ToolError, match="not allowed"):
        run_tool("write_file", {"path": path, "content": "x"}, ctx)
    assert ctx.workspace.files == {}


def test_write_returns_checks(ctx):
    out = run_tool(
        "write_file", {"path": "components/counter-button.js", "content": "fetch('/x')"}, ctx
    )
    assert out.workspace_changed
    result = json.loads(out.content.split("Checks for <counter-button>: ", 1)[1])
    rules = {i["rule"] for i in result[0]["issues"]}
    assert {"no-network", "define"} <= rules


def test_invalid_input_is_a_tool_error(ctx):
    with pytest.raises(ToolError, match="invalid input"):
        run_tool("write_file", {"path": "components/a-b.js"}, ctx)
    with pytest.raises(ToolError, match="invalid input"):
        run_tool("export_package", {"package_name": "Bad Name"}, ctx)


def test_search_patterns_returns_cited_passages_and_records_them(ctx):
    found = json.loads(run_tool("search_patterns", {"query": "toggle switch"}, ctx).content)
    assert found[0]["pattern"] == "switch"
    assert {"id", "section", "url", "text"} <= set(found[0])
    assert set(ctx.workspace.retrieved) == {p["id"] for p in found}
    assert "No matching" in run_tool("search_patterns", {"query": "spaceship"}, ctx).content


def _write_js(ctx, **extra):
    return run_tool(
        "write_file",
        {"path": "components/counter-button.js", "content": GOOD_COMPONENT, **extra},
        ctx,
    )


def _cited(ctx):
    return [s.id for s in ctx.workspace.status_of("counter-button").sources]


def test_component_cites_retrieved_passages(ctx):
    run_tool("search_patterns", {"query": "button"}, ctx)
    ids = list(ctx.workspace.retrieved)[:2]
    out = _write_js(ctx, sources=ids)
    assert json.loads(out.content.split(": ", 1)[1])[0]["sources"] == ids
    assert _cited(ctx) == ids
    status = ctx.workspace.status_of("counter-button")
    assert "pattern-sources" not in {i.rule for i in status.issues}
    assert status.sources[0].url.startswith("https://www.w3.org/")


def test_rewrite_without_sources_keeps_them_and_delete_clears_them(ctx):
    run_tool("search_patterns", {"query": "button"}, ctx)
    ids = list(ctx.workspace.retrieved)[:1]
    _write_js(ctx, sources=ids)
    _write_js(ctx)
    assert _cited(ctx) == ids
    run_tool("delete_file", {"path": "components/counter-button.js"}, ctx)
    assert "counter-button" not in ctx.workspace.sources


def test_sources_that_were_not_retrieved_are_refused_before_writing(ctx):
    with pytest.raises(ToolError, match="cite only passage ids that search_patterns returned"):
        _write_js(ctx, sources=["switch/keyboard_interaction"])
    assert ctx.workspace.files == {}


def test_sources_only_go_with_the_component_file(ctx):
    run_tool("search_patterns", {"query": "button"}, ctx)
    ids = list(ctx.workspace.retrieved)[:1]
    with pytest.raises(ToolError, match="sources go with the component file"):
        run_tool(
            "write_file",
            {"path": "components/counter-button.d.ts", "content": GOOD_TYPES, "sources": ids},
            ctx,
        )


def test_component_with_no_sources_gets_a_warning(ctx):
    _write_js(ctx)
    issues = ctx.workspace.status_of("counter-button").issues
    assert [i.severity for i in issues if i.rule == "pattern-sources"] == ["warning"]


def test_export_writes_a_package(ctx):
    _build(ctx)
    out = run_tool("export_package", {"package_name": "my-widgets"}, ctx)
    root = ctx.export_root / "my-widgets"
    assert "Exported" in out.content
    assert (root / "components/counter-button.js").read_text() == GOOD_COMPONENT
    assert (root / "index.js").read_text() == "import './components/counter-button.js';\n"
    manifest = json.loads((root / "package.json").read_text())
    assert manifest["name"] == "my-widgets"
    assert manifest["exports"]["./counter-button"] == "./components/counter-button.js"
    assert ctx.workspace.exports[0].package_name == "my-widgets"


def test_export_ships_type_declarations(ctx):
    _build(ctx)
    run_tool("write_file", {"path": "components/counter-button.d.ts", "content": GOOD_TYPES}, ctx)
    run_tool("export_package", {"package_name": "typed"}, ctx)
    root = ctx.export_root / "typed"
    assert (root / "components/counter-button.d.ts").read_text() == GOOD_TYPES
    assert (
        root / "index.d.ts"
    ).read_text() == "import './components/counter-button.js';\nexport {};\n"
    manifest = json.loads((root / "package.json").read_text())
    assert manifest["types"] == "index.d.ts"
    assert manifest["exports"]["."] == {"types": "./index.d.ts", "default": "./index.js"}
    assert manifest["exports"]["./counter-button"] == {
        "types": "./components/counter-button.d.ts",
        "default": "./components/counter-button.js",
    }
    assert list(manifest["exports"]["."]) == ["types", "default"]  # order matters
    assert "index.d.ts" in manifest["files"]


def test_export_without_types_has_no_type_entries(ctx):
    _build(ctx)
    run_tool("export_package", {"package_name": "plain"}, ctx)
    root = ctx.export_root / "plain"
    manifest = json.loads((root / "package.json").read_text())
    assert "types" not in manifest and not (root / "index.d.ts").exists()
    assert manifest["exports"]["."] == "./index.js"


def test_export_refuses_check_errors(ctx):
    _build(ctx)
    bad = GOOD_COMPONENT + "localStorage.clear();\n"
    run_tool("write_file", {"path": "components/counter-button.js", "content": bad}, ctx)
    with pytest.raises(ToolError, match="check errors in: counter-button"):
        run_tool("export_package", {"package_name": "my-widgets"}, ctx)
    assert not ctx.export_root.exists()


def test_export_refuses_empty_and_overwrite(ctx):
    with pytest.raises(ToolError, match="no components"):
        run_tool("export_package", {"package_name": "my-widgets"}, ctx)
    _build(ctx)
    run_tool("export_package", {"package_name": "my-widgets"}, ctx)
    with pytest.raises(ToolError, match="already exists"):
        run_tool("export_package", {"package_name": "my-widgets"}, ctx)


def test_export_preview_lists_files_and_problems(ctx):
    _build(ctx)
    preview = export_preview(ctx, {"package_name": "my-widgets"})
    assert [f["path"] for f in preview["files"]] == [
        "components/counter-button.js",
        "demos/counter-button.html",
        "index.js",
        "package.json",
    ]
    assert preview["problems"] == []
    assert export_preview(ctx, {"package_name": "Nope!"})["problems"] == ["invalid package name"]


@pytest.mark.parametrize("bad", [{"name": "kit"}, ["kit"], 42, None, True])
def test_export_preview_only_passes_a_string_name_to_the_card(ctx, bad):
    preview = export_preview(ctx, {"package_name": bad})
    assert preview["package_name"] == "" and preview["location"] == ""
    assert preview["problems"] == ["invalid package name"]


def test_export_preview_handles_non_object_input(ctx):
    assert export_preview(ctx, ["not", "an", "object"])["package_name"] == ""


def test_source_urls_must_be_https():
    from pydantic import ValidationError

    from app.models import Source

    with pytest.raises(ValidationError):
        Source(id="a/b", pattern="a", pattern_name="A", section="S", url="javascript:alert(1)")
