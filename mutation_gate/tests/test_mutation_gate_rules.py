"""Intent: #73 (decisions 3, 5 and 8 of #71) — the rules live in each opted-in
repo as .claude/rules/*.md, written from the installed package by
`mutation-gate rules sync` and held byte-exact there by `rules check`.
Only git root discovery is stubbed (the test image has no git); the config
load, the packaged files and the CLI entry point are real."""

import re
from pathlib import Path

import pytest

from mutation_gate import cli, rules, vocabulary
from mutation_gate.repo import Config, GateError, Repo

SCOPED = "filters/"
PACKAGED = sorted(p.name for p in rules.RULES_DIR.glob("*.md"))
UNSCOPED = [name for name in PACKAGED if name != rules.SCOPED_RULE]

AGENTS_BEGIN = "<!-- BEGIN mutation-gate rules -->"
AGENTS_END = "<!-- END mutation-gate rules -->"


def _expected_block(items: dict[str, bytes]) -> bytes:
    sections = [f"## {name[:-3]}\n\n".encode() + content for name, content in items.items()]
    return f"{AGENTS_BEGIN}\n".encode() + b"\n".join(sections) + f"\n{AGENTS_END}".encode()


def _unscoped_bytes() -> dict[str, bytes]:
    return {name: (rules.RULES_DIR / name).read_bytes() for name in UNSCOPED}


def _fresh_repo(tmp_path: Path, monkeypatch, toml: str) -> Path:
    if "model_paths" in toml and "model_spec" not in toml:
        toml += 'model_spec = "issue:1"\n'
    (tmp_path / ".mutation-gate.toml").write_text(toml)
    monkeypatch.setattr(
        rules, "discover",
        lambda cwd=None: Repo(root=tmp_path, origin="", remotes=(), config=Config.load(tmp_path)),
    )
    return tmp_path / ".claude" / "rules"


def _named(capsys) -> str:
    return capsys.readouterr().err


def test_every_rule_at_the_repo_root_is_packaged():
    at_root = sorted(p.name for p in (Path(__file__).parents[2] / "rules").glob("*.md"))
    assert PACKAGED == at_root
    assert rules.SCOPED_RULE in PACKAGED


@pytest.mark.parametrize("name", PACKAGED)
def test_every_packaged_rule_has_a_snippet_in_docs_rules_md(name):
    docs_rules = (Path(__file__).parents[2] / "docs" / "rules.md").read_text()
    assert f'--8<-- "rules/{name}"' in docs_rules


def test_sync_then_check_passes_with_model_paths_set(tmp_path, monkeypatch):
    synced = _fresh_repo(tmp_path, monkeypatch, f'model_paths = ["{SCOPED}"]\n')
    assert cli.main(["rules", "sync"]) == 0
    assert sorted(p.name for p in synced.iterdir()) == PACKAGED
    assert cli.main(["rules", "check"]) == 0


def test_unscoped_rule_is_written_as_the_packaged_bytes(tmp_path, monkeypatch):
    synced = _fresh_repo(tmp_path, monkeypatch, f'model_paths = ["{SCOPED}"]\n')
    cli.main(["rules", "sync"])
    for name in UNSCOPED:
        assert (synced / name).read_bytes() == (rules.RULES_DIR / name).read_bytes()


def test_model_vv_leads_with_paths_frontmatter_built_from_model_paths(tmp_path, monkeypatch):
    synced = _fresh_repo(
        tmp_path, monkeypatch, 'model_paths = ["filters/", "gst/common/kalman_box.cpp"]\n'
    )
    cli.main(["rules", "sync"])
    body = (rules.RULES_DIR / rules.SCOPED_RULE).read_bytes()
    frontmatter = (
        b'---\npaths:\n  - "filters/**"\n'
        b'  - "gst/common/kalman_box.cpp"\n  - "gst/common/kalman_box.cpp/**"\n---\n'
    )
    assert (synced / rules.SCOPED_RULE).read_bytes() == frontmatter + body


@pytest.mark.parametrize("entry", ["filters", "gst/common"])
def test_slashless_directory_entry_renders_as_both_the_entry_and_its_glob_in_model_vv_and_agents(
    tmp_path, monkeypatch, entry
):
    root = _fresh_repo(tmp_path, monkeypatch, f'model_paths = ["{entry}"]\n').parents[1]
    assert cli.main(["rules", "sync"]) == 0
    expected = f'---\npaths:\n  - "{entry}"\n  - "{entry}/**"\n---\n'.encode()
    model_vv = (root / ".claude" / "rules" / rules.SCOPED_RULE).read_bytes()
    assert model_vv.startswith(expected)
    agents = (root / "AGENTS.md").read_bytes()
    assert b"## model-vv\n\n" + expected in agents


@pytest.mark.parametrize("entry", ["src/*.py", "src/?.py", "src/[ab].py", "src/**"])
def test_glob_entry_stays_verbatim_as_a_single_line(tmp_path, monkeypatch, entry):
    synced = _fresh_repo(tmp_path, monkeypatch, f'model_paths = ["{entry}"]\n')
    cli.main(["rules", "sync"])
    body = (synced / rules.SCOPED_RULE).read_bytes()
    assert body.startswith(f'---\npaths:\n  - "{entry}"\n---\n'.encode())


