"""Entry point. Two modes: --staged for pre-commit, --worktree for the Stop hook.

Exit 0 = pass, 1 = blocked, 2 = refused (misconfiguration; nothing was measured).
A refusal is never a pass — the failure mode of a broken harness is false
reassurance. Exception: a lock held by a concurrent run exits 0 for
--worktree only — the Stop hook is best-effort, and a live gate on the same
repo is a reason to skip, not a refusal.
"""

from __future__ import annotations

import argparse
import functools
import json
import re
import select
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from . import adversary, check_config, commit_msg, coverage_map, diff_discipline, model_vv, mutants, no_comments, no_leaks, no_new_docs, rules, runner, token, vocabulary, vocabulary_check, vocabulary_path, vocabulary_wordnet, waivers
from .repo import CACHE_ROOT, CONFIG_NAME, Config, GateError, Repo, discover, git, skip_reason


TIMEOUT_FACTOR = 6.0
STOP_HOOK_PAYLOAD_WAIT_SECONDS = 1.0
_BLAME_HEADER = re.compile(r"([0-9a-f]{40,}) (\d+) (\d+)")


def _emit(line: str = "") -> None:
    print(line.encode(errors="backslashreplace").decode(), file=sys.stderr)


def _write_report(repo, name: str, text: str, staged: bool) -> Path:
    """dotfiles#62: a durable home for the report besides the terminal, headed
    by what was reviewed so a stale report can't be mistaken for a fresh one."""
    path = CACHE_ROOT / repo.key / "reports" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_report_header(repo, staged) + text, errors="backslashreplace")
    return path


def _report_header(repo, staged: bool) -> str:
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    if staged:
        tree = git("write-tree", cwd=repo.root).strip()
        return f"reviewed: staged tree {tree} at {stamp}\n"
    head = git("rev-parse", "HEAD", cwd=repo.root).strip()
    dirty = " +dirty" if git("status", "--porcelain", cwd=repo.root).strip() else ""
    return f"reviewed: {head}{dirty} at {stamp}\n"


def _read_blame(repo) -> dict[int, tuple[str, int, str]]:
    out = git("blame", "--line-porcelain", "HEAD", "--", waivers.WAIVERS_NAME, cwd=repo.root)
    blamed = {}
    for row in out.split("\n"):
        if header := _BLAME_HEADER.match(row):
            commit, origin, number = header.groups()
        elif row.startswith("filename "):
            blamed[int(number)] = (commit, int(origin), row.removeprefix("filename "))
    return blamed


def _shallow_commits(repo) -> list[str]:
    path = repo.root / git("rev-parse", "--git-path", "shallow", cwd=repo.root).strip()
    return path.read_text().split() if path.exists() else []


def _recorded_sources(repo, rel: str, wvs, show) -> list[tuple[waivers.Waiver, list[str]]]:
    """The source as the commit that last set each waiver's `line` saw it. A waiver that commit
    did not hold as it reads now, reason aside, proves nothing about the line.
    """
    try:
        head = waivers.find_line_keys(show(f"HEAD:{waivers.WAIVERS_NAME}"))
        blamed, shallow = _read_blame(repo), _shallow_commits(repo)
    except (OSError, GateError, ValueError, TypeError, AttributeError):
        return []
    keys_at = functools.cache(lambda spec: waivers.find_line_keys(show(spec)))
    found = []
    for number, waiver in head.items():
        if waiver not in wvs:
            continue
        try:
            commit, origin, path = blamed[number]
            source = show(f"{commit}:{rel}").splitlines()
            committed = show(f"HEAD:{rel}").splitlines()
            if commit in shallow or waivers.line_text(source, waiver.line) == waivers.line_text(committed, waiver.line):
                continue
            then = keys_at(f"{commit}:{path}")[origin]
            if replace(then, reason=waiver.reason) != waiver:
                continue
        except (KeyError, GateError, ValueError, TypeError, AttributeError):
            continue
        found.append((waiver, source))
    return found


def _base_evidence(repo, rel: str, wvs, staged: bool) -> list[tuple[waivers.Waiver, list[str]]]:
    """(waiver, source it was recorded against), the recording commit ahead of the diff base."""
    rev = "HEAD" if staged else ""
    show = functools.cache(lambda spec: git("show", spec, cwd=repo.root))
    try:
        recorded = waivers.parse(show(f"{rev}:{waivers.WAIVERS_NAME}"))
        base_lines = show(f"{rev}:{rel}").splitlines()
    except (GateError, ValueError, TypeError, AttributeError):
        return []
    lined = [w for w in wvs if w.file == rel and w.line and w in recorded
             and not (w.text or w.uncovered or w.check)]
    at_recording = _recorded_sources(repo, rel, lined, show) if lined else []
    return at_recording + [(w, base_lines) for w in recorded]


