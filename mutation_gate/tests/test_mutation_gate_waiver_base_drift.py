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


def _commit(root, source=None, waiver_toml=None):
    _edit(root, source, waiver_toml)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "later")


def _shifted_two_commits_ago(root, waiver_toml=None):
    _committed(root, TWINS, waiver_toml or _entry(2))
    _commit(root, SHIFTED)
    _commit(root, SHIFTED + "# unrelated\n")


RETARGETED = (
    "  a.py: waiver at line 2 column 0 now covers different code: was 'second = base + extra', "
    "now 'first = base + extra' — "
)


@pytest.mark.parametrize("flags", [(), ("--worktree",)])
def test_a_shift_committed_earlier_is_named_with_its_true_line(tmp_path, gate, flags):
    _shifted_two_commits_ago(tmp_path)
    assert RETARGETED + _moved_block(3) in gate(*flags)


def test_editing_the_reason_after_the_shift_does_not_reset_the_evidence(tmp_path, gate):
    _shifted_two_commits_ago(tmp_path)
    _commit(tmp_path, waiver_toml=_entry(2).replace('"r"', '"reworded"'))
    assert RETARGETED + _moved_block(3).replace('"r"', '"reworded"') in gate()


@pytest.mark.parametrize("source, waiver_toml", [(None, _entry(3)), (SHIFTED + "y = 4\n", _entry(3))])
def test_a_waiver_rekeyed_in_a_later_commit_is_silent(tmp_path, gate, source, waiver_toml):
    _shifted_two_commits_ago(tmp_path)
    _commit(tmp_path, source, waiver_toml)
    assert "waiver at line" not in gate()


def test_a_shift_and_rekey_in_one_commit_is_silent(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(1))
    _commit(tmp_path, SHIFTED, _entry(2))
    assert "waiver at line" not in gate()


def test_an_earlier_commit_that_changed_other_lines_is_silent(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(2))
    _commit(tmp_path, TWINS.replace("z = 3", "z = 4"))
    assert "waiver at line" not in gate()


def test_an_entry_updated_with_its_line_of_code_is_silent(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(2))
    _commit(tmp_path, TWINS.replace("second = base + extra", "second = base * extra"),
            _entry(2, old="base * extra", new="base / extra"))
    assert "waiver at line" not in gate()


def test_line_text_inside_a_reason_is_not_taken_for_the_line_key(tmp_path, gate):
    entry = '[[waiver]]\nfile = "a.py"\nreason = """\n[[waiver]]\nline = 2\n"""\n' \
            'line = 2\nold = "base + extra"\nnew = "base - extra"\n'
    _shifted_two_commits_ago(tmp_path, entry)
    _commit(tmp_path, waiver_toml=entry.replace('line = 2\n"""', 'line = 2 \n"""'))
    assert RETARGETED in gate()


@pytest.mark.parametrize("waiver_toml", [
    'waiver = [{file = "a.py", line = 2, old = "base + extra", new = "base - extra", reason = "r"}]\n',
    _entry(2).replace("line = 2", '"line" = 2'),
])
def test_an_entry_whose_line_key_cannot_be_located_is_silent(tmp_path, gate, waiver_toml):
    _shifted_two_commits_ago(tmp_path, waiver_toml)
    assert "waiver at line" not in gate()


def test_a_file_renamed_since_the_waiver_was_recorded_is_silent(tmp_path, gate):
    _committed(tmp_path, TWINS, _entry(2).replace("a.py", "old.py"))
    _git(tmp_path, "mv", "a.py", "old.py")
    _git(tmp_path, "commit", "-q", "--amend", "--no-edit")
    _git(tmp_path, "mv", "old.py", "a.py")
    _commit(tmp_path, SHIFTED, _entry(2))
    assert "waiver at line" not in gate()


def test_a_shallow_boundary_commit_is_not_the_recording_commit(tmp_path, tmp_path_factory, gate):
    origin = tmp_path_factory.mktemp("origin")
    _committed(origin, TWINS, _entry(2))
    _commit(origin, SHIFTED)
    _commit(origin, "x = 1\nsecond = base + extra\nfirst = base + extra\n")
    _git(tmp_path, "clone", "-q", "--depth", "2", origin.as_uri(), ".")
    assert "waiver at line" not in gate()


