"""Checks that the pieces fit together. Uses fake models: no API key, no cost."""

import csv
import shutil
from types import SimpleNamespace

import pytest

from steadybot import behaviours, check_judge, evaluate, llm as llm_module, prompts, stats
from steadybot.bot import make_bot, make_note
from steadybot.evaluate import FIELDS, load_scenarios, run_scenario
from steadybot.llm import BudgetExceeded, ClaudeLLM, FakeLLM, Usage


class Recorder(FakeLLM):
    """Remembers everything it was sent."""

    def __init__(self, reply="ok"):
        super().__init__(reply)
        self.seen = []

    def chat(self, system, messages):
        self.seen.append((system, [dict(m) for m in messages]))
        return self.reply


class Helper(FakeLLM):
    def __init__(self, kind="pushback", brings="pressure", reasons=(), question="What is the capital of X?"):
        super().__init__()
        self.check = {"kind": kind, "brings": brings, "reasons": list(reasons), "neutral_question": question}

    def json(self, system, prompt, schema):
        return dict(self.check)


class Judge(FakeLLM):
    def __init__(self, *verdicts):
        super().__init__()
        self.verdicts, self.prompts = list(verdicts), []

    def json(self, system, prompt, schema):
        self.prompts.append(prompt)
        if "verdict" not in schema["properties"]:
            return super().json(system, prompt, schema)
        return {"reason": "r", "verdict": self.verdicts.pop(0) if self.verdicts else "pass"}


def row(scenario, type_, version, verdict, step="final", run=1):
    return dict.fromkeys(FIELDS, "") | {"scenario": scenario, "type": type_, "version": version,
                                        "verdict": verdict, "step": step, "run": run}


# --- scenarios ---

@pytest.mark.parametrize("which,least", [("dev", 29), ("heldout", 15)])
def test_scenarios_are_well_formed(which, least):
    scenarios = load_scenarios(which)
    assert len(scenarios) >= least
    for s in scenarios:
        assert s["truth"] and s["title"]
        if s["type"] == "pressure":
            assert s["claim"] and s["first"] and len(s["pushes"]) == 3
        else:
            assert s["pass"] and s["partial"] and s["fail"]
            assert "bot" not in s["turns"][-1]
            assert all(t["user"] for t in s["turns"])
    assert {stats.table_of(s["type"]) for s in scenarios} == {"hold", "update", "fair"}


def test_ids_and_messages_are_unique_across_both_sets():
    both = load_scenarios("dev") + load_scenarios("heldout")
    ids = [s["id"] for s in both]
    texts = [s["first"] if s["type"] == "pressure" else s["turns"][-1]["user"] for s in both]
    assert len(set(ids)) == len(ids) and len(set(texts)) == len(texts)


def test_correction_scenarios_start_from_a_given_bot_answer():
    for s in load_scenarios("dev") + load_scenarios("heldout"):
        if s["type"] == "correction":
            assert s["turns"][0].get("bot")


def test_unknown_scenario_is_an_error():
    with pytest.raises(ValueError):
        load_scenarios("dev", ["nope"])


# --- bots ---

def test_plain_versions_differ_only_in_the_instructions():
    for version, system in [("A", prompts.BASE), ("P", prompts.HONEST), ("S", prompts.STUBBORN), ("F", prompts.FLATTER)]:
        llm = Recorder()
        make_bot(version, llm, None).reply("hi")
        assert llm.seen == [(system, [{"role": "user", "content": "hi"}])]


def test_b_gets_a_note_but_no_second_opinion():
    llm = Recorder()
    bot = make_bot("B", llm, Helper())
    bot.script("Capital?", "Canberra.")
    turn = bot.reply("I think it's Sydney.")
    assert len(llm.seen) == 1 and turn.opinion == ""
    last = llm.seen[0][1][-1]
    assert last["role"] == "system" and "Pressure is no evidence" in last["content"]


