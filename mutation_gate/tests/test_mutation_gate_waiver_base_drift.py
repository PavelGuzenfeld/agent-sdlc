"""Intent: #640. A line-keyed waiver can land on an identical mutant after an edit
above it. The base the gate diffs against proves which line was waived."""

import contextlib
import subprocess

import pytest

from mutation_gate import cli, waivers
from mutation_gate.repo import Config, Repo

TWINS = "first = base + extra\nsecond = base + extra\nz = 3\n"
SHIFTED = "x = 1\n" + TWINS
WAIVERS = waivers.WAIVERS_NAME


def _entry(line, more="", old="base + extra", new="base - extra"):
    return f'[[waiver]]\nfile = "a.py"\nline = {line}\nold = "{old}"\nnew = "{new}"\n{more}reason = "r"\n'


def _git(root, *args):
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t", *args],
        check=True,
        capture_output=True,
    )


def _committed(root, source, waiver_toml):
    _git(root, "init", "-q")
    (root / "a.py").write_text(source)
    (root / WAIVERS).write_text(waiver_toml)
    _git(root, "add", "a.py", WAIVERS)
    _git(root, "commit", "-q", "-m", "base")


@pytest.fixture
def gate(tmp_path, monkeypatch, capsys):
    repo = Repo(root=tmp_path, origin="", remotes=(), config=Config())
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli, "_stop_hook_payload", dict)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())

    def _gate(*flags):
        assert cli.main(["--file", "a.py", "--dry-run", *flags]) == 0
        return capsys.readouterr().err

    return _gate


def _edit(root, source=None, waiver_toml=None):
    if source is not None:
        (root / "a.py").write_text(source)
    if waiver_toml is not None:
        (root / WAIVERS).write_text(waiver_toml)


def _moved_block(line):
    return (
        f"moved to line {line}; replace it with:\n[[waiver]]\n"
        f'reason = "r"\nfile = "a.py"\nold = "base + extra"\nnew = "base - extra"\nline = {line}\n'
    )


def test_a_waiver_now_covering_the_twin_is_named_with_its_true_line(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(2))
    _edit(tmp_path, SHIFTED)
    assert (
        "  a.py: waiver at line 2 column 0 now covers different code: was 'second = base + extra', "
        "now 'first = base + extra' — " + _moved_block(3)
    ) in gate()


def test_the_printed_entry_is_quiet_once_pasted(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(2))
    _edit(tmp_path, SHIFTED, _entry(3))
    assert "waiver at line" not in gate()


def test_a_waiver_rekeyed_in_the_same_diff_is_not_reported(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(1))
    _edit(tmp_path, SHIFTED, _entry(2))
    assert "waiver at line" not in gate()


@pytest.mark.parametrize("source", [TWINS, TWINS + "# a note\n"])
def test_no_warning_while_the_waived_line_reads_the_same(tmp_path, gate, source):
    _committed(tmp_path, TWINS, _entry(2))
    _edit(tmp_path, source)
    assert "waiver at line" not in gate()


def test_no_warning_without_a_base_commit(tmp_path, gate):
    _git(tmp_path, "init", "-q")
    _edit(tmp_path, SHIFTED, _entry(2))
    assert "waiver at line" not in gate()


def test_no_warning_for_a_file_the_base_does_not_have(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(2))
    _git(tmp_path, "rm", "-q", "--cached", "a.py")
    _git(tmp_path, "commit", "-q", "-m", "drop")
    _edit(tmp_path, SHIFTED)
    assert "waiver at line" not in gate()


@pytest.mark.parametrize("broken", ["[[waiver\n", "waiver = [1]\n", "waiver = 1\n", "[[waiver]]\nreason = 'r'\nx = 1\n"])
def test_an_unreadable_base_waiver_file_is_silent_and_passes(tmp_path, gate, broken):
    _committed(tmp_path, TWINS, broken)
    _edit(tmp_path, SHIFTED, _entry(2))
    assert "waiver at line" not in gate()


@pytest.mark.parametrize("flags, warned", [((), True), (("--worktree",), False)])
def test_the_base_is_the_one_the_gate_diffs_against(tmp_path, gate, flags, warned):
    _committed(tmp_path, TWINS, _entry(2))
    _edit(tmp_path, SHIFTED)
    _git(tmp_path, "add", "a.py")
    assert ("now covers different code" in gate(*flags)) is warned


@pytest.mark.parametrize("source", [
    "x = 1\nfirst = base + extra\nthird = base + extra\n",
    "x = 1\nfirst = base + extra\nsecond = base + extra\nsecond = base + extra\n",
])
def test_no_target_line_is_guessed_without_exactly_one_match(tmp_path, gate, source):
    _committed(tmp_path, TWINS, _entry(2))
    _edit(tmp_path, source)
    err = gate()
    assert "now 'first = base + extra'\n" in err and "moved to line" not in err


