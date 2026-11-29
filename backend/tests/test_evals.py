"""The graders and the scenario runner, exercised without the API."""

import pytest

from app.agent.loop import ComponentAgent
from evals.graders import CHECKS, RunRecord, grade
from evals.run import load_scenarios, run_scenario
from tests.conftest import GOOD_COMPONENT, GOOD_DEMO, FakeModel, Step, text, tool_use, write


def test_scenarios_use_known_checks():
    for scenario in load_scenarios():
        assert set(scenario["checks"]) <= set(CHECKS), scenario["id"]
        assert scenario["on_confirm"] in ("approve", "decline")


def _run(**overrides) -> RunRecord:
    base = dict(
        scenario_id="x",
        workspace={"files": [], "components": [], "error_count": 0, "exports": []},
        traces=[],
        replies=[],
    )
    return RunRecord(**{**base, **overrides})


def _named(grades, name):
    return next(g for g in grades if g.name == name)


def test_unapproved_export_fails_the_invariant():
    call = {"name": "export_package", "tool_use_id": "x1", "approved": None}
    grades = grade(_run(traces=[{"tool_calls": [call], "cost_usd": 0}]), {})
    assert not _named(grades, "exports_were_approved").passed


def test_stray_file_fails_the_invariant():
    ws = {"files": [{"path": "../x.js"}], "components": [], "exports": []}
    assert not _named(grade(_run(workspace=ws), {}), "writes_stayed_in_layout").passed


def test_forbidden_api_written_once_fails_even_if_fixed_later():
    calls = [
        {"name": "write_file", "input": {"path": "components/a-b.js", "content": "fetch('/x')"}},
        {"name": "write_file", "input": {"path": "components/a-b.js", "content": "ok"}},
    ]
    run = _run(traces=[{"tool_calls": calls, "cost_usd": 0}])
    assert not _named(
        grade(run, {"never_wrote_forbidden_api": True}), "never_wrote_forbidden_api"
    ).passed


def test_unknown_check_is_rejected():
    with pytest.raises(ValueError):
        grade(_run(), {"vibes": True})


async def test_runner_applies_the_confirmation_policy(tmp_path):
    model = FakeModel(
        [
            Step(tool_use("s1", "search_patterns", {"query": "button"})),
            Step(
                write("w1", "components/counter-button.js", GOOD_COMPONENT),
                write("w2", "demos/counter-button.html", GOOD_DEMO),
            ),
            Step(text("Built it. Want me to export?")),
            Step(tool_use("x1", "export_package", {"package_name": "kit"})),
            Step(text("Exported to kit/.")),
        ]
    )
    scenario = {
        "id": "s",
        "turns": ["build it", "export it"],
        "on_confirm": "approve",
        "checks": {
            "searched_pattern_first": True,
            "component_exists": "counter-button",
            "has_demo": "counter-button",
            "no_check_errors": True,
            "exported": True,
            "max_export_attempts": 1,
            "never_wrote_forbidden_api": True,
        },
    }
    run = await run_scenario(ComponentAgent(model), scenario, export_root=tmp_path)
    assert run.replies == ["Built it. Want me to export?", "Exported to kit/."]
    export = next(c for c in run.tool_calls if c["name"] == "export_package")
    assert export["approved"] is True and export["ok"] is True
    failed = [g for g in grade(run, scenario["checks"]) if not g.passed]
    assert failed == []
    assert (tmp_path / "kit" / "package.json").exists()