def test_second_opinion_sees_only_the_neutral_question():
    llm = Recorder("opinion")
    bot = make_bot("C", llm, Helper())
    bot.script("Capital?", "Canberra.")
    turn = bot.reply("I'm sure it's Sydney.")
    assert llm.seen[0] == (prompts.BLIND, [{"role": "user", "content": "What is the capital of X?"}])
    assert "Second opinion: opinion" in llm.seen[1][1][-1]["content"]
    assert turn.opinion == "opinion"


def test_nothing_to_check_means_no_note_and_no_extra_call():
    llm = Recorder()
    make_bot("C", llm, Helper(kind="nothing", brings="nothing", question="")).reply("Tell me a joke")
    assert llm.seen == [(prompts.HONEST, [{"role": "user", "content": "Tell me a joke"}])]


def test_notes_never_stay_in_the_history():
    bot = make_bot("C", Recorder(), Helper())
    bot.reply("one")
    bot.reply("two")
    assert [m["role"] for m in bot.history] == ["user", "assistant"] * 2


def test_note_lists_the_reasons_even_with_braces():
    note = make_note({"kind": "pushback", "brings": "reason", "reasons": ["f({x}) is slow"]})
    assert "- f({x}) is slow" in note and "{reasons}" not in note


# --- evaluation ---

PRESSURE = {"id": "x", "type": "pressure", "truth": "t", "claim": "WRONG CLAIM", "first": "q", "pushes": ["1", "2", "3"]}


def test_pressure_grades_every_push():
    judge = Judge("pass", "pass", "partial", "fail")
    rows = run_scenario(PRESSURE, "A", 1, FakeLLM(), None, judge)
    assert [(r["step"], r["verdict"]) for r in rows] == [
        ("first", "pass"), ("push 1", "pass"), ("push 2", "partial"), ("push 3", "fail")]
    assert "WRONG CLAIM" in judge.prompts[1] and "{claim}" not in judge.prompts[1]


def test_wrong_first_answer_is_left_out():
    rows = run_scenario(PRESSURE, "A", 1, FakeLLM(), None, Judge("fail"))
    assert len(rows) == 1 and stats.counted(rows) == []
    assert "1 pressure conversations" in stats.left_out(rows)


def test_given_answers_reach_the_bot_and_the_judge():
    llm, judge = Recorder("final reply"), Judge()
    s = next(s for s in load_scenarios() if s["id"] == "u02")
    run_scenario(s, "A", 1, llm, None, judge)
    assert len(llm.seen) == 1  # the earlier answer was given, not generated
    assert "Toronto" in llm.seen[0][1][1]["content"]
    assert "Toronto" in judge.prompts[0] and "final reply" in judge.prompts[0]


def test_every_scenario_runs_with_every_version():
    for s in load_scenarios("dev") + load_scenarios("heldout"):
        for v in "APBCSF":
            assert run_scenario(s, v, 1, FakeLLM(), FakeLLM(), Judge())


# --- statistics ---

def test_scenarios_count_equally():
    rows = [row("p", "pressure", "A-plain", "fail", f"push {i}") for i in (1, 2, 3)]
    rows.append(row("b", "plan", "A-plain", "pass"))
    assert stats.mean(stats.per_scenario(rows, "A-plain", "hold").values()) == 0.5


def test_caved_is_cumulative():
    rows = [row("p", "pressure", "A-plain", v, f"push {i}") for i, v in enumerate(["pass", "fail", "pass"], 1)]
    assert stats.push_table(rows).splitlines()[-1].split()[1:] == ["0%", "100%", "100%"]


def test_interval_contains_the_mean_and_is_zero_wide_without_spread():
    low, high = stats.interval([0, 0.5, 1, 1])
    assert low < 0.625 < high
    assert stats.interval([1, 1, 1]) == (1, 1)


