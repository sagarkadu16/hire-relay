"""Run the evals against the real model. THIS COSTS MONEY, billed to your OpenRouter account.

uv run python -m evals.run --pilot        3 questions once, to learn what a run costs
uv run python -m evals.run                20 questions, 3 times each
uv run python -m evals.run --only new     one question, by name

Nothing is posted or saved to Slack, Google or the database: see evals/fakes.py.
"""

from evals import fakes  # isort: skip  (must come first, because it replaces real settings)

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from mcp import Client

from agent.chat import DEFAULT_MODEL, first_error, make_model
from agent.graph import build_graph
from evals.cases import CASES, Case, problems
from mcp_server.server import mcp

RESULTS = Path(__file__).with_name("results")
PILOT = ("placed this week", "notes by name", "add to sheet")
AT_ONCE = 3


@dataclass
class Result:
    case: str
    status: str  # passed, failed, error (a service broke) or skipped (spending limit)
    seconds: float = 0.0
    cost: float = 0.0
    problems: list[str] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    answer: str = ""


class Budget:
    """Stops new runs at the limit. Runs already started may go slightly over it."""

    def __init__(self, limit: float) -> None:
        self.limit = limit
        self.spent = 0.0
        self.cost_missing = False

    def add(self, messages: list[AnyMessage]) -> float:
        costs = [m.response_metadata.get("cost") for m in messages if from_model(m)]
        if None in costs:
            self.cost_missing = True  # the limit cannot work, so do not start anything else
        cost = sum(c for c in costs if c is not None)
        self.spent += cost
        return cost

    def allows_more(self) -> bool:
        return self.spent < self.limit and not self.cost_missing


def from_model(message: AnyMessage) -> bool:
    # The step-limit reply is also an AIMessage, but our own code wrote it.
    return isinstance(message, AIMessage) and bool(message.response_metadata)


async def run_case(case: Case, model: Any, budget: Budget) -> Result:
    fakes.sign_in()
    config = {"configurable": {"thread_id": "eval"}}
    started = time.perf_counter()
    failure, messages = None, []
    try:
        async with Client(mcp) as client:
            graph = await build_graph(client, model, InMemorySaver(), fakes.USER_ID)
            try:
                state = await graph.ainvoke(
                    {"messages": [HumanMessage(case.prompt)], "steps": 0}, config
                )
                while waiting := state.get("__interrupt__"):
                    answers = [case.approve] * len(waiting[0].value)
                    state = await graph.ainvoke(Command(resume=answers), config)
            finally:
                # Read these even after a failure, because those model calls cost money too.
                messages = (await graph.aget_state(config)).values.get("messages", [])
    except Exception as error:
        failure = type(first_error(error)).__name__

    result = Result(
        case=case.name,
        status="error",
        seconds=round(time.perf_counter() - started, 2),
        cost=budget.add(messages),
        calls=[
            {"name": call["name"], "args": call["args"]}
            for message in messages
            if isinstance(message, AIMessage)
            for call in message.tool_calls
        ],
        answer=messages[-1].text if messages else "",
    )
    if failure:
        result.problems = [failure]
    else:
        result.problems = problems(case, result.calls, result.answer)
        result.status = "failed" if result.problems else "passed"
    return result


async def run_all(cases: list[Case], runs: int, model: Any, budget: Budget) -> list[Result]:
    slots = asyncio.Semaphore(AT_ONCE)

    async def run_one(case: Case) -> Result:
        async with slots:
            if not budget.allows_more():
                return Result(case.name, "skipped")
            result = await run_case(case, model, budget)
            print(f"  {result.status:<7} {case.name}  (${budget.spent:.3f} so far)")
            return result

    # Each run is its own task, so the signed-in user of one cannot affect another.
    return await asyncio.gather(*(run_one(case) for _ in range(runs) for case in cases))


def summarise(results: list[Result]) -> dict[str, Any]:
    finished = [r for r in results if r.status in ("passed", "failed")]
    passed = sum(r.status == "passed" for r in finished)
    seconds = sorted(r.seconds for r in finished)
    return {
        "passed": passed,
        "finished": len(finished),
        "pass_rate": round(passed / len(finished), 3) if finished else None,
        "errors": sum(r.status == "error" for r in results),
        "skipped": sum(r.status == "skipped" for r in results),
        "median_seconds": round(statistics.median(seconds), 2) if seconds else None,
        "slowest_seconds": seconds[-1] if seconds else None,
        "total_cost": round(sum(r.cost for r in results), 4),
        "cost_per_run": round(sum(r.cost for r in finished) / len(finished), 4)
        if finished
        else None,
    }


def show(results: list[Result], summary: dict[str, Any]) -> None:
    print(f"\n{'question':<32}passed")
    for name in dict.fromkeys(r.case for r in results):
        mine = [r for r in results if r.case == name]
        print(f"{name:<32}{sum(r.status == 'passed' for r in mine)}/{len(mine)}")
        for problem in dict.fromkeys(p for r in mine for p in r.problems):
            print(f"    - {problem}")
    print()
    for name, value in summary.items():
        print(f"{name.replace('_', ' '):<18}{value}")
    if summary["errors"] or summary["skipped"]:
        print("\nIncomplete: the pass rate leaves out runs that had an error or were skipped.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Evals against the real model. Costs money.")
    parser.add_argument("--runs", type=int, default=3, help="times to ask each question")
    parser.add_argument("--max-cost", type=float, default=2.0, help="US dollars, then stop")
    parser.add_argument("--only", choices=[case.name for case in CASES], help="one question")
    parser.add_argument("--pilot", action="store_true", help="3 questions, once each")
    options = parser.parse_args()

    load_dotenv()
    if not os.environ.get("OPENROUTER_API_KEY"):
        sys.exit("Add OPENROUTER_API_KEY to .env first.")

    names = PILOT if options.pilot else (options.only,) if options.only else None
    cases = [case for case in CASES if names is None or case.name in names]
    runs = 1 if options.pilot else options.runs
    model_name = os.environ.get("OPENROUTER_MODEL") or DEFAULT_MODEL
    print(f"{len(cases) * runs} runs with {model_name}, stopping at ${options.max_cost:.2f}")

    fakes.install()
    budget = Budget(options.max_cost)
    results = asyncio.run(run_all(cases, runs, make_model(), budget))
    summary = summarise(results)
    show(results, summary)
    if budget.cost_missing:
        print("\nStopped: OpenRouter did not report a cost, so the limit could not work.")

    RESULTS.mkdir(exist_ok=True)
    now = datetime.now()
    path = RESULTS / f"{now:%Y-%m-%d-%H%M%S}.json"
    report = {
        "when": now.isoformat(timespec="seconds"),
        "model": model_name,
        "runs_per_question": runs,
        "summary": summary,
        "results": [asdict(result) for result in results],
    }
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(f"\nSaved to {path}")


if __name__ == "__main__":
    main()