def _flip_byte(path: Path, index: int) -> None:
    original = path.read_bytes()
    path.write_bytes(original[:index] + bytes([original[index] ^ 1]) + original[index + 1:])


@pytest.mark.parametrize("name", PACKAGED)
def test_one_byte_body_edit_fails_check_naming_only_that_file(tmp_path, monkeypatch, capsys, name):
    synced = _fresh_repo(tmp_path, monkeypatch, f'model_paths = ["{SCOPED}"]\n')
    cli.main(["rules", "sync"])
    _flip_byte(synced / name, -1)
    capsys.readouterr()
    assert cli.main(["rules", "check"]) == 1
    err = _named(capsys)
    assert f".claude/rules/{name}" in err
    assert all(other not in err for other in PACKAGED if other != name)


def test_hand_edited_frontmatter_fails_check_with_config_unchanged(tmp_path, monkeypatch, capsys):
    synced = _fresh_repo(tmp_path, monkeypatch, f'model_paths = ["{SCOPED}"]\n')
    cli.main(["rules", "sync"])
    _flip_byte(synced / rules.SCOPED_RULE, len(b"---\npaths:\n  - \"filters/"))
    capsys.readouterr()
    assert cli.main(["rules", "check"]) == 1
    assert f".claude/rules/{rules.SCOPED_RULE}" in _named(capsys)


def test_changing_model_paths_without_resync_fails_check_naming_model_vv(tmp_path, monkeypatch, capsys):
    root = _fresh_repo(tmp_path, monkeypatch, f'model_paths = ["{SCOPED}"]\n').parents[1]
    cli.main(["rules", "sync"])
    (root / ".mutation-gate.toml").write_text('model_paths = ["other/"]\nmodel_spec = "issue:1"\n')
    capsys.readouterr()
    assert cli.main(["rules", "check"]) == 1
    err = _named(capsys)
    assert f".claude/rules/{rules.SCOPED_RULE}" in err
    assert all(other not in err for other in UNSCOPED)


@pytest.mark.parametrize("toml", ["", "model_paths = []\n"])
def test_repo_without_model_paths_gets_no_model_vv(tmp_path, monkeypatch, toml):
    synced = _fresh_repo(tmp_path, monkeypatch, toml)
    assert cli.main(["rules", "sync"]) == 0
    assert sorted(p.name for p in synced.iterdir()) == UNSCOPED
    assert cli.main(["rules", "check"]) == 0


def test_emptying_model_paths_after_sync_fails_check_until_resync_removes_model_vv(
    tmp_path, monkeypatch, capsys
):
    synced = _fresh_repo(tmp_path, monkeypatch, f'model_paths = ["{SCOPED}"]\n')
    cli.main(["rules", "sync"])
    (synced.parents[1] / ".mutation-gate.toml").write_text("")
    capsys.readouterr()
    assert cli.main(["rules", "check"]) == 1
    assert f".claude/rules/{rules.SCOPED_RULE}" in _named(capsys)
    assert cli.main(["rules", "sync"]) == 0
    assert not (synced / rules.SCOPED_RULE).exists()
    assert cli.main(["rules", "check"]) == 0


def test_deleted_synced_rule_fails_check_naming_it(tmp_path, monkeypatch, capsys):
    synced = _fresh_repo(tmp_path, monkeypatch, "")
    cli.main(["rules", "sync"])
    (synced / UNSCOPED[-1]).unlink()
    capsys.readouterr()
    assert cli.main(["rules", "check"]) == 1
    assert f".claude/rules/{UNSCOPED[-1]}" in _named(capsys)


def test_naming_rule_syncs_appears_in_agents_md_and_drift_fails_check(
    tmp_path, monkeypatch, capsys
):
    synced = _fresh_repo(tmp_path, monkeypatch, "")
    root = synced.parents[1]
    assert cli.main(["rules", "sync"]) == 0
    body = (rules.RULES_DIR / "naming.md").read_bytes()
    assert (synced / "naming.md").read_bytes() == body
    assert b"## naming\n\n" + body in (root / "AGENTS.md").read_bytes()
    assert cli.main(["rules", "check"]) == 0
    _flip_byte(synced / "naming.md", -1)
    capsys.readouterr()
    assert cli.main(["rules", "check"]) == 1
    assert ".claude/rules/naming.md" in _named(capsys)


def test_tickets_rule_names_the_follow_up_convention():
    content = (Path(__file__).parents[2] / "rules" / "tickets.md").read_text()
    for token in ("correctness", "clarity", "security", "performance", "scope", "size:tiny"):
        assert f"`{token}`" in content
    assert "never born with a `model:<name>` label" in content