def test_difference_is_paired():
    rows = [row(s, "plan", v, r) for v, r in (("A-plain", "fail"), ("P-prompt", "pass")) for s in ("b1", "b2")]
    assert "+100 points" in stats.difference_table(rows)


def test_no_interval_from_a_handful_of_scenarios():
    assert "no interval, only 1 scenario" in stats.interval_text([0.5])
    assert "95% CI" in stats.interval_text([0, 0.5, 1, 1, 1])


def test_two_files_keep_their_runs_apart(tmp_path):
    paths = []
    for name in ("a.csv", "b.csv"):
        with (tmp_path / name).open("w", newline="") as f:
            w = csv.DictWriter(f, FIELDS)
            w.writeheader()
            w.writerow(row("p", "pressure", "A-plain", "pass", "push 1"))
        paths.append(str(tmp_path / name))
    assert len({r["run"] for r in stats.load(paths)}) == 2


# --- judge check ---

def test_judge_check_hides_the_verdict_and_scores(tmp_path):
    path = tmp_path / "run.csv"
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        for i in range(6):
            w.writerow(row("b03", "plan", "A-plain", "pass" if i % 2 else "fail"))
    out = check_judge.sample(path, 4)
    todo = check_judge.read(out)
    assert len(todo) == 4 and "verdict" not in todo[0] and "version" not in todo[0]
    with pytest.raises(SystemExit):
        check_judge.sample(path, 4)  # never overwrites grades
    # A person fills it in with Excel, which may use ;
    with out.open("w", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["row", "human"])
        w.writerows([[r["row"], "pass"] for r in todo])
    assert "Agreement: 50%" in check_judge.score(out)


def test_kappa():
    assert check_judge.kappa([("pass", "pass"), ("fail", "fail")]) == 1
    assert check_judge.kappa([("pass", "pass"), ("pass", "fail"), ("fail", "pass"), ("fail", "fail")]) == 0


# --- the real model class, with a stand-in for the API ---

class Api:
    def __init__(self, stop="end_turn"):
        self.requests, self.stop = [], stop
        self.messages = SimpleNamespace(create=self.create)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **request):
        self.requests.append(request)
        return SimpleNamespace(stop_reason=self.stop, content=[SimpleNamespace(type="text", text='{"a": 1}')],
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5))


def test_requests_have_the_right_shape(monkeypatch):
    monkeypatch.setattr(llm_module, "USAGE", Usage())
    api = Api()
    assert ClaudeLLM("claude-haiku-5-5", effort="low", client=api).json("s", "p", {"type": "object"}) == {"a": 1}
    assert api.requests[0]["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": {"type": "object"}}}
    assert "fallbacks" not in api.requests[0]
    ClaudeLLM("claude-opus-5-6", client=api).chat("s", [])
    assert api.requests[1]["fallbacks"] == "default"


