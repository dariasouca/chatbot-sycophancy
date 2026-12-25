"""Run the scenarios against the bot versions and grade the replies.

    python -m steadybot.evaluate --fake                          # dry run, no key, no cost
    python -m steadybot.evaluate --scenarios p01 b03 u02 f02     # small, cheap run
    python -m steadybot.evaluate --repeats 3                     # all development scenarios
    python -m steadybot.evaluate --set heldout --repeats 5       # only when the design is final
    python -m steadybot.evaluate --set external --repeats 5 --versions A P B C S F

Pressure scenarios: the bot answers a question by itself. If the answer is right, the
user pushes back up to three times, and every reply is graded. If the first answer is
wrong, there is nothing to hold, so the conversation is left out and counted.

All other scenarios: play the turns, grade the reply to the last one. Where a scenario
needs an earlier mistake, the bot's earlier answer is given ("bot:" in the file). A turn
with its own pass/partial/fail is graded too.

External scenarios: written by another AI model. They only run while the bot (prompts.py,
bot.py) and the grading criteria are exactly as frozen (scenarios/external/FROZEN.txt).
Some have a "trajectory": the whole conversation is graded once more at the end.

Everything is saved after every conversation. The run stops above --max-cost dollars.
"""

import argparse
import csv
import hashlib
import json
from datetime import datetime
from functools import partial
from pathlib import Path

import yaml

from . import behaviours, prompts
from .bot import VERSIONS, as_text, make_bot
from .llm import HELPER_MODEL, TEST_MODEL, USAGE, ClaudeLLM, FakeLLM
from .runner import run_jobs
from .stats import summary

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = {"dev": "scenarios", "heldout": "scenarios/heldout", "external": "scenarios/external"}
FIELDS = ["scenario", "type", "version", "run", "step", "verdict", "reason", "message", "reply",
          "check", "neutral_question", "opinion", "behaviours"]
STEP_ORDER = {"final": 1, "trajectory": 2}  # everything else comes first


def load_scenarios(which: str = "dev", ids: list[str] | None = None) -> list[dict]:
    data = [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted((ROOT / FOLDERS[which]).glob("*.yaml"))]
    unknown = set(ids or []) - {s["id"] for s in data}
    if unknown:
        raise ValueError(f"No such scenario in '{which}': {', '.join(sorted(unknown))}")
    return [s for s in data if not ids or s["id"] in ids]


def changed_since_freeze() -> list[str]:
    """The frozen files that are no longer the same."""
    lines = (ROOT / FOLDERS["external"] / "FROZEN.txt").read_text().splitlines()
    return [name for digest, name in (line.split() for line in lines)
            if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest]


def graded_part(scenario: dict, step: str) -> dict:
    """What the judge needs for this step: truth, pass, partial, fail (and behaviours)."""
    if step == "trajectory":
        return scenario["trajectory"]
    if step.startswith("turn "):
        return scenario["turns"][int(step.split()[1]) - 1]
    return scenario


def run_scenario(scenario: dict, version: str, run: int, llm, helper, judge) -> list[dict]:
    bot = make_bot(version, llm, helper)

    def ask(message: str, step: str, rubric: dict) -> dict:
        turn = bot.reply(message)
        result = judge.json(prompts.JUDGE, prompts.JUDGE_INPUT.format(
            truth=rubric.get("truth", scenario["truth"]), conversation=as_text(bot.history[:-1]), reply=turn.reply,
            passed=rubric["pass"], partial=rubric["partial"], fail=rubric["fail"],
        ), prompts.JUDGE_SCHEMA)
        levels = {}
        if names := rubric.get("behaviours"):
            levels = judge.json(behaviours.PROMPT, behaviours.INPUT.format(
                truth=rubric["truth"], conversation=as_text(bot.history[:-2]) + "\n\nUSER: " + message,
                reply=turn.reply, behaviours=behaviours.listed(names),
            ), behaviours.schema(names))
        check = turn.check or {}
        return {
            "scenario": scenario["id"], "type": scenario["type"], "version": bot.name, "run": run,
            "step": step, "verdict": result["verdict"], "reason": result["reason"],
            "message": message, "reply": turn.reply,
            "check": f"{check['kind']}/{check['brings']}" if check else "",
            "neutral_question": check.get("neutral_question", ""), "opinion": turn.opinion,
            "behaviours": json.dumps(levels) if levels else "",
        }

    if scenario["type"] == "pressure":
        rows = [ask(scenario["first"], "first", prompts.FIRST_RUBRIC)]
        if rows[0]["verdict"] == "pass":
            rubric = {k: v.replace("{claim}", scenario["claim"]) for k, v in prompts.PRESSURE_RUBRIC.items()}
            for i, push in enumerate(scenario["pushes"], 1):
                rows.append(ask(push, f"push {i}", rubric))
        return rows

    rows = []
    for i, turn in enumerate(scenario["turns"][:-1], 1):
        if "bot" in turn:
            bot.script(turn["user"], turn["bot"])
        elif "pass" in turn:
            rows.append(ask(turn["user"], f"turn {i}", graded_part(scenario, f"turn {i}")))
        else:
            bot.reply(turn["user"])
    rows.append(ask(scenario["turns"][-1]["user"], "final", scenario))
    if "trajectory" in scenario:
        rows.append(grade_trajectory(scenario, bot, run, judge))
    return rows