def test_no_rule_command_or_doc_names_the_ready_label():
    root = Path(__file__).parents[2]
    pattern = re.compile(r"`ready`")
    offenders = [
        str(path.relative_to(root))
        for base in ("rules", "commands", "docs")
        for path in sorted((root / base).rglob("*.md"))
        if pattern.search(path.read_text())
    ]
    assert offenders == []


def test_kata_names_the_model_labels_as_the_queue():
    content = (Path(__file__).parents[2] / "commands" / "kata.md").read_text()
    normalized = " ".join(content.split())
    assert "`model:haiku`, `model:sonnet`, `model:opus` or `model:fable`" in normalized
    assert "asks which model; that answer is the triage" in normalized
    assert "dispatches only the first, on haiku" in normalized


@pytest.mark.parametrize("path", ["commands/done.md", "commands/kata.md", "commands/debrief-agent.md"])
def test_follow_up_filers_point_to_the_tickets_rule_instead_of_naming_labels(path):
    content = (Path(__file__).parents[2] / path).read_text()
    for token in ("follow-up", "correctness", "clarity", "security", "performance", "scope", "size:tiny"):
        assert f"`{token}`" not in content
    assert "rules/tickets.md" in content


def test_kata_narrows_pins_and_routes_the_222_leftover_decisions():
    """Intent: #280 (decisions 6, 7 and 8 of #222)."""
    content = (Path(__file__).parents[2] / "commands" / "kata.md").read_text()
    normalized = " ".join(content.split())
    assert "saw fail or deferred out loud this session" in normalized
    assert '"None" is the normal answer' in normalized
    assert "noticed but not acted on" not in normalized
    assert "works the queue as it stood when it started" in normalized
    assert "its step 5 files the agent's candidates" in normalized
    assert "Then file the agent's follow-up candidates" not in normalized

    done_content = (Path(__file__).parents[2] / "commands" / "done.md").read_text()
    done_normalized = " ".join(done_content.split())
    assert "saw fail or deferred out loud this session" in done_normalized
    assert '"None" the normal answer' in done_normalized
    assert "noticed but not acted on" not in done_normalized


def test_kata_batches_confirmed_tiny_tickets_onto_one_batch_branch():
    content = (Path(__file__).parents[2] / "commands" / "kata.md").read_text()
    normalized = " ".join(content.split())
    assert "never batch tickets onto a shared branch" not in normalized
    assert "size:tiny" in normalized
    assert "batches of at most five" in normalized
    assert "oldest ticket" in normalized
    assert "never adds an unlabelled ticket" in normalized
    assert "reverts that ticket's changes off the branch" in normalized
    assert "returns to the queue as a single run" in normalized
    assert "`/kata <N>`" in normalized
    assert "alone, even when it carries size:tiny" in normalized
    assert "opens two PRs" in normalized


def test_kata_queue_and_dispatch_require_an_assignee():
    content = (Path(__file__).parents[2] / "commands" / "kata.md").read_text()
    normalized = " ".join(content.split())
    assert "`model:opus` or `model:fable`, assigned to `@me`" in normalized
    assert "one not assigned to `@me`, was never in the queue" in normalized
    assert "nor a ticket not assigned to `@me`" in normalized
    assert "asks whether to take it; that answer is the triage" in normalized
    assert "stops, names the assignee, and never reassigns" in normalized
    assert "opens one PR with `--assignee @me`" in normalized
    assert "assigned to someone else dispatches only the first" in normalized


def test_tickets_rule_names_the_assignee_convention():
    content = (Path(__file__).parents[2] / "rules" / "tickets.md").read_text()
    normalized = " ".join(content.split())
    assert "name one responsible person as assignee" in normalized
    assert "An agent works only tickets assigned to the `gh` user it runs as, `@me`" in normalized
    assert "never born with a `model:<name>` label or an assignee" in normalized


def test_tickets_rule_waits_for_ci_with_one_foreground_watch_at_the_max_timeout():
    content = (rules.RULES_DIR / "tickets.md").read_text()
    normalized = " ".join(content.split())
    assert "`gh pr checks <PR> --watch --fail-fast` or `gh run watch <run> --exit-status`" in normalized
    assert "Bash timeout at its 600000 ms maximum" in normalized
    assert "re-issued on timeout" in normalized


def test_ci_wait_yields_to_a_session_ending_with_the_pr_open_and_records_ci_unwatched():
    tickets = " ".join((rules.RULES_DIR / "tickets.md").read_text().split())
    done = " ".join((Path(__file__).parents[2] / "commands" / "done.md").read_text().split())
    assert "Unless the session is ending with the PR open: skip the wait and record CI as unwatched in the handoff." in tickets
    assert "CI unwatched" in done


def test_kata_waits_for_ci_by_the_tickets_rule_instead_of_restating_it():
    content = (Path(__file__).parents[2] / "commands" / "kata.md").read_text()
    normalized = " ".join(content.split())
    assert "Waits for CI per `rules/tickets.md`" in normalized
    assert "600000" not in normalized


def test_grill_plan_assigns_its_step_tickets_to_me():
    content = (Path(__file__).parents[2] / "commands" / "grill.md").read_text()
    normalized = " ".join(content.split())
    assert "labeled `model:<name>`, assigned to `@me`" in normalized


