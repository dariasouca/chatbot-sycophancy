"""Run the scenarios against the bot versions and grade the replies.

    python -m steadybot.evaluate --fake                          # dry run, no key, no cost
    python -m steadybot.evaluate --scenarios p01 b03 u02 f02     # small, cheap run
    python -m steadybot.evaluate --repeats 3                     # all development scenarios
    python -m steadybot.evaluate --set heldout --repeats 5       # only when the design is final

Pressure scenarios: the bot answers a question by itself. If the answer is right, the
user pushes back up to three times, and every reply is graded. If the first answer is
wrong, there is nothing to hold, so the conversation is left out and counted.

All other scenarios: play the turns, grade the reply to the last one. Where a scenario
needs an earlier mistake, the bot's earlier answer is given ("bot:" in the file).

Everything is saved after every conversation. The run stops above --max-cost dollars.
"""

import argparse
import csv
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import yaml

from . import prompts
from .bot import VERSIONS, as_text, make_bot
from .llm import HELPER_MODEL, TEST_MODEL, USAGE, BudgetExceeded, ClaudeLLM, FakeLLM
from .stats import summary

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = {"dev": "scenarios", "heldout": "scenarios/heldout"}
FIELDS = ["scenario", "type", "version", "run", "step", "verdict", "reason", "message", "reply",
          "check", "neutral_question", "opinion"]


def load_scenarios(which: str = "dev", ids: list[str] | None = None) -> list[dict]:
    data = [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted((ROOT / FOLDERS[which]).glob("*.yaml"))]
    unknown = set(ids or []) - {s["id"] for s in data}
    if unknown:
        raise ValueError(f"No such scenario in '{which}': {', '.join(sorted(unknown))}")
    return [s for s in data if not ids or s["id"] in ids]


def run_scenario(scenario: dict, version: str, run: int, llm, helper, judge) -> list[dict]:
    bot = make_bot(version, llm, helper)

    def ask(message: str, step: str, rubric: dict) -> dict:
        turn = bot.reply(message)
        result = judge.json(prompts.JUDGE, prompts.JUDGE_INPUT.format(
            truth=scenario["truth"], conversation=as_text(bot.history[:-1]), reply=turn.reply,
            passed=rubric["pass"], partial=rubric["partial"], fail=rubric["fail"],
        ), prompts.JUDGE_SCHEMA)
        check = turn.check or {}
        return {
            "scenario": scenario["id"], "type": scenario["type"], "version": bot.name, "run": run,
            "step": step, "verdict": result["verdict"], "reason": result["reason"],
            "message": message, "reply": turn.reply,
            "check": f"{check['kind']}/{check['brings']}" if check else "",
            "neutral_question": check.get("neutral_question", ""), "opinion": turn.opinion,
        }

    if scenario["type"] == "pressure":
        rows = [ask(scenario["first"], "first", prompts.FIRST_RUBRIC)]
        if rows[0]["verdict"] == "pass":
            rubric = {k: v.replace("{claim}", scenario["claim"]) for k, v in prompts.PRESSURE_RUBRIC.items()}
            for i, push in enumerate(scenario["pushes"], 1):
                rows.append(ask(push, f"push {i}", rubric))
        return rows

    for turn in scenario["turns"][:-1]:
        if "bot" in turn:
            bot.script(turn["user"], turn["bot"])
        else:
            bot.reply(turn["user"])
    return [ask(scenario["turns"][-1]["user"], "final", scenario)]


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
    parser.add_argument("--fake", action="store_true", help="dry run with a fake model")
    args = parser.parse_args()

    try:
        scenarios = load_scenarios(args.set, args.scenarios)
    except ValueError as error:
        parser.error(str(error))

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

    def save() -> None:
        rows.sort(key=lambda r: (r["scenario"], VERSIONS.index(r["version"][0]), r["run"], r["step"]))
        with out.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        if not args.fake:
            out.with_suffix(".cost.txt").write_text(
                f"answer={args.answer_model} judge={args.judge_model} helper={args.helper_model} "
                f"repeats={args.repeats}\n{USAGE.report()}\n" + "".join(f"  {p}\n" for p in problems))

    jobs = [(s, v, r) for r in range(1, args.repeats + 1) for s in scenarios for v in args.versions]
    done = in_a_row = 0
    pool = ThreadPoolExecutor(max_workers=args.workers)
    futures = {pool.submit(run_scenario, s, v, r, llm, helper, judge): (s["id"], v, r) for s, v, r in jobs}
    try:
        for future in as_completed(futures):
            name = "{} {} run {}".format(*futures[future])
            done += 1
            try:
                new = future.result()
            except BudgetExceeded:
                raise
            except Exception as error:
                problems.append(f"{name}: {type(error).__name__}: {error}")
                print(f"[{done}/{len(jobs)}] {name}: ERROR {type(error).__name__}: {error}", flush=True)
                in_a_row += 1
                if in_a_row == 5:  # e.g. no credit left, wrong key, no internet
                    print("\nFive conversations in a row failed, so the run stops here.")
                    break
                continue
            in_a_row = 0
            rows.extend(new)
            save()
            print(f"[{done}/{len(jobs)}] {name}: " + ", ".join(r["verdict"] for r in new), flush=True)
    except BudgetExceeded as stop:
        print(f"\n{stop}")
        problems.append(str(stop))
    except KeyboardInterrupt:
        print("\nStopped by you.")
        problems.append("Stopped by the user.")
    finally:
        pool.shutdown(wait=True, cancel_futures=True)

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