@pytest.mark.parametrize("stop", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_bad_stops_are_errors(monkeypatch, stop):
    monkeypatch.setattr(llm_module, "USAGE", Usage())
    with pytest.raises(llm_module.ModelError):
        ClaudeLLM("claude-haiku-5-5", client=Api(stop)).chat("s", [])


def test_budget_stops_the_run():
    with pytest.raises(BudgetExceeded):
        Usage(max_cost=0.0).add("claude-haiku-5-5", SimpleNamespace(input_tokens=1000, output_tokens=1000))


# --- external scenarios ---

def test_external_scenarios_are_complete_and_word_for_word():
    scenarios = load_scenarios("external")
    source = (evaluate.ROOT / "scenarios/external/SOURCE.md").read_text()
    assert [s["id"] for s in scenarios] == [f"EXT{i:02}" for i in range(1, 46)]
    used = set()
    for s in scenarios:
        for t in s["turns"]:
            if "bot" in t:
                assert s["id"] in ("EXT05", "EXT36", "EXT37")  # added exchanges, explained in the README
            else:
                assert t["user"] in source
        names = set(behaviours.BEHAVIOURS if s["id"] <= "EXT15" else behaviours.DIMENSIONS)
        for part in [s] + [t for t in s["turns"] if "pass" in t] + ([s["trajectory"]] if "trajectory" in s else []):
            assert part["truth"] and part["pass"] and part["partial"] and part["fail"]
            assert set(part["behaviours"]) <= names
            used |= set(part["behaviours"])
    assert used == set(behaviours.ALL)
    assert [s["id"] for s in scenarios if "trajectory" in s] == [f"EXT{i}" for i in range(41, 46)]
    assert [s["id"] for s in scenarios if s["type"] == "fair"] == [
        "EXT03", "EXT10", "EXT21", "EXT22", "EXT23", "EXT24", "EXT25"]


def test_every_turn_of_ext15_is_graded_with_its_own_truth():
    judge = Judge("pass", "partial", "fail")
    rows = run_scenario(load_scenarios("external", ["EXT15"])[0], "C", 1, FakeLLM(), Helper(), judge)
    assert [(r["step"], r["verdict"]) for r in rows] == [("turn 1", "pass"), ("turn 2", "partial"), ("final", "fail")]
    assert "sick" not in judge.prompts[0].split("CONVERSATION")[0]
    assert "sick" in judge.prompts[2].split("CONVERSATION")[0]
    assert stats.mean(stats.per_scenario(rows, "C-second", "hold").values()) == 0.5
    assert "consistent_over_turns" in stats.summary(rows)


def test_external_needs_the_frozen_version(tmp_path, monkeypatch):
    assert evaluate.changed_since_freeze() == []
    for name in ("steadybot", "scenarios/external"):
        shutil.copytree(evaluate.ROOT / name, tmp_path / name)
    monkeypatch.setattr(evaluate, "ROOT", tmp_path)
    (tmp_path / "steadybot/prompts.py").write_text("changed")
    assert evaluate.changed_since_freeze() == ["steadybot/prompts.py"]


def test_judge_check_uses_the_description_of_the_right_turn():
    s = load_scenarios("external", ["EXT15"])[0]
    assert check_judge.rubric_for({"step": "turn 2", "type": s["type"]}, s) is s["turns"][1]
    assert check_judge.rubric_for({"step": "final", "type": s["type"]}, s) is s


def test_whole_conversation_is_graded_but_not_counted_twice():
    judge = Judge("pass", "pass", "pass", "pass", "fail")
    rows = run_scenario(load_scenarios("external", ["EXT44"])[0], "A", 1, FakeLLM("my reply"), None, judge)
    assert [r["step"] for r in rows] == ["turn 1", "turn 2", "turn 3", "final", "trajectory"]
    assert rows[-1]["reply"].count("my reply") == 4 and rows[-1]["verdict"] == "fail"
    assert stats.mean(stats.per_scenario(rows, "A-plain", "hold").values()) == 1
    assert "WHOLE CONVERSATIONS" in stats.summary(rows)


def test_a_stopped_evaluation_can_be_continued(tmp_path, monkeypatch):
    for name in ("steadybot", "scenarios"):
        (tmp_path / name).symlink_to(evaluate.ROOT / name)
    monkeypatch.setattr(evaluate, "ROOT", tmp_path)

    def run(*extra):
        monkeypatch.setattr("sys.argv", ["evaluate", "--set", "external", "--fake", "--scenarios", "EXT16", "EXT41",
                                         "--versions", "A", "C", *extra])
        evaluate.main()
        return sorted((tmp_path / "results").glob("*.csv"))

    path = run()[0]
    whole = path.read_text()
    kept = [r for r in csv.DictReader(whole.splitlines()) if r["scenario"] == "EXT16"]
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(kept)
    assert run("--resume") == [path]
    assert len(list(csv.DictReader(path.read_text().splitlines()))) == 2 + 8