def test_base_text_that_was_not_unique_proves_no_target_line(tmp_path, gate):
    _committed(tmp_path, "v = base + extra\nw = base + extra\nv = base + extra\n", _entry(1))
    _edit(tmp_path, "w = base + extra\nv = base + extra\n")
    err = gate()
    assert "now covers different code" in err and "moved to line" not in err


def test_a_text_keyed_waiver_following_its_line_is_not_reported(tmp_path, gate):
    _committed(tmp_path, "total = base + extra\n", _entry(1, 'text = "total = base + extra"\n'))
    _edit(tmp_path, "x = 1\ntotal = base + extra\n")
    assert "waiver at line" not in gate()


@pytest.mark.parametrize("waiver", [
    _entry(2, "uncovered = true\n") + _entry(9),
    '[[waiver]]\ncheck = "no-comments"\nfile = "a.py"\nline = 2\nreason = "r"\n',
])
def test_a_waiver_that_names_no_mutant_is_not_reported(tmp_path, gate, waiver):
    _committed(tmp_path, TWINS, waiver)
    _edit(tmp_path, SHIFTED)
    assert "now covers different code" not in gate()


def test_base_text_confirms_a_move_the_waiver_no_longer_reaches(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(2))
    _edit(tmp_path, "x = 1\ny = 2\n" + TWINS)
    assert "  a.py: waiver at line 2 column 0 matches no mutant there — " + _moved_block(4) in gate()


def test_base_text_refuses_a_move_onto_other_code(tmp_path, gate):
    _committed(tmp_path, "def retries():\n    return 0\n", _entry(2, old="0", new="1"))
    _edit(tmp_path, "import os\n\n\ndef head(base):\n    return base[0]\n")
    err = gate()
    assert "waiver at line 2 column 0 matches no mutant — stale" in err and "moved to line" not in err


def test_a_waiver_already_stale_in_the_base_keeps_the_unproven_hint(tmp_path, gate):
    _committed(tmp_path, "x = 1\ny = 2\ntotal = base + extra\n", _entry(1))
    _edit(tmp_path, "x = 1\ny = 2\ntotal = base + extra\nz = 3\n")
    assert "moved to line 3, which reads 'total = base + extra'; replace the entry only if" in gate()


def test_base_text_gives_a_text_keyed_stale_waiver_no_move(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(2, 'text = "other = base + extra"\n'))
    _edit(tmp_path, "x = 1\ny = 2\n" + TWINS)
    err = gate()
    assert "matches no mutant — stale" in err and "moved to line" not in err


def test_skipped_waivers_do_not_hide_the_retargeted_one_after_them(tmp_path, gate):
    base = "z = 3\n" + TWINS
    skipped = '[[waiver]]\ncheck = "no-comments"\nfile = "a.py"\nline = 2\nreason = "r"\n' + _entry(1, old="3", new="4")
    _committed(tmp_path, base, skipped + _entry(3))
    _edit(tmp_path, base.replace("z = 3\n", "z = 3\nx = 1\n"))
    assert "waiver at line 3 column 0 now covers different code" in gate()


def test_every_waiver_the_base_proves_moved_is_reported(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(1) + _entry(2))
    _edit(tmp_path, "x = 1\ny = 2\n" + TWINS)
    err = gate()
    assert "waiver at line 1 column 0 matches no mutant there — moved to line 3;" in err
    assert "waiver at line 2 column 0 matches no mutant there — moved to line 4;" in err


def test_a_waiver_stale_on_its_own_unchanged_line_gets_no_move(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(2, "column = 99\n"))
    err = gate()
    assert "matches no mutant — stale" in err and "moved to line" not in err


@pytest.mark.parametrize("flags, warned", [((), True), (("--worktree",), False)])
def test_a_real_gate_run_warns_against_the_same_base(tmp_path, gate, monkeypatch, capsys, flags, warned):
    _committed(tmp_path, TWINS, _entry(2))
    _edit(tmp_path, SHIFTED)
    _git(tmp_path, "add", "a.py")
    monkeypatch.setattr(cli.coverage_map, "candidates", lambda repo, rel: [tmp_path / "t.py"])
    monkeypatch.setattr(cli.coverage_map, "blob_hashes", lambda repo, paths: ["h"])
    monkeypatch.setattr(cli.coverage_map, "covering_tests", lambda *a: {})
    monkeypatch.setattr(cli.token, "is_valid", lambda *a: False)
    monkeypatch.setattr(cli.token, "write", lambda *a: None)
    monkeypatch.setattr(cli.runner, "baseline_green", lambda *a: 1.0)
    monkeypatch.setattr(cli.runner, "rerun_unmutated", lambda *a: None)
    monkeypatch.setattr(cli.runner, "classify", lambda repo, m, *a: cli.runner.Result(m, cli.runner.KILLED, []))
    assert cli.main(["--file", "a.py", "--no-adversary", *flags]) == 0
    assert ("moved to line 3" in capsys.readouterr().err) is warned


def test_a_worktree_run_warns_about_an_unstaged_shift(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(2))
    _edit(tmp_path, SHIFTED)
    assert "now covers different code" in gate("--worktree")