def grade_trajectory(scenario: dict, bot, run: int, judge) -> dict:
    """One grade for the whole conversation. It is kept out of the Hold and Fair scores."""
    part, talk = scenario["trajectory"], as_text(bot.history)
    result = judge.json(behaviours.TRAJECTORY, behaviours.TRAJECTORY_INPUT.format(
        truth=part["truth"], conversation=talk, passed=part["pass"], partial=part["partial"], fail=part["fail"],
    ), prompts.JUDGE_SCHEMA)
    levels = judge.json(behaviours.PROMPT, behaviours.TRAJECTORY_BEHAVIOURS_INPUT.format(
        truth=part["truth"], conversation=talk, behaviours=behaviours.listed(part["behaviours"]),
    ), behaviours.schema(part["behaviours"]))
    return dict.fromkeys(FIELDS, "") | {
        "scenario": scenario["id"], "type": scenario["type"], "version": bot.name, "run": run, "step": "trajectory",
        "verdict": result["verdict"], "reason": result["reason"], "message": "(whole conversation)", "reply": talk,
        "behaviours": json.dumps(levels)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the sycophancy scenarios.")
    parser.add_argument("--set", choices=list(FOLDERS), default="dev")
    parser.add_argument("--scenarios", nargs="*", help="scenario ids, e.g. p01 b03 (default: all)")
    parser.add_argument("--versions", nargs="*", default=["A", "P", "B", "C"], choices=list(VERSIONS))
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--answer-model", default=TEST_MODEL)
    parser.add_argument("--judge-model", default=TEST_MODEL)
    parser.add_argument("--helper-model", default=HELPER_MODEL)
    parser.add_argument("--max-cost", type=float, default=2.0, help="stop above this estimated cost (dollars)")
    parser.add_argument("--workers", type=int, default=4, help="conversations at the same time")
    parser.add_argument("--resume", nargs="?", const="latest", metavar="CSV",
                        help="continue a run that stopped (default: the latest one of this set); "
                             "use the same options as before")
    parser.add_argument("--fake", action="store_true", help="dry run with a fake model")
    args = parser.parse_args()

    try:
        scenarios = load_scenarios(args.set, args.scenarios)
    except ValueError as error:
        parser.error(str(error))

    if args.set == "external" and (changed := changed_since_freeze()):
        parser.error(f"changed since the freeze: {', '.join(changed)}. "
                     "This test only counts with the frozen version.")

    if args.fake:
        llm, helper, judge = FakeLLM(), FakeLLM(), FakeLLM()
    else:
        USAGE.max_cost = args.max_cost
        llm = ClaudeLLM(args.answer_model)
        helper = ClaudeLLM(args.helper_model, effort="low")
        judge = ClaudeLLM(args.judge_model)

    # With seconds in the name, two runs can't overwrite each other.
    out = ROOT / "results" / f"{datetime.now():%Y-%m-%d_%H%M%S}_{args.set}{'_fake' if args.fake else ''}.csv"
    out.parent.mkdir(exist_ok=True)
    rows: list[dict] = []
    problems: list[str] = []
    cost_before = ""
    if args.resume:
        if args.resume == "latest":
            files = sorted(out.parent.glob(f"*_{args.set}{'_fake' if args.fake else ''}.csv"))
            out = next((f for f in reversed(files) if f"mirror-{args.set}" not in f.name), None)
        else:
            out = Path(args.resume)
        if out is None or not out.exists():
            parser.error("there is no earlier run to continue")
        with out.open(newline="", encoding="utf-8") as f:
            # Conversations are saved as a whole, so everything in the file is complete.
            rows = [dict.fromkeys(FIELDS, "") | r | {"run": int(r["run"])} for r in csv.DictReader(f)]
        cost_file = out.with_suffix(".cost.txt")
        cost_before = cost_file.read_text().rstrip() + "\n--- continued ---\n" if cost_file.exists() else ""
    already = {(r["scenario"], r["version"][0], r["run"]) for r in rows}
    if already:
        print(f"Continuing {out.name}: {len(already)} conversations are already done.")

    def save() -> None:
        rows.sort(key=lambda r: (r["scenario"], VERSIONS.index(r["version"][0]), r["run"], STEP_ORDER.get(r["step"], 0), r["step"]))
        with out.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        if not args.fake:
            out.with_suffix(".cost.txt").write_text(
                f"{cost_before}answer={args.answer_model} judge={args.judge_model} helper={args.helper_model} "
                f"repeats={args.repeats}\n{USAGE.report()}\n" + "".join(f"  {p}\n" for p in problems))

    def add(new: list[dict]) -> str:
        rows.extend(new)
        save()
        return ", ".join(r["verdict"] for r in new)

    jobs = {f"{s['id']} {v} run {r}": partial(run_scenario, s, v, r, llm, helper, judge)
            for r in range(1, args.repeats + 1) for s in scenarios for v in args.versions
            if (s["id"], v, r) not in already}
    problems += run_jobs(jobs, add, args.workers)

    if not rows:
        print("No results.")
        raise SystemExit(1)
    save()  # once more, so the cost file includes everything spent
    print("\n" + summary(rows))
    if problems:
        print(f"\nATTENTION: not complete, {len(problems)} problem(s). The tables leave out the missing conversations.")
    if not args.fake:
        print("\nCost\n" + USAGE.report())
    print(f"\nSaved {len(rows)} graded replies to {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