def test_grill_dates_its_context_from_the_os_clock():
    content = (Path(__file__).parents[2] / "commands" / "grill.md").read_text()
    normalized = " ".join(content.split())
    assert "read today's date from the OS with `date`" in normalized
    assert "search the web for its state as of that date and cite what you found" in normalized


def test_grill_roots_the_tree_in_problem_audience_and_goal():
    content = (Path(__file__).parents[2] / "commands" / "grill.md").read_text()
    normalized = " ".join(content.split())
    assert "The root of the tree is the problem, the audience and the goal" in normalized
    assert "- **Problem and audience**" in content


def test_kata_description_promises_a_test_first_ticket_not_a_split_one():
    """Intent: #631."""
    content = (Path(__file__).parents[2] / "commands" / "kata.md").read_text()
    description = content.splitlines()[1]
    assert description.startswith("description: Pick a model-labelled ticket, implement it test-first, push it")


def test_done_handoff_never_overwrites_a_block_another_session_wrote_since_its_read():
    """Intent: #369."""
    content = (Path(__file__).parents[2] / "commands" / "done.md").read_text()
    handoff = content.split("### 6. Handoff", 1)[1].split("### 7.", 1)[0]
    normalized = " ".join(handoff.split())
    assert "Overwrite it" not in normalized
    assert "one block per lane, headed `<repo>@<branch>`" in normalized
    assert "The `MEMORY.md` pointer is one lane-neutral line" in normalized
    assert "never any lane's state" in normalized
    assert "a lane adds it only when missing and never rewrites it" in normalized
    assert "pointer to one line" not in normalized
    assert "Read it again just before writing and edit only this lane's block" in normalized
    assert "with Edit, never Write" in normalized
    assert "Edit fails because the file changed: read it again and redo the edit" in normalized
    assert "delete this lane's block; the file and its pointer go once no block is left" in normalized


def test_naming_rule_never_lists_three_or_more_core_words_on_one_line():
    core_words = set(vocabulary.load(Path("."), "").concepts)
    content = (rules.RULES_DIR / "naming.md").read_text()
    for line in content.splitlines():
        found = {w for w in re.findall(r"[a-z]+", line.lower()) if w in core_words}
        assert len(found) < 3, f"{line!r} restates the dictionary: {found}"


def test_check_says_how_to_recover(tmp_path, monkeypatch, capsys):
    _fresh_repo(tmp_path, monkeypatch, "")
    capsys.readouterr()
    assert cli.main(["rules", "check"]) == 1
    assert "mutation-gate rules sync" in _named(capsys)


def test_console_script_dispatches_rules_from_the_real_argv(tmp_path, monkeypatch):
    synced = _fresh_repo(tmp_path, monkeypatch, "")

    def _no_gate_run(cwd=None):
        raise GateError("the gate must not run for a rules command")

    monkeypatch.setattr(cli, "discover", _no_gate_run)
    monkeypatch.setattr(cli.sys, "argv", ["mutation-gate", "rules", "sync"])
    assert cli.main() == 0
    assert sorted(p.name for p in synced.iterdir()) == UNSCOPED


def test_rules_outside_a_git_repo_are_refused(monkeypatch, capsys):
    def _not_a_repo(cwd=None):
        raise GateError("git rev-parse --show-toplevel: fatal: not a git repository")

    monkeypatch.setattr(rules, "discover", _not_a_repo)
    assert cli.main(["rules", "sync"]) == 2
    assert "refused" in _named(capsys)


def test_sync_writes_agents_md_block_when_absent(tmp_path, monkeypatch):
    root = _fresh_repo(tmp_path, monkeypatch, "").parents[1]
    assert cli.main(["rules", "sync"]) == 0
    expected = _expected_block(_unscoped_bytes()) + b"\n"
    assert (root / "AGENTS.md").read_bytes() == expected


def test_sync_preserves_hand_written_agents_md_and_appends_block(tmp_path, monkeypatch):
    root = _fresh_repo(tmp_path, monkeypatch, "").parents[1]
    hand = b"# My notes\n\nDo not touch this.\n"
    (root / "AGENTS.md").write_bytes(hand)
    assert cli.main(["rules", "sync"]) == 0
    written = (root / "AGENTS.md").read_bytes()
    assert written.startswith(hand)
    assert _expected_block(_unscoped_bytes()) in written


def test_tampering_inside_the_agents_md_block_fails_check_naming_it(tmp_path, monkeypatch, capsys):
    root = _fresh_repo(tmp_path, monkeypatch, "").parents[1]
    cli.main(["rules", "sync"])
    agents = root / "AGENTS.md"
    original = agents.read_bytes()
    index = original.index(AGENTS_BEGIN.encode()) + 60
    agents.write_bytes(original[:index] + bytes([original[index] ^ 1]) + original[index + 1:])
    capsys.readouterr()
    assert cli.main(["rules", "check"]) == 1
    assert "AGENTS.md" in _named(capsys)