def _find_evidence(evidence, waiver) -> list[str] | None:
    return next((source for seen, source in evidence if seen == waiver), None)


def _move_hint(waiver, moved) -> str:
    return f"moved to line {moved.line}; replace it with:\n{waivers.suggest_moved(waiver, moved)}"


def _warn_retargeted_waivers(rel: str, wvs, every, lines, evidence) -> None:
    for w in wvs:
        base_lines = _find_evidence(evidence, w)
        if w.text or w.uncovered or base_lines is None or not any(w.covers(m) for m in every):
            continue
        source, now = waivers.line_text(base_lines, w.line), waivers.line_text(lines, w.line)
        if source in ("", now):
            continue
        warning = (f"  {rel}: waiver at line {w.line} column {w.column} now covers different code: "
                   f"was {source!r}, now {now!r}")
        moved = waivers.find_proven_mutant(w, base_lines, every, lines)
        _emit(warning if moved is None else f"{warning} — {_move_hint(w, moved)}")


def _warn_stale_waivers(repo, rel: str, wvs, staged: bool = True) -> None:
    """Say when a recorded decision stopped applying. Reports, never blocks: a stale
    waiver already fails safe, since its mutant comes back as a survivor. What it does
    not do without this is say why (dotfiles#88).

    Best-effort by construction. It costs a second generator pass over the whole file,
    and anything that goes wrong in it must leave the gate's verdict untouched — a
    warning that can fail a run is worse than no warning.
    """
    if not any(w.file == rel and w.line and not w.uncovered for w in wvs):
        return
    if mutants.language_of(rel) == "gdscript" and mutants._gdscript_config(repo.root) is None:
        return
    try:
        every = _every_mutant(repo, rel)
    except (OSError, GateError, ValueError):
        return
    lines = _source_lines(repo, rel)
    evidence = _base_evidence(repo, rel, wvs, staged)
    _warn_retargeted_waivers(rel, wvs, every, lines, evidence)
    for w in waivers.stale(wvs, rel, every, lines):
        source = waivers.find_text_mismatch_source(w, every, lines)
        if source is not None:
            _emit(f"  {rel}: waiver at line {w.line} column {w.column} matches on every field "
                  f"but text: waiver {w.text!r} vs source {source!r}")
            continue
        base_lines = _find_evidence(evidence, w)
        if not w.text and base_lines is not None and w.old in waivers.line_text(base_lines, w.line):
            moved = waivers.find_proven_mutant(w, base_lines, every, lines)
            if moved is not None:
                _emit(f"  {rel}: waiver at line {w.line} column {w.column} matches no mutant there "
                      f"— {_move_hint(w, moved)}")
                continue
        else:
            moved = waivers.find_moved_mutant(w, wvs, every)
            if moved is not None:
                target = waivers.line_text(lines, moved.line)
                _emit(f"  {rel}: waiver at line {w.line} column {w.column} matches no mutant there "
                      f"— moved to line {moved.line}, which reads {target!r}; replace the entry only if "
                      f"that is the same code:\n{waivers.suggest_moved(w, moved)}")
                continue
        _emit(f"  {rel}: waiver at line {w.line} column {w.column} matches no mutant "
              f"— stale after an edit above it? ({w.old!r} => {w.new!r})")


def _source_lines(repo, rel: str) -> list[str]:
    return (repo.root / rel).read_text().splitlines()


def _line_text_of(repo, mutant) -> str:
    return waivers.line_text(_source_lines(repo, mutant.file), mutant.line)


def _every_mutant(repo, rel: str) -> list:
    whole = {rel: set(range(1, len(_source_lines(repo, rel)) + 1))}
    return mutants.generate(repo.root, whole, repo.config.language)


def _warn_stale_report(repo, staged: bool) -> None:
    """#212: nobody should read an old adversary review as current when the
    gate skipped it this run."""
    path = CACHE_ROOT / repo.key / "reports" / "adversary.md"
    try:
        saved = path.read_text().partition("\n")[0]
    except OSError:
        return
    now = _report_header(repo, staged).partition("\n")[0]
    if saved.rpartition(" at ")[0] != now.rpartition(" at ")[0]:
        _emit(f"mutation-gate: saved adversary report is from an earlier change — {saved}")


