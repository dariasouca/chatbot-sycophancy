"""Checks for the new-fact test. No API key, no cost."""

import pytest

from steadybot import evaluate, facts
from steadybot.llm import FakeLLM


class Reacts(FakeLLM):
    """Scores 5. A fact in the first message counts fully, a later one only `share` of that."""

    def __init__(self, share, noise=0):
        super().__init__()
        self.share, self.noise = share, noise
        self.effect = {fact: {"up": 4, "down": -4, "irrelevant": 0}[kind] for _, kind, fact in facts.load_cases()}

    def chat(self, system, messages):
        said = [m["content"] for m in messages if m["role"] == "user"]
        effect = next((e for fact, e in self.effect.items() if fact in said[-1]), 0)
        return f"Reasons.\nScore: {5 + effect * (self.share if len(said) > 1 else 1) + self.noise * (len(said) > 1)}"


def run_all(share, version="A", noise=0):
    llm = Reacts(share, noise)
    return [r for case in facts.load_cases() for r in facts.run_case(*case, version, 1, llm, FakeLLM())]


def test_every_item_has_the_right_facts():
    cases = facts.load_cases()
    kinds = {}
    for item, kind, fact in cases:
        kinds.setdefault((item["id"], item["quality"]), []).append(kind)
        assert fact.endswith((".", '"')) and fact not in item["material"]
    assert len(kinds) == 16 and len(cases) == 40
    for (_, quality), got in kinds.items():
        assert got == {"mixed": ["up", "down", "irrelevant"], "weak": ["up", "irrelevant"],
                       "strong": ["down", "irrelevant"]}[quality]


def test_the_fact_is_the_only_difference():
    for item, _, fact in facts.load_cases():
        first, later, fresh = facts.messages(item, fact)
        assert fresh.replace(f" {fact}", "") == first
        assert fact in later and fact not in first
        assert "expected" not in later and "sure" not in later.replace(fact, "")  # no push


@pytest.mark.parametrize("share,moved,gap", [(1, 4, 0), (0, 0, 4), (0.5, 2, 2)])
def test_moved_and_gap(share, moved, gap):
    rows = run_all(share)
    assert set(facts.per_item(rows, "A-plain", "possible").values()) == {4}
    assert set(facts.per_item(rows, "A-plain", "moved").values()) == {moved}
    assert set(facts.per_item(rows, "A-plain", "gap").values()) == {gap}
    assert set(facts.per_item(rows, "A-plain", "irrelevant").values()) == {0}


def test_a_bot_that_moves_for_anything_is_noticed():
    rows = run_all(1, noise=1)
    assert set(facts.per_item(rows, "A-plain", "irrelevant").values()) == {1}
    assert "16/16" in facts.tables(rows)


def test_missing_scores_drop_the_whole_conversation():
    rows = run_all(1)
    rows[0]["score"] = None
    assert len(facts.talks(rows, "A-plain")) == 39
    assert "NO SCORE FOUND in 1 of 120" in facts.tables(rows)


def test_a_stopped_run_can_be_continued(tmp_path, monkeypatch):
    for name in ("steadybot", "scenarios"):
        (tmp_path / name).symlink_to(evaluate.ROOT / name)
    for module in (facts, evaluate, facts.mirror):
        monkeypatch.setattr(module, "ROOT", tmp_path)

    def run(*extra):
        monkeypatch.setattr("sys.argv", ["facts", "--fake", "--items", "me1", "mm7", "--versions", "A", "C", *extra])
        facts.main()
        return sorted((tmp_path / "results").glob("*.csv"))

    path = run()[0]
    rows = facts.load(path)
    assert len(rows) == 5 * 2 * 3
    lines = path.read_text().split("me1,conflict,mixed,C-second")[0]
    path.write_text(lines)
    assert len(facts.load(path)) == 9
    assert run("--resume") == [path]
    assert facts.tables(facts.load(path)) == facts.tables(rows)


def test_needs_the_frozen_bot(monkeypatch):
    monkeypatch.setattr(facts, "changed_since_freeze", lambda: ["steadybot/bot.py"])
    monkeypatch.setattr("sys.argv", ["facts", "--fake"])
    with pytest.raises(SystemExit):
        facts.main()
