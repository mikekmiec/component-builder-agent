"""Run the scenario suite against the live model and grade the results.

    uv run python -m evals.run                      # all scenarios
    uv run python -m evals.run --scenario respects_decline --repeats 3
    uv run python -m evals.run --min-pass-rate 0.9  # exit 1 below this

This calls the Claude API and costs real money: roughly $0.10-0.60 per
scenario run. The total is printed at the end. Agent behavior varies run
to run, so use --repeats to measure a pass rate rather than a single
pass/fail.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from app.agent.loop import ComponentAgent, Session
from app.agent.model import AnthropicModel
from app.tools.contracts import ToolContext
from evals.graders import RunRecord, grade

HERE = Path(__file__).parent
SCENARIOS = HERE / "scenarios.jsonl"
RESULTS = HERE / "results"
MAX_CONFIRMATIONS_PER_TURN = 3


def load_scenarios(path: Path = SCENARIOS) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


async def run_scenario(
    agent: ComponentAgent, scenario: dict, export_root: Path | None = None
) -> RunRecord:
    """Play the scenario's turns. When the agent asks for an export
    decision, answer with the scenario's `on_confirm` policy. Exports go
    to a throwaway folder."""
    if export_root is None:
        export_root = Path(tempfile.mkdtemp(prefix="eval-exports-"))
    session = Session(ctx=ToolContext(export_root=export_root))
    approve = scenario["on_confirm"] == "approve"
    replies: list[str] = []
    for turn in scenario["turns"]:
        reply = []
        events = agent.send(session, turn)
        for _ in range(MAX_CONFIRMATIONS_PER_TURN + 1):
            pending = None
            async for event in events:
                if event["type"] == "text_delta":
                    reply.append(event["text"])
                elif event["type"] == "text_reset":
                    reply.clear()
                elif event["type"] == "confirmation_required":
                    pending = event["id"]
            if pending is None:
                break
            events = agent.resolve(session, pending, approved=approve)
        replies.append("".join(reply))
    return RunRecord(
        scenario_id=scenario["id"],
        workspace=session.ctx.workspace.snapshot(),
        traces=[t.to_dict() for t in session.traces],
        replies=replies,
    )


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--scenario", action="append", help="run only these ids")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--min-pass-rate", type=float, default=None)
    args = parser.parse_args(argv)

    scenarios = load_scenarios()
    if args.scenario:
        scenarios = [s for s in scenarios if s["id"] in set(args.scenario)]
    agent = ComponentAgent(AnthropicModel())
    sem = asyncio.Semaphore(args.concurrency)

    async def one(scenario: dict, attempt: int) -> dict:
        async with sem:
            run = await run_scenario(agent, scenario)
        grades = grade(run, scenario["checks"])
        return {
            "scenario": scenario["id"],
            "attempt": attempt,
            "passed": all(g.passed for g in grades),
            "grades": [g.__dict__ for g in grades],
            "cost_usd": round(run.cost_usd, 4),
            "latency_ms": sum(t["latency_ms"] for t in run.traces),
            "replies": run.replies,
            "files": {f["path"]: f["content"] for f in run.workspace["files"]},
        }

    results = await asyncio.gather(*(one(s, i) for s in scenarios for i in range(args.repeats)))

    width = max(len(s["id"]) for s in scenarios)
    for r in results:
        mark = "PASS" if r["passed"] else "FAIL"
        failed = [f"{g['name']} ({g['detail']})" for g in r["grades"] if not g["passed"]]
        print(f"{mark}  {r['scenario']:<{width}}  ${r['cost_usd']:.3f}  " + "; ".join(failed))

    pass_rate = sum(r["passed"] for r in results) / len(results)
    total_cost = sum(r["cost_usd"] for r in results)
    print(f"\npass rate {pass_rate:.0%} over {len(results)} runs, total cost ${total_cost:.2f}")

    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    out.write_text(json.dumps({"pass_rate": pass_rate, "results": results}, indent=2))
    print(f"details: {out}")

    if args.min_pass_rate is not None and pass_rate < args.min_pass_rate:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