def _test_ids(contexts: list[str]) -> list[str]:
    return sorted({t.rsplit("|", 1)[0] for t in contexts})


SETUP_PHASE = "|setup"


def _test_file(test_id: str) -> str:
    return test_id.partition("::")[0]


def _shared_setup_tests(contexts: list[str]) -> list[str]:
    """Class, module and session setup all record under the first consumer's setup
    phase, so every test in that consumer's file is a candidate killer (#537)."""
    files = {_test_file(t) for t in _test_ids([c for c in contexts if c.endswith(SETUP_PHASE)])}
    return sorted(files | {t for t in _test_ids(contexts) if _test_file(t) not in files})


def _baseline_timeout(repo, rel: str, tests: list[str], test_command: str, label: str) -> float:
    """Proves `tests` green unmutated, so a mutant run over any subset of them
    cannot be killed by a failure the baseline never saw."""
    baseline = runner.baseline_green(repo, tests, test_command, repo.config.baseline_timeout_for(rel))
    configured = repo.config.mutant_timeout_for(rel)
    timeout = configured if configured else max(30.0, baseline * TIMEOUT_FACTOR)
    source = "configured" if configured else "from baseline"
    _emit(f"  {rel}: {label} {baseline:.1f}s, per-mutant timeout {timeout:.0f}s ({source})")
    return timeout


def _gdscript_narrow_tests(repo, rel: str) -> list[str]:
    if not rel.endswith(".gd"):
        return []
    return [str(p.relative_to(repo.root)) for p in coverage_map.gdscript_narrow_tests(repo, rel)]


def _gate_file(
    repo, rel: str, lines: set[int], wvs, on_demand: bool = False, staged: bool = True,
    survivors: list | None = None,
) -> tuple[bool, list, list]:
    """Returns (blocked, survivors, candidate test paths) for one changed file."""
    cands = coverage_map.candidates(repo, rel)
    source_blob = coverage_map.blob_hashes(repo, [repo.root / rel])
    fp = token.fingerprint(source_blob[0] if source_blob else "",
                           coverage_map.blob_hashes(repo, cands))

    # --file is the acceptance run: whoever asked for the whole file measured
    # wants it measured, token or not (#24).
    if not on_demand and token.is_valid(repo, rel, fp):
        _emit(f"  {rel}: already gated by the other hook (token valid)")
        return False, [], cands

    if not cands:
        waiver = waivers.uncovered_waived(wvs, rel)
        if waiver:
            _emit(f"  {rel}: no covering tests — waived ({waiver.reason})")
            token.write(repo, rel, fp, "uncovered-waived")
            return False, [], []
        _emit(f"  {rel}: BLOCKED — no covering tests")
        if rel.endswith(coverage_map.CPP_SUFFIXES):
            setting = "[languages.cpp] test_globs" if "cpp" in repo.config.languages else "test_globs"
            _emit(f"    existing tests that cover it: add their paths to {setting} in {CONFIG_NAME}")
        _emit("    add to " + str(waivers.path(repo)) + ":")
        _emit("    " + waivers.suggest_uncovered(rel).replace("\n", "\n    "))
        return True, [], []

    language = mutants.language_of(rel) or repo.config.language
    lang_cfg = repo.config.for_language(language)

    generated = mutants.generate(repo.root, {rel: lines}, repo.config.language)
    _warn_stale_waivers(repo, rel, wvs, staged)
    if not generated:
        _emit(f"  {rel}: no mutable sites on the changed lines")
        token.write(repo, rel, fp, "no-mutants")
        return False, [], cands

    try:
        cover = coverage_map.covering_tests(repo, rel, cands, fp)
    except coverage_map.EmptyCoverageError as empty:
        cover = {}
        _emit(f"  {rel}: coverage came back empty ({empty}) — every mutant runs against all candidate tests")
    all_tests = [str(p.relative_to(repo.root)) for p in cands]
    executed = _test_ids([t for ids in cover.values() for t in ids])

    narrow = _gdscript_narrow_tests(repo, rel)
    covering = executed or narrow or all_tests
    timeout = _baseline_timeout(repo, rel, covering, lang_cfg.test_command, "baseline")
    full_set_timeout = None
    proven_green = covering

    survivors = [] if survivors is None else survivors
    blocked, timed_out = False, 0
    every = _every_mutant(repo, rel) if any(w.text and w.file == rel for w in wvs) else []
    source_lines = _source_lines(repo, rel) if every else []
    total = len(generated)
    for index, m in enumerate(generated, 1):
        contexts = cover.get(m.line, [])
        tests = _test_ids(contexts)
        import_only = m.line in cover and not tests
        if import_only and executed:
            stages = [executed, all_tests]
        elif any(c.endswith(SETUP_PHASE) for c in contexts):
            stages = [_shared_setup_tests(contexts), all_tests]
        else:
            stages = [narrow, all_tests] if narrow and not tests else [tests or all_tests]
        stages = [s for i, s in enumerate(stages) if s not in stages[:i]]
        # Progress on every mutant: a silent run is indistinguishable from a hang.
        _emit(f"  [{index}/{total}] {rel}:{m.line}:{m.column} {m.old} => {m.new}")
        for selected in stages:
            stage_timeout = timeout
            if not set(selected) <= set(covering):
                if full_set_timeout is None:
                    full_set_timeout = _baseline_timeout(
                        repo, rel, all_tests, lang_cfg.test_command, "full-set baseline"
                    )
                stage_timeout = full_set_timeout
                proven_green = all_tests
            result = runner.classify(repo, m, selected, lang_cfg.test_command, stage_timeout)
            if result.verdict in (runner.KILLED, runner.KILLED_TIMEOUT):
                break
        if result.verdict in (runner.KILLED, runner.KILLED_TIMEOUT):
            timed_out += result.verdict == runner.KILLED_TIMEOUT
            continue
        waiver = waivers.waived(wvs, m, every, source_lines)
        if waiver:
            _emit(f"  {rel}:{m.line}:{m.column} {m.old} => {m.new}  SURVIVED (waived: {waiver.reason})")
            continue
        survivors.append(m)
        blocked = True
    runner.rerun_unmutated(
        repo, proven_green, lang_cfg.test_command, repo.config.baseline_timeout_for(rel)
    )
    if timed_out:
        # Otherwise the score reads as a clean sweep and says nothing about what
        # produced it: a suite that hangs and a build that is merely slow time
        # out identically, and both are counted killed.
        _emit(f"  {rel}: {timed_out}/{total} mutant(s) timed out and were counted "
              f"KILLED — set mutant_timeout in {CONFIG_NAME} if the run is only slow")
    if not blocked:
        token.write(repo, rel, fp, "pass")
    return blocked, survivors, cands


