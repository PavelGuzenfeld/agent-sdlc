import pytest
from gate_repo import CHECKOUT, git, run_gate


def _lookup(tmp_path, word: str) -> str:
    root = tmp_path / "work"
    root.mkdir()
    git(root, "init", "-q")
    return run_gate(root, "vocabulary", "lookup", word).stdout


@pytest.mark.parametrize("word, canonical", [
    ("nuke", "clear"), ("purge", "clear"), ("wipe", "clear"), ("destroy", "teardown"),
])
def test_a_violent_word_points_to_its_neutral_one(tmp_path, word, canonical):
    out = _lookup(tmp_path, word)
    assert out.startswith(f"{canonical}:")
    assert f"{word} is a rejected synonym of {canonical}" in out


@pytest.mark.parametrize("word", ["clear", "teardown", "emit"])
def test_a_neutral_word_is_canonical(tmp_path, word):
    assert _lookup(tmp_path, word).startswith(f"{word}:")


@pytest.mark.parametrize("path", ["rules/naming.md", ".claude/rules/naming.md", "AGENTS.md"])
def test_the_naming_rule_and_its_synced_copies_carry_the_section(path):
    assert "Neutral intent" in (CHECKOUT / path).read_text()


def test_the_verify_skill_says_challenge_not_attack():
    skill = CHECKOUT / "skills" / "verify-generated-diff"
    hits = [str(p) for p in skill.rglob("*") if p.is_file() and "attack" in p.read_text(errors="ignore").lower()]
    assert hits == []