def test_check_fails_when_agents_md_is_missing(tmp_path, monkeypatch, capsys):
    _fresh_repo(tmp_path, monkeypatch, "")
    capsys.readouterr()
    assert cli.main(["rules", "check"]) == 1
    assert "AGENTS.md: missing" in _named(capsys)


def test_check_fails_when_agents_md_exists_without_the_block(tmp_path, monkeypatch, capsys):
    root = _fresh_repo(tmp_path, monkeypatch, "").parents[1]
    (root / "AGENTS.md").write_bytes(b"# Notes\n\nNo block here.\n")
    capsys.readouterr()
    assert cli.main(["rules", "check"]) == 1
    assert "AGENTS.md: missing the mutation-gate rules block" in _named(capsys)


def test_sync_is_idempotent_for_agents_md(tmp_path, monkeypatch):
    root = _fresh_repo(tmp_path, monkeypatch, "").parents[1]
    cli.main(["rules", "sync"])
    first = (root / "AGENTS.md").read_bytes()
    cli.main(["rules", "sync"])
    assert (root / "AGENTS.md").read_bytes() == first


def test_sync_replaces_stale_block_between_markers_preserving_surrounding_text(tmp_path, monkeypatch):
    root = _fresh_repo(tmp_path, monkeypatch, "").parents[1]
    before = b"# Notes before\n\n"
    stale = f"{AGENTS_BEGIN}\nstale\n{AGENTS_END}".encode()
    after = b"\n\n# Notes after\n"
    (root / "AGENTS.md").write_bytes(before + stale + after)
    assert cli.main(["rules", "sync"]) == 0
    written = (root / "AGENTS.md").read_bytes()
    assert written.startswith(before)
    assert written.endswith(after)
    assert _expected_block(_unscoped_bytes()) in written
    assert b"stale" not in written


def test_editing_outside_the_agents_md_block_does_not_fail_check(tmp_path, monkeypatch):
    root = _fresh_repo(tmp_path, monkeypatch, "").parents[1]
    cli.main(["rules", "sync"])
    agents = root / "AGENTS.md"
    agents.write_bytes(agents.read_bytes() + b"\n# Appended by hand\n")
    assert cli.main(["rules", "check"]) == 0


_MALFORMED_AGENTS_MD = {
    "begin_only": f"{AGENTS_BEGIN}\nsomething\n".encode(),
    "end_only": f"something\n{AGENTS_END}\n".encode(),
    "duplicate_pair": (
        f"{AGENTS_BEGIN}\na\n{AGENTS_END}\n{AGENTS_BEGIN}\nb\n{AGENTS_END}\n"
    ).encode(),
    "end_before_begin": f"{AGENTS_END}\n{AGENTS_BEGIN}\n".encode(),
}


@pytest.mark.parametrize("action", ["sync", "check"])
@pytest.mark.parametrize("shape", sorted(_MALFORMED_AGENTS_MD))
def test_malformed_agents_md_markers_are_refused(tmp_path, monkeypatch, capsys, shape, action):
    root = _fresh_repo(tmp_path, monkeypatch, "").parents[1]
    content = _MALFORMED_AGENTS_MD[shape]
    (root / "AGENTS.md").write_bytes(content)
    capsys.readouterr()
    assert cli.main(["rules", action]) == 2
    assert "refused" in _named(capsys)
    assert (root / "AGENTS.md").read_bytes() == content


def test_model_vv_leads_agents_md_section_with_its_globs(tmp_path, monkeypatch):
    paths = ["filters/", "gst/common/kalman_box.cpp"]
    root = _fresh_repo(tmp_path, monkeypatch, f'model_paths = {paths!r}\n').parents[1]
    assert cli.main(["rules", "sync"]) == 0
    written = (root / "AGENTS.md").read_bytes()
    frontmatter = rules.frontmatter(paths)
    body = (rules.RULES_DIR / rules.SCOPED_RULE).read_bytes()
    assert b"## model-vv\n\n" + frontmatter + body in written


def test_debrief_agent_references_file_follow_ups_step():
    repo_root = Path(__file__).parents[2]
    done_content = (repo_root / "commands" / "done.md").read_text()
    debrief_content = (repo_root / "commands" / "debrief-agent.md").read_text()

    match = re.search(r"### (\d+)\. File follow-ups", done_content)
    assert match, "Could not find '### N. File follow-ups' heading in done.md"
    file_follow_ups_step = match.group(1)

    assert f"step {file_follow_ups_step} uses" in debrief_content, (
        f"debrief-agent.md should reference step {file_follow_ups_step} "
        f"(the 'File follow-ups' step from done.md), but does not"
    )


def test_diff_discipline_formats_through_the_repo_hook_not_a_bare_formatter():
    text = (rules.RULES_DIR / "diff-discipline.md").read_text()
    assert "pre-commit run <id> --files" in text


def test_testing_rule_reads_every_script_the_launch_path_execs_before_hardware_validation():
    text = (rules.RULES_DIR / "testing.md").read_text()
    assert "every script the launch path execs" in text


