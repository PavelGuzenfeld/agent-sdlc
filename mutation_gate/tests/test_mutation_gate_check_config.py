"""Intent: #607 — `mutation-gate check-config` prints `test_command` rendered
with an example `{tests}` value, and a single-brace `${VAR}` exits non-zero
naming `test_command` and the doubled-brace fix, instead of failing later
inside a gate run."""

from pathlib import Path

import pytest

from mutation_gate import check_config, cli
from mutation_gate.repo import Config, GateError, LanguageConfig, Repo
from mutation_gate.waivers import WAIVERS_NAME

HEADERLESS_BLOCK = (
    '[[waiver]]\nfile = "a.py"\nreason = "first"\n\nfile = "b.py"\nreason = "second"\n'
)


def _check(
    monkeypatch, tmp_path: Path, test_command: str, languages: dict[str, LanguageConfig] = {}
) -> int:
    config = Config(test_command=test_command, languages=languages)
    repo = Repo(root=tmp_path, origin="", remotes=(), config=config)
    monkeypatch.setattr(check_config, "discover", lambda: repo)
    return cli.main(["check-config"])


def test_valid_test_command_prints_rendered_with_example_tests(monkeypatch, tmp_path, capsys):
    assert _check(monkeypatch, tmp_path, "pytest -q {tests} -k ${{VAR}}") == 0
    captured = capsys.readouterr()
    assert captured.out == "pytest -q tests/test_example.py -k ${VAR}\n"
    assert captured.err == ""


def test_single_brace_env_var_exits_nonzero_naming_test_command_and_doubled_braces(
    monkeypatch, tmp_path, capsys
):
    exit_code = _check(monkeypatch, tmp_path, "pytest ${HOME} {tests}")
    captured = capsys.readouterr()
    assert exit_code != 0
    assert captured.out == ""
    assert "test_command" in captured.err
    assert "HOME" in captured.err
    assert "${{VAR}}" in captured.err


def test_help_flag_is_parsed_by_the_check_config_subcommand(capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(["check-config", "--help"])
    assert stop.value.code == 0
    assert "usage: mutation-gate check-config" in capsys.readouterr().out


def test_outside_a_git_repository_check_config_refuses_with_exit_two(monkeypatch, capsys):
    def not_a_repository():
        raise GateError("fatal: not a git repository")

    monkeypatch.setattr(check_config, "discover", not_a_repository)
    assert cli.main(["check-config"]) == 2
    assert "mutation-gate check-config refused: fatal: not a git repository" in capsys.readouterr().err


def test_every_language_test_command_is_printed_after_the_top_level_one(
    monkeypatch, tmp_path, capsys
):
    languages = {
        "py": LanguageConfig(test_command="pytest {tests} -k ${{VAR}}"),
        "ts": LanguageConfig(test_command="vitest run {tests}"),
    }
    assert _check(monkeypatch, tmp_path, "pytest -q {tests}", languages) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "pytest -q tests/test_example.py\n"
        "languages.py: pytest tests/test_example.py -k ${VAR}\n"
        "languages.ts: vitest run tests/test_example.py\n"
    )
    assert captured.err == ""


def test_single_brace_language_override_exits_nonzero_naming_that_language(
    monkeypatch, tmp_path, capsys
):
    languages = {
        "py": LanguageConfig(),
        "ts": LanguageConfig(test_command="vitest ${HOME} {tests}"),
    }
    exit_code = _check(monkeypatch, tmp_path, "pytest -q {tests}", languages)
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "languages.ts.test_command" in captured.err
    assert "languages.py" not in captured.err
    assert "HOME" in captured.err
    assert "${{VAR}}" in captured.err


def test_headerless_waiver_block_exits_nonzero_naming_file_and_line_with_nothing_printed(
    monkeypatch, tmp_path, capsys
):
    (tmp_path / WAIVERS_NAME).write_text(HEADERLESS_BLOCK)
    exit_code = _check(monkeypatch, tmp_path, "pytest -q {tests}")
    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert captured.err.startswith(f"mutation-gate check-config refused: {WAIVERS_NAME}: ")
    assert "(at line 5, column" in captured.err


def test_well_formed_waiver_file_does_not_stop_check_config(monkeypatch, tmp_path, capsys):
    (tmp_path / WAIVERS_NAME).write_text('[[waiver]]\nfile = "a.py"\nreason = "first"\n')
    assert _check(monkeypatch, tmp_path, "pytest -q {tests}") == 0
    captured = capsys.readouterr()
    assert captured.out == "pytest -q tests/test_example.py\n"
    assert captured.err == ""