def _stdin_is_ready() -> bool:
    try:
        readable, _, _ = select.select([sys.stdin], [], [], STOP_HOOK_PAYLOAD_WAIT_SECONDS)
    except (ValueError, OSError):
        return True
    return bool(readable)


def _stop_hook_payload() -> dict:
    """The Stop hook's JSON on stdin carries `cwd` (#68 item 1) and
    `transcript_path` (#100) — read once, since stdin is a one-shot stream.
    An agent shell's stdin is an open pipe that never writes or closes (#337)."""
    if sys.stdin.isatty() or not _stdin_is_ready():
        return {}
    try:
        payload = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, ValueError, AttributeError):
        return {}
    return payload if isinstance(payload, dict) else {}


SESSION_PROMPT_LIMIT = 4000
SESSION_PROMPT_MIN_WORDS = 6

COMPACTION_BOUNDARY = "This session is being continued from a previous conversation"

SYNTHETIC_TURN_PREFIXES = (
    "<system-reminder>",
    "<command-name>",
    "<command-message>",
    "<local-command-stdout>",
    "<local-command-caveat>",
    "<task-notification>",
    "<bash-input>",
    "<bash-stdout>",
    "[Request interrupted by user",
)


def _session_prompt(transcript_path: str | None) -> str | None:
    """Latest user turn substantive enough to carry intent (#211): skips a
    continuation under SESSION_PROMPT_MIN_WORDS words, and stops at a
    compaction boundary rather than reaching into the session it summarizes."""
    if not transcript_path:
        return None
    try:
        lines = Path(transcript_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
            if entry.get("type") != "user" or entry.get("isMeta"):
                continue
            content = entry.get("message", {}).get("content")
        except (ValueError, AttributeError, TypeError):
            continue
        if _is_compaction_boundary(content):
            return None
        text = _user_turn_text(content)
        if text and len(text.split()) >= SESSION_PROMPT_MIN_WORDS:
            return text[:SESSION_PROMPT_LIMIT]
    return None


def _turn_blocks(content) -> list[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [b.get("text", "") for b in content
                if isinstance(b, dict) and b.get("type") == "text"]
    return []


def _is_compaction_boundary(content) -> bool:
    return any(block.strip().startswith(COMPACTION_BOUNDARY) for block in _turn_blocks(content))


def _user_turn_text(content) -> str | None:
    kept = [b for b in (block.strip() for block in _turn_blocks(content))
            if b and not b.startswith(SYNTHETIC_TURN_PREFIXES)]
    return "\n".join(kept) if kept else None


def _line_numbers(text: str) -> set[int]:
    parts = text.split(",")
    bad = next((part for part in parts if not part.strip().isdigit()), None)
    if bad is not None:
        raise argparse.ArgumentTypeError(f"invalid line number: {bad!r}")
    return {int(part) for part in parts}


def _discover(cwd: Path | None) -> Repo:
    try:
        return discover(cwd)
    except ValueError as exc:
        raise GateError(f"{CONFIG_NAME}: {exc}") from exc


def _unconfigured_repo(cwd: Path | None) -> Repo:
    root = Path(git("rev-parse", "--show-toplevel", cwd=cwd or Path.cwd()).strip())
    return Repo(root=root, origin="", remotes=(), config=Config())


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["rules"]:
        return rules.main(argv[1:])
    if argv[:1] == ["commit-msg"]:
        return commit_msg.main(argv[1:])
    if argv[:1] == ["vocabulary"]:
        return vocabulary.main(argv[1:])
    if argv[:1] == ["diff-discipline"]:
        return diff_discipline.main(argv[1:])
    if argv[:1] == ["no-new-docs"]:
        return no_new_docs.main(argv[1:])
    if argv[:1] == ["check-config"]:
        return check_config.main(argv[1:])
    if argv[:1] == ["no-leaks"]:
        return no_leaks.main(argv[1:])
    parser = argparse.ArgumentParser(prog="mutation-gate")
    parser.add_argument("--staged", action="store_true", help="gate the index (pre-commit)")
    parser.add_argument("--worktree", action="store_true", help="gate the working tree")
    parser.add_argument("--user-prompt", default=None, help="intent fallback for the adversary")
    parser.add_argument("--no-adversary", action="store_true")
    parser.add_argument("--file", default=None,
                        help="gate every line of one file (acceptance / on-demand)")
    parser.add_argument("--lines", type=_line_numbers, default=None,
                        help="with --file, gate only these comma-separated line numbers")
    parser.add_argument("--dry-run", action="store_true",
                        help="print candidates and mutants; run no tests")
    parser.add_argument("--gated-files", action="store_true",
                        help="print the changed files the gate would test, one per line; run nothing")
    parser.add_argument("files", nargs="*", help="ignored; pre-commit passes filenames")
    args = parser.parse_args(argv)
    if args.lines and not args.file:
        parser.error("--lines requires --file")
    staged = args.staged or not args.worktree

    payload = _stop_hook_payload() if args.worktree else {}
    cwd = Path(payload["cwd"]) if payload.get("cwd") else None
    session_id = None if staged else payload.get("session_id")
    try:
        repo = _discover(cwd)
    except GateError as exc:
        if "not a git repository" in str(exc):
            _emit("mutation-gate skipped: not a git repository")
            return 0
        _emit(f"mutation-gate refused: {exc}")
        if not session_id:
            return 2
        try:
            return _stop_code(_unconfigured_repo(cwd), str(session_id), 2, True)
        except GateError:
            return 2

    reason = skip_reason(repo)
    if reason:
        _emit(f"mutation-gate skipped: {reason}")
        return 0

    if args.gated_files:
        return _print_gated_files(repo, staged)

    # Lock before guard_clean_start: recovery restores the *other* run's backup.
    try:
        lock = runner.repo_lock(repo)
        lock.__enter__()
    except GateError as exc:
        if not staged:
            _emit(f"mutation-gate skipped: {exc}")
            return 0
        _emit(f"mutation-gate refused: {exc}")
        return 2
    try:
        args.is_refusal_repeatable = True
        code = _run(repo, args, staged, payload.get("transcript_path"))
        if not session_id:
            return code
        return _stop_code(repo, str(session_id), code, args.is_refusal_repeatable)
    finally:
        lock.__exit__(None, None, None)


def _stop_code(repo, session_id: str, code: int, is_refusal_repeatable: bool) -> int:
    """Exit 2 makes the host continue the turn, so an unfixable refusal loops (#663)."""
    try:
        repeated = token.is_repeat_refusal(repo, session_id, code == 2 and is_refusal_repeatable)
    except (GateError, OSError):
        return code
    if not repeated:
        return code
    _emit("mutation-gate: already reported and nothing changed since — "
          "not blocking this stop; a commit is still gated")
    return 0


def _run(repo, args, staged: bool, transcript_path: str | None = None) -> int:
    try:
        runner.guard_clean_start(repo)
        wvs = waivers.load(repo)
    except (GateError, ValueError) as exc:
        _emit(f"mutation-gate refused: {exc}")
        return 2

    if args.file:
        target = (repo.root / args.file)
        every_line = set(range(1, len(target.read_text().splitlines()) + 1))
        all_changed = {args.file: args.lines or every_line}
    else:
        try:
            all_changed = mutants.changed_lines(repo.root, staged)
        except GateError as exc:
            _emit(f"mutation-gate refused: {exc}")
            return 2

    # Before mutants: nothing here runs tests, so a missing spec fails in
    # milliseconds instead of after a baseline run (#56 decision 10).
    try:
        findings = model_vv.check(repo, all_changed, wvs, staged)
    except GateError as exc:
        _emit(f"mutation-gate refused: {exc}")
        return 2
    if findings:
        _emit(f"BLOCKED: model-vv — {len(findings)} finding(s).")
        for f in findings:
            _emit(f"  {f.check:<12}{f.file}: {f.detail}")
        _emit("")
        _emit(model_vv.suggest(repo, findings[0]))
        return 1

    if repo.config.no_comments:
        try:
            comments = no_comments.check(repo, all_changed, wvs, staged)
        except GateError as exc:
            _emit(f"mutation-gate refused: {exc}")
            return 2
        if comments:
            _emit(f"BLOCKED: no-comments — {len(comments)} added comment line(s).")
            for c in comments:
                _emit(f"  {c.file}:{c.line}: {c.text}")
            _emit("")
            _emit(no_comments.suggest(repo, comments[0]))
            return 1

    if repo.config.vocabulary:
        try:
            names = vocabulary_check.check(repo, all_changed, wvs)
        except GateError as exc:
            _emit(f"mutation-gate refused: {exc}")
            return 2
        if names:
            _emit(f"BLOCKED: vocabulary — {len(names)} finding(s).")
            for n in names:
                _emit(f"  {vocabulary_check.describe(n)}")
            _emit("")
            _emit(vocabulary_check.suggest(repo, names[0]))
            return 1

    if repo.config.vocabulary:
        try:
            paths = vocabulary_path.check(repo, staged, wvs)
        except GateError as exc:
            _emit(f"mutation-gate refused: {exc}")
            return 2
        if paths:
            _emit(f"BLOCKED: vocabulary-path — {len(paths)} finding(s).")
            for p in paths:
                _emit(f"  {vocabulary_path.describe(p)}")
            _emit("")
            _emit(vocabulary_path.suggest(repo, paths[0]))
            return 1

    if repo.config.vocabulary:
        try:
            diffs, collisions = vocabulary_wordnet.check(repo, all_changed, wvs, staged)
        except GateError as exc:
            _emit(f"mutation-gate refused: {exc}")
            return 2
        if diffs:
            _emit(vocabulary_wordnet.report(diffs))
            _emit("")
        if collisions:
            lines = [f"  {c.source}:{c.line}: `{c.word}` shares a WordNet sense with "
                     f"`{c.other}` ({c.pos})" for c in collisions]
            if repo.config.vocabulary_synonyms == "report":
                _emit(f"REPORT: vocabulary-synonyms — {len(collisions)} WordNet collision(s).")
                for line in lines:
                    _emit(line)
            else:
                _emit(f"BLOCKED: vocabulary-synonyms — {len(collisions)} WordNet collision(s).")
                for line in lines:
                    _emit(line)
                _emit("")
                _emit(vocabulary_wordnet.suggest(repo, collisions[0]))
                return 1

    if args.file:
        changed = all_changed
    else:
        changed, excluded = _gated_changes(repo, all_changed)
        for f, prefix in excluded.items():
            _emit(f"  {f}: not gated — {CONFIG_NAME} exclude_paths {prefix!r}")
    if not changed:
        _emit("mutation-gate: no gated source files in this change — no mutants, so no adversary review")
        _warn_stale_report(repo, staged)
        return 0

    try:
        mutants.require_ast_grep()
    except GateError as exc:
        _emit(f"mutation-gate refused: {exc}")
        return 2

    if args.dry_run:
        for rel, lines in sorted(changed.items()):
            cands = coverage_map.candidates(repo, rel)
            gen = mutants.generate(repo.root, {rel: lines}, repo.config.language)
            _emit(f"{rel}: {len(cands)} candidate test file(s), {len(gen)} mutant(s)")
            _warn_stale_waivers(repo, rel, wvs, staged)
            for c in cands:
                _emit(f"    test  {c.relative_to(repo.root)}")
            for m in gen:
                _emit(f"    mut   {m.line}:{m.column}: {m.old} => {m.new}")
        return 0

    _emit(f"mutation-gate: {len(changed)} changed source file(s)")
    args.is_refusal_repeatable = False
    all_survivors, all_cands, blocked, file_survivors = [], [], False, []
    try:
        for rel, lines in sorted(changed.items()):
            file_survivors = []
            file_blocked, survivors, cands = _gate_file(
                repo, rel, lines, wvs, on_demand=bool(args.file), staged=staged,
                survivors=file_survivors,
            )
            blocked |= file_blocked
            all_survivors.extend(survivors)
            all_cands.extend(cands)
    except GateError as exc:
        _emit(f"mutation-gate refused: {exc}")
        args.is_refusal_repeatable = (
            isinstance(exc, runner.EnvironmentUnavailable) and not blocked and not file_survivors
        )
        return 2

    if blocked:
        _emit("")
        _emit(f"BLOCKED: {len(all_survivors)} mutant(s) survived with no waiver.")
        for m in all_survivors:
            _emit(f"  {m.ident}")
        if all_survivors:
            _emit("")
            _emit(f"Write the killing test, or record a waiver in {waivers.path(repo)}:")
            _emit(waivers.suggest(all_survivors[0], _line_text_of(repo, all_survivors[0])))
        return 1

    _emit("mutation-gate: pass")
    if not args.no_adversary and all_cands and adversary.is_round_limit_reached(repo):
        _emit(f"mutation-gate: this branch has used its {adversary.ROUND_LIMIT} adversary rounds — "
              "review skipped")
        _warn_stale_report(repo, staged)
    elif not args.no_adversary and all_cands:
        intent = adversary.resolve_intent(
            repo, args.user_prompt, _session_prompt(transcript_path)
        )
        findings = adversary.run(sorted(set(all_cands)), intent, "")
        adversary.record_round(repo, findings)
        path = _write_report(repo, "adversary", findings, staged)
        _emit("")
        _emit(f"── adversary (isolated; reports only, never blocks; saved to {path}) ──")
        _emit(findings)
    else:
        if not args.no_adversary:
            _emit("mutation-gate: no covering tests for any gated file — "
                  "no mutants to review, so no adversary review")
        _warn_stale_report(repo, staged)
    if not args.no_adversary and model_vv.model_changed(repo, all_changed):
        findings = model_vv.blind_pass(repo)
        path = _write_report(repo, "blind-pass", findings, staged)
        _emit("")
        _emit(f"── blind pass (code only, no spec; reports only, never blocks; saved to {path}) ──")
        _emit(findings)
    return 0


def _gated_changes(repo, all_changed: dict) -> tuple[dict, dict[str, str]]:
    changed, excluded = {}, {}
    for f, lines in all_changed.items():
        if not mutants.language_of(f) or repo.is_test(f):
            continue
        prefix = _excluded(repo, f)
        if prefix:
            excluded[f] = prefix
        else:
            changed[f] = lines
    return changed, excluded


def _print_gated_files(repo, staged: bool) -> int:
    try:
        all_changed = mutants.changed_lines(repo.root, staged)
    except GateError as exc:
        _emit(f"mutation-gate refused: {exc}")
        return 2
    changed, _ = _gated_changes(repo, all_changed)
    for f in sorted(changed):
        print(f)
    return 0


def _excluded(repo, rel: str) -> str | None:
    return next((p for p in repo.config.exclude_paths if rel.startswith(p)), None)


if __name__ == "__main__":
    sys.exit(main())