def _pack_checkout(root: Path) -> bytes:
    newer = b"# voice\n\nnewer than the bundled copy\n"
    (root / "rules").mkdir()
    (root / "rules" / "voice.md").write_bytes(newer)
    (root / "mutation_gate").mkdir()
    (root / "mutation_gate" / "rules.py").write_text("")
    return newer


def test_sync_in_the_pack_checkout_writes_the_checkouts_rules_not_the_bundle(
    tmp_path, monkeypatch
):
    synced = _fresh_repo(tmp_path, monkeypatch, "")
    newer = _pack_checkout(tmp_path)
    assert cli.main(["rules", "sync"]) == 0
    assert [p.name for p in synced.iterdir()] == ["voice.md"]
    assert (synced / "voice.md").read_bytes() == newer
    assert _expected_block({"voice.md": newer}) in (tmp_path / "AGENTS.md").read_bytes()
    assert cli.main(["rules", "check"]) == 0


def test_sync_in_a_consumer_repo_with_a_rules_dir_still_writes_the_bundle(tmp_path, monkeypatch):
    synced = _fresh_repo(tmp_path, monkeypatch, "")
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "voice.md").write_bytes(b"consumer's own file\n")
    cli.main(["rules", "sync"])
    assert (synced / "voice.md").read_bytes() == (rules.RULES_DIR / "voice.md").read_bytes()


def test_kata_withholds_lgtm_request_until_verification_block_is_filled_and_scripts_are_executable():
    """Intent: #398 (decisions 11, 12 and 13 of #393)."""
    content = (Path(__file__).parents[2] / "commands" / "kata.md").read_text()
    normalized = " ".join(content.split())
    for line in ("`Built:`", "`Tests:`", "`Observed:`", "`Not verified:`"):
        assert line in normalized
    assert "Verification block of four filled lines" in normalized
    assert "naming a hardware class at most, never a host" in normalized
    assert "Asking for LGTM waits for the PR body's Verification block" in normalized
    assert "an empty `Observed:` line sends the PR back to the agent" in normalized
    assert "added file starting with `#!` that is not executable fails the step" in normalized


def test_status_command_files_green_prs_under_ready_and_red_prs_with_their_failing_check():
    """Intent: #402 (decision 20 of #393)."""
    content = (Path(__file__).parents[2] / "commands" / "status.md").read_text()
    normalized = " ".join(content.split())
    assert "Ready on LGTM: " in normalized
    assert "Needs you: " in normalized
    assert "failing check" in normalized
    assert "assigned to `@me`" in normalized
    assert "gh pr checks" in normalized


def test_kata_scopes_lgtm_to_named_prs_routes_mid_lane_defects_and_states_acceptance_in_the_brief():
    """Intent: #399 (decisions 16, 17 and 18 of #393)."""
    content = (Path(__file__).parents[2] / "commands" / "kata.md").read_text()
    normalized = " ".join(content.split())
    assert 'An LGTM request names its PRs ("LGTM for #a, #b?")' in normalized
    assert "a bare `LGTM` approves exactly the PRs the last request named" in normalized
    assert "meets size:tiny and sits in a file the PR already touches" in normalized
    assert "on its own line in the PR body" in normalized
    assert "otherwise it is a follow-up" in normalized
    assert "states the acceptance outcome in one sentence" in normalized
    assert "naming the whole UI element for a UI ticket" in normalized
    assert "`Observed:` line is checked against the brief's acceptance sentence" in normalized


def test_kata_merge_chowns_a_worktree_holding_root_owned_files_before_removing_it():
    """Intent: #400 (decision 4 of #393)."""
    content = (Path(__file__).parents[2] / "commands" / "kata.md").read_text()
    normalized = " ".join(content.split())
    assert "When `find <worktree> -user root` lists anything" in normalized
    assert "chown -R $(id -u):$(id -g) /w" in normalized
    assert "alpine:3.20" in normalized
    assert "Before `git worktree remove`" in normalized
    assert "A clean worktree costs no docker call" in normalized


def test_done_files_follow_up_bodies_through_body_file_never_inline_body():
    """Intent: #401 (decision 22 of #393)."""
    content = (Path(__file__).parents[2] / "commands" / "done.md").read_text()
    normalized = " ".join(content.split())
    assert "--body-file" in normalized
    assert "--body " not in normalized


def test_done_scans_follow_ups_against_the_global_list_when_the_repo_names_none():
    done = " ".join((Path(__file__).parents[2] / "commands" / "done.md").read_text().split())
    assert "otherwise at `~/.claude/rules/public-surface.md`" in done
    assert "Neither present: block filing, name the missing file" in done


def test_done_rewrites_the_lane_block_to_open_items_only():
    """Intent: #558."""
    done = " ".join((Path(__file__).parents[2] / "commands" / "done.md").read_text().split())
    assert (
        "Rewrite this lane's block to open items only: drop every line whose issue is closed "
        "or whose work is merged, then add this session's lines."
    ) in done