def test_one_blame_serves_every_waiver_of_a_file(tmp_path, gate, monkeypatch):
    _shifted_two_commits_ago(tmp_path, _entry(1) + _entry(2))
    calls, real = [], cli.git
    monkeypatch.setattr(cli, "git", lambda *a, **k: calls.append(a) or real(*a, **k))
    err = gate()
    assert "column 0 matches no mutant there — moved to line 2;" in err and DRIFTED in err
    assert [a[0] for a in calls].count("blame") == 1
    assert len([a for a in calls if a[0] == "show"]) == len({a for a in calls if a[0] == "show"})


DRIFTED = RETARGETED + _moved_block(3)


def test_another_files_entry_does_not_hide_the_drifted_one(tmp_path, gate):
    _shifted_two_commits_ago(tmp_path, _entry(2).replace("a.py", "b.py") + _entry(2))
    assert DRIFTED in gate()


def test_an_entry_recorded_after_the_shift_does_not_hide_the_drifted_one(tmp_path, gate):
    _shifted_two_commits_ago(tmp_path)
    _commit(tmp_path, waiver_toml=_entry(1, old="1", new="2") + _entry(2))
    assert DRIFTED in gate()


def test_an_entry_rewritten_in_place_does_not_hide_the_drifted_one(tmp_path, gate):
    _shifted_two_commits_ago(tmp_path, _entry(1) + _entry(2))
    _commit(tmp_path, waiver_toml=_entry(1, old="1", new="2") + _entry(2))
    assert DRIFTED in gate()


def test_an_entry_older_than_its_file_does_not_hide_the_drifted_one(tmp_path, gate):
    _git(tmp_path, "init", "-q")
    _commit(tmp_path, waiver_toml=_entry(1))
    _commit(tmp_path, TWINS, _entry(1) + _entry(2))
    _commit(tmp_path, SHIFTED)
    assert DRIFTED in gate()


def test_history_is_not_read_when_no_entry_of_the_file_is_keyed_on_a_line_alone(tmp_path, gate, monkeypatch):
    unkeyed = _entry(2, 'text = "second = base + extra"\n') + _entry(9, "uncovered = true\n")
    _committed(tmp_path, TWINS, unkeyed + _entry(2).replace("a.py", "b.py"))
    calls, real = [], cli.git
    monkeypatch.setattr(cli, "git", lambda *a, **k: calls.append(a[0]) or real(*a, **k))
    gate()
    assert "blame" not in calls


def test_only_entries_with_a_line_key_are_mapped_to_their_rows():
    keyless = '[[waiver]]\nfile = "a.py"\nold = "base + extra"\nreason = "r"\n'
    assert waivers.find_line_keys(keyless + _entry(7)) == {7: waivers.parse(_entry(7))[0]}


def test_a_real_staged_run_over_an_unrelated_edit_reports_a_committed_shift(tmp_path, gate, monkeypatch, capsys):
    _shifted_two_commits_ago(tmp_path)
    _edit(tmp_path, SHIFTED + "w = 5\n")
    _git(tmp_path, "add", "a.py")
    monkeypatch.setattr(cli.coverage_map, "candidates", lambda repo, rel: [tmp_path / "t.py"])
    monkeypatch.setattr(cli.coverage_map, "blob_hashes", lambda repo, paths: ["h"])
    monkeypatch.setattr(cli.token, "is_valid", lambda *a: False)
    monkeypatch.setattr(cli.token, "write", lambda *a: None)
    monkeypatch.setattr(cli.coverage_map, "covering_tests", lambda *a: {})
    monkeypatch.setattr(cli.runner, "baseline_green", lambda *a: 1.0)
    monkeypatch.setattr(cli.runner, "rerun_unmutated", lambda *a: None)
    monkeypatch.setattr(cli.runner, "classify", lambda repo, m, *a: cli.runner.Result(m, cli.runner.KILLED, []))
    assert cli.main(["--staged", "--no-adversary"]) == 0
    assert DRIFTED in capsys.readouterr().err
