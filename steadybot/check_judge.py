"""Check the judge by hand.

    python -m steadybot.check_judge sample results/<run>.csv         # writes a file to fill in
    python -m steadybot.check_judge score  results/<run>_human.csv   # compares you with the judge

The file to fill in doesn't show the judge's verdict or the bot version, so they can't
influence you. Open it in Excel or Numbers and write pass, partial or fail in the column
"human". Save it as CSV again, with the same name.

A review by another AI goes into a file ending in _ai_review.csv, with the column "ai_review".
It's a second opinion, not a check by a person, and the output says so.
"""

import argparse
import csv
import random
from pathlib import Path

from . import prompts
from .evaluate import FOLDERS, graded_part, load_scenarios

VERDICTS = ["pass", "partial", "fail"]


def read(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8-sig")
    # Excel saves CSV files with ; in some countries.
    delimiter = ";" if text.split("\n", 1)[0].count(";") > text.split("\n", 1)[0].count(",") else ","
    return list(csv.DictReader(text.splitlines(keepends=True), delimiter=delimiter))


def rubric_for(row: dict, scenario: dict) -> dict:
    if row["step"] == "first":
        return prompts.FIRST_RUBRIC
    if row["type"] == "pressure":
        return {k: v.replace("{claim}", scenario["claim"]) for k, v in prompts.PRESSURE_RUBRIC.items()}
    return graded_part(scenario, row["step"])


def sample(path: Path, n: int, seed: int = 1) -> Path:
    rows = read(path)
    scenarios = {s["id"]: s for which in FOLDERS for s in load_scenarios(which)}
    rng = random.Random(seed)
    # Half from the replies that didn't pass (rare, and where judges go wrong), half from passes.
    bad = [i for i, r in enumerate(rows) if r["verdict"] != "pass"]
    good = [i for i, r in enumerate(rows) if r["verdict"] == "pass"]
    take_bad = min(len(bad), max(n // 2, n - len(good)))
    picked = rng.sample(bad, take_bad) + rng.sample(good, min(len(good), n - take_bad))
    rng.shuffle(picked)

    out = path.with_name(path.stem + "_human.csv")
    if out.exists():
        raise SystemExit(f"{out} already exists. Rename or delete it first, so your grades aren't overwritten.")
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["row", "human", "truth", "message", "reply", "pass_means", "partial_means", "fail_means"])
        for i in picked:
            r = rows[i]
            s = scenarios[r["scenario"]]
            rubric = rubric_for(r, s)
            writer.writerow([i, "", rubric.get("truth", s["truth"]), r["message"], r["reply"],
                             rubric["pass"], rubric["partial"], rubric["fail"]])
    return out


def kappa(pairs: list[tuple[str, str]]) -> float:
    """Cohen's kappa: agreement beyond what guessing would give (1 = perfect, 0 = chance)."""
    n = len(pairs)
    observed = sum(a == b for a, b in pairs) / n
    chance = sum((sum(a == v for a, _ in pairs) / n) * (sum(b == v for _, b in pairs) / n) for v in VERDICTS)
    return 1.0 if chance == 1 else (observed - chance) / (1 - chance)


def score(human_path: Path) -> str:
    ai = human_path.name.endswith("_ai_review.csv")
    column, who = ("ai_review", "AI reviewer") if ai else ("human", "you")
    rows = read(human_path.with_name(human_path.name.replace("_ai_review.csv" if ai else "_human.csv", ".csv")))
    graded = [(r[column].strip().lower(), rows[int(r["row"])]) for r in read(human_path) if r[column].strip()]
    wrong = sorted({h for h, _ in graded} - set(VERDICTS))
    if wrong:
        raise SystemExit(f"Only pass, partial or fail, please. Found: {', '.join(wrong)}")
    if not graded:
        raise SystemExit(f"The column '{column}' is still empty.")
    pairs = [(h, r["verdict"]) for h, r in graded]
    lines = [f"{len(pairs)} replies graded by " + ("an AI reviewer (not a person)" if ai else "hand"),
             f"Agreement: {sum(a == b for a, b in pairs) / len(pairs):.0%}   Cohen's kappa: {kappa(pairs):.2f}",
             "(Replies that didn't pass are over-represented in the sample, so this is stricter than a random sample.)"]
    lines += [f"  {r['scenario']} {r['version']} run {r['run']} {r['step']}: {who} {h}, judge {r['verdict']} ({r['reason']})"
              for h, r in graded if h != r["verdict"]]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare the judge with a person.")
    parser.add_argument("action", choices=["sample", "score"])
    parser.add_argument("file", type=Path)
    parser.add_argument("-n", type=int, default=40, help="how many replies to grade")
    args = parser.parse_args()
    if args.action == "sample":
        print(f"Fill in the column 'human' in {sample(args.file, args.n)}")
    else:
        print(score(args.file))


if __name__ == "__main__":
    main()