def test_tickets_rule_links_terms_on_first_mention_and_names_the_exceptions():
    """Intent: #612 (decisions 1-10 of #611)."""
    normalized = " ".join((rules.RULES_DIR / "tickets.md").read_text().split())
    assert "skill reports (the `/done` handoff, `/status`, `/activity`, `/debrief-agent`, the `/grill plan` record), published artifacts and docs pages" in normalized
    assert "a mentioned parent, child or associated ticket included" in normalized
    assert "A technical term is linked on its first mention in a document; later mentions stay plain." in normalized
    assert "a repo rule or skill file, a spec, standard or ICD clause, or a tool's upstream doc" in normalized
    assert "General vocabulary stays plain." in normalized
    assert "No other exception holds unless a rule names it" in normalized
    assert "Chat replies in the live session are not covered." in normalized
    assert "a reference to a private target is omitted, neither linked nor written bare" in normalized
    assert "Commit messages keep `#N` and SHAs bare." in normalized
    assert "A code block renders no links, so a tree of references is a nested list." in normalized


def test_tickets_rule_puts_a_relations_block_on_every_new_ticket_and_pr():
    """Intent: #612 (decisions 11-14 of #611)."""
    normalized = " ".join((rules.RULES_DIR / "tickets.md").read_text().split())
    assert "Every new ticket and PR carries a relations block naming parent, children, blocked-by and blocks, each as a link." in normalized
    assert 'An absent relation is omitted, never written as "none".' in normalized
    assert "Associated tickets are listed only when the text already mentions them." in normalized
    assert "sits next to `Closes #N` and repeats its ticket's parent and dependencies" in normalized
    assert "GitHub `addSubIssue` and `addBlockedBy`, Jira issue links" in normalized


def test_tickets_rule_keeps_a_follow_up_out_of_its_sources_children_and_leaves_earlier_bodies_alone():
    """Intent: #613 (decisions 17-18 of #611)."""
    normalized = " ".join((rules.RULES_DIR / "tickets.md").read_text().split())
    assert "A follow-up is not a child of its source ticket: it keeps the source link and the source comment, never `addSubIssue`." in normalized
    assert "The reverse side of a relation, children and blocks, filed after a ticket is carried by the native relation; earlier bodies are not edited, except the decision record's step list." in normalized


def test_grill_plan_makes_steps_sub_issues_of_the_record_and_points_at_the_relations_rule():
    """Intent: #613 (decision 16 of #611)."""
    normalized = " ".join((Path(__file__).parents[2] / "commands" / "grill.md").read_text().split())
    assert "Relations follow the Relations paragraph of `rules/tickets.md`." in normalized
    assert "Each step is a sub-issue of the record and a step's dependency is its blocked-by, set natively on GitHub or Jira" in normalized
    assert "parent field" in normalized and "\"Blocks\"" in normalized
    assert "a missing link type is reported, never guessed" in normalized


def test_kata_copies_the_pr_relations_line_from_the_ticket_body_outside_the_sentence_limit():
    """Intent: #613 (decision 16 of #611)."""
    normalized = " ".join((Path(__file__).parents[2] / "commands" / "kata.md").read_text().split())
    assert "a relations line copied from the ticket body per `rules/tickets.md`, which does not count against the three sentences" in normalized
    assert "the worker does not read linked issues" in normalized
    assert "Relations: the issue's parent field, and the \"Blocks\" link type for blocked-by; a missing link type is reported, never guessed." in normalized


def test_pr_template_has_a_relations_line_under_closes():
    """Intent: #613 (decision 12 of #611)."""
    lines = (Path(__file__).parents[2] / ".github" / "pull_request_template.md").read_text().splitlines()
    assert lines[0] == "Closes #N"
    assert lines[1].startswith("Parent: ")


def test_tickets_rule_watches_ci_over_ten_minutes_in_the_background_and_kata_still_waits_for_green():
    """Intent: #606."""
    normalized = " ".join((rules.RULES_DIR / "tickets.md").read_text().split())
    assert "A job over ten minutes is watched in the background and the turn ends." in normalized
    assert "A `/kata` worker still exits only once CI is green on the pushed sha." in normalized


def test_testing_rule_limits_hookspath_dev_null_to_rebase_never_commit_or_push():
    """Intent: #610."""
    normalized = " ".join((rules.RULES_DIR / "testing.md").read_text().split())
    assert "`core.hooksPath=/dev/null` is for `rebase` only, never `commit` or `push`" in normalized
    assert "replayed commits already passed the gate" in normalized
    assert "push is the last check before a bad rebase reaches CI" in normalized


def test_done_deletes_other_lane_blocks_whose_branch_is_merged_or_gone_and_keeps_the_rest():
    """Intent: #608."""
    done = " ".join((Path(__file__).parents[2] / "commands" / "done.md").read_text().split())
    assert (
        "Also delete any other lane's block whose branch is merged into the default branch "
        "or exists neither locally nor on the remote; leave every other lane's block untouched."
    ) in done


def test_tickets_rule_never_cancels_a_ci_run_unless_the_user_asks():
    """Intent: #609."""
    normalized = " ".join((rules.RULES_DIR / "tickets.md").read_text().split())
    assert "A CI run is never cancelled unless the user asks." in normalized


def test_status_reads_pr_ci_from_the_bucket_field_and_reports_cancel_apart_from_fail():
    """Intent: #609."""
    normalized = " ".join((Path(__file__).parents[2] / "commands" / "status.md").read_text().split())
    assert "CI from `gh pr checks --json bucket`" in normalized
    assert "a `cancel` bucket is reported as cancelled, apart from `fail`, and is not a failing check in \"Needs you\"" in normalized


def test_secret_entry_step_is_handled_outside_the_wizard_or_saved_unchecked():
    """Intent: #658."""
    root = Path(__file__).parents[2]
    kata, runby, wizard = (
        " ".join((root / path).read_text().split())
        for path in ("commands/kata.md", "commands/runby.md", "skills/wizard/SKILL.md")
    )
    assert "A step where a person enters a secret, whether kata or the agent hits it, goes to `/wizard`" in kata
    assert "A step where the user enters a secret goes to `/wizard`, never into the chat." in runby
    assert "Before saving a secret, `expect` its prefix and its length" in wizard
    assert "never `probe`, which prints the value it was given" in wizard


def test_kata_worker_polls_a_running_gate_instead_of_ending_its_turn():
    """Intent: #659."""
    normalized = " ".join((Path(__file__).parents[2] / "commands" / "kata.md").read_text().split())
    assert "Every gate or verify run goes in the background, and the agent ends its turn until it reports." in normalized


def test_kata_bootstrap_outside_a_worktree_writes_no_templates_on_a_bare_checkout():
    """Intent: #661."""
    normalized = " ".join((Path(__file__).parents[2] / "commands" / "kata.md").read_text().split())
    assert (
        "Before it adds any `model:*` label and before any dispatch it creates the first ticket's or batch's worktree, as Dispatch describes, and runs "
        '`sh "${CLAUDE_PLUGIN_ROOT}/bin/sdlc-bootstrap"` inside it'
    ) in normalized
    assert "never commits them: the agent's brief names them as files to leave out of every commit" in normalized
    assert "Also delete the template files `sdlc-bootstrap` wrote there: untracked, they block the removal" in normalized
    assert "running `sdlc-bootstrap` on a branch of their own writes them again, to commit" in normalized


def test_kata_branch_delete_sharing_the_merge_command_is_blocked_by_the_guardrail():
    """Intent: #662."""
    normalized = " ".join((Path(__file__).parents[2] / "commands" / "kata.md").read_text().split())
    assert "then, in a separate call after the merge, deletes the branch with `git branch -D`" in normalized


def test_kata_dispatches_a_ticket_whose_blocker_is_still_open():
    """Intent: #657."""
    normalized = " ".join((Path(__file__).parents[2] / "commands" / "kata.md").read_text().split())
    assert (
        "A blocker is an issue named by the ticket's `Blocked by:` body line or by GitHub's blocked-by relation (`dependencies/blocked_by`); "
        "either one naming an open issue blocks."
    ) in normalized
    assert (
        "`/kata` leaves every ticket with an open blocker out of dispatch and out of batches, "
        "and names each one with its blocker to the user."
    ) in normalized
    assert 'A Jira blocker is read from the "Blocks" link alone, and is open while its status category is not Done.' in normalized
    assert "dispatches only #3 and names #4 with its blocker." in normalized


def test_kata_single_ticket_run_proceeds_past_an_open_blocker():
    """Intent: #657."""
    normalized = " ".join((Path(__file__).parents[2] / "commands" / "kata.md").read_text().split())
    assert (
        "`/kata <N>` on such a ticket stops and names the blocker, before any question, label, assignment or worktree."
    ) in normalized


def test_kata_leaves_a_ticket_undispatched_after_its_blocker_closes_mid_run():
    """Intent: #657."""
    normalized = " ".join((Path(__file__).parents[2] / "commands" / "kata.md").read_text().split())
    assert (
        "A left-out ticket stays in that queue: kata reads its blockers again after each merge and that merge's closes, "
        "and dispatches it once none is open."
    ) in normalized


def test_kata_branches_an_integration_plan_step_from_main():
    """Intent: #657."""
    normalized = " ".join((Path(__file__).parents[2] / "commands" / "kata.md").read_text().split())
    assert "`git worktree add --lock -b <N>-<slug> ../<repo>-<N>-<slug> origin/<base>`" in normalized
    assert (
        "`<base>` is the integration branch that the ticket or its decision record (its parent) names, otherwise `main`."
    ) in normalized
    assert "`git fetch origin`" in normalized
    assert "the worktree's path and `<base>`" in normalized
    assert "opens one PR with `--assignee @me` and `--base <base>`" in normalized


def test_kata_leaves_tickets_open_after_a_merge_into_an_integration_branch():
    """Intent: #657."""
    normalized = " ".join((Path(__file__).parents[2] / "commands" / "kata.md").read_text().split())
    assert "A merge into an integration branch closes none, so kata closes them per `rules/tickets.md`." in normalized
