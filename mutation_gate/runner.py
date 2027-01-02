"""Apply, test, classify, restore (decision 18).

Mutation is in place with a byte-level backup, never `git checkout` — the gate
always runs against a dirty tree, which is exactly what mutate.sh refuses.
A leftover backup means a previous run died; it is restored and the run refuses.
"""

from __future__ import annotations

import contextlib
import os
import re
import hashlib
import shlex
import shutil
import signal
import socket
import subprocess
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .mutants import Mutant
from .repo import CACHE_ROOT, GateError, Repo

KILLED, SURVIVED, NO_TESTS = "KILLED", "SURVIVED", "NO-TESTS"
# Still killed — a mutant that hangs the suite is a mutant the suite noticed, and
# a gate that blocks on it is worse than a wrong verdict. Named apart because a
# merely slow build times out identically, and that is a kill nobody earned (#78).
KILLED_TIMEOUT = "KILLED-TIMEOUT"

PASSED, FAILED, TIMED_OUT = "passed", "failed", "timed out"
ABORTED = "aborted before any test failed"
PYTEST_ABORT_EXIT_CODES = frozenset({3, 4, 5})
SIGKILL_EXIT_CODES = frozenset({128 + signal.SIGKILL, -signal.SIGKILL})
ERROR_LINE_PATTERN = rb"^(?:E\s+|(?:FAILED|ERROR) \S+ - )?[\w.]+: "
DOCKER_LINE_PATTERN = rb"^(?:[\w.]+: )?"
UNREACHABLE_DOCKER_CAUSE = "no reachable docker daemon"
DOCKER_COMMAND_RE = re.compile(r"\bdocker\s")
ENVIRONMENT_FAILURE_CAUSES = {
    ERROR_LINE_PATTERN + rb"CUDA out of memory": "a GPU out-of-memory error",
    DOCKER_LINE_PATTERN + rb"Cannot connect to the Docker daemon": "no reachable docker daemon",
    DOCKER_LINE_PATTERN + rb"failed to connect to the docker API": "no reachable docker daemon",
}
TEST_FAILURE_LINE_RE = re.compile(rb"^E\s+\S", re.MULTILINE)
ANSI_COLOR_RE = re.compile(rb"\x1b\[[0-9;]*m")
CAPTURED_OUTPUT_RE = re.compile(
    rb"^-+ Captured [^\n]*$.*?(?=^([-_=])\1* [^\n]* \1+$|^\S[^\n]*:\d+: |\Z)",
    re.MULTILINE | re.DOTALL,
)
CAPTURED_SECTION_RE = re.compile(
    rb"^-+ Captured [^\n]*$.*?(?=^([-_=])\1* [^\n]* \1+$|\Z)", re.MULTILINE | re.DOTALL
)
# Exit 0 with no pass marker: a runner that never loaded the code still exits 0,
# and the gate would read that as every mutant surviving.
NO_PASS_MARKER = "exited 0 without reporting a pass"
BASELINE_COLLECTION_FAILED = "failed to collect"

_COMMAND_LENGTH_BUDGET = 100_000
_COLLECTION_FAILURE_EXIT_CODE = 2
_COLLECTION_FAILURE_SUBSTRING = "error collecting"
_COLLECTION_FAILURE_INTERRUPTED_RE = re.compile(
    r"interrupted:\s*\d+\s+errors?\s+during\s+collection"
)

# Seconds a SIGTERMed test command gets to stop its container before SIGKILL.
TERM_GRACE_SECONDS = 15.0

DOCKER_RUN_RE = re.compile(r"\bdocker\s+run\b")

UNWRITTEN_PYCACHE = "/nonexistent/mutation-gate-pycache"

# Root in the container writes these into the bind-mounted repo as directories a
# host user then cannot rm without starting another container (#74).
NO_ROOT_CACHE = (
    f"-e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPYCACHEPREFIX={UNWRITTEN_PYCACHE}"
    " -e PYTEST_ADDOPTS='-p no:cacheprovider'"
)
TERMINAL_WIDTH = "1000"
UNCUT_SUMMARY_ENVIRONMENT = {"COLUMNS": TERMINAL_WIDTH, "BUILD_NUMBER": "1"}
DOCKER_RUN_ENVIRONMENT = NO_ROOT_CACHE + "".join(
    f" -e {name}={value}" for name, value in UNCUT_SUMMARY_ENVIRONMENT.items()
)

REMOTE_ENV = "MUTATION_GATE_REMOTE"
SSH_TRANSPORT_FAILURE_EXIT_CODE = 255
REMOTE_CACHE = "~/.cache/mutation-gate"

GIT_REPO_SCOPED = ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")
NO_BYTECODE = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPYCACHEPREFIX": UNWRITTEN_PYCACHE}


def _test_env() -> dict[str, str]:
    """The environment a repo's own command runs in. Git exports these into every
    hook and they override `-C`, so a suite that builds a temp repo stages into
    the commit being gated instead (flowdiff#83)."""
    return {k: v for k, v in os.environ.items() if k not in GIT_REPO_SCOPED} | NO_BYTECODE | (
        UNCUT_SUMMARY_ENVIRONMENT
    )


@dataclass
class Result:
    mutant: Mutant
    verdict: str
    tests: list[str]


def _backup_dir(repo: Repo) -> Path:
    return CACHE_ROOT / repo.key / "backup"


def recover(repo: Repo) -> list[str]:
    """Restore anything a killed run left mutated. Returns what was restored."""
    bdir = _backup_dir(repo)
    if not bdir.exists():
        return []
    restored = []
    for saved in sorted(bdir.rglob("*")):
        if not saved.is_file():
            continue
        rel = saved.relative_to(bdir)
        target = repo.root / rel
        shutil.copyfile(saved, target)
        saved.unlink()
        restored.append(str(rel))
    return restored


@contextmanager
def mutated(repo: Repo, mutant: Mutant):
    target = repo.root / mutant.file
    backup = _backup_dir(repo) / mutant.file
    backup.parent.mkdir(parents=True, exist_ok=True)
    original = target.read_bytes()
    backup.write_bytes(original)

    def restore(*_):
        target.write_bytes(original)
        backup.unlink(missing_ok=True)

    previous = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    for sig in previous:
        signal.signal(sig, lambda *_: (restore(), exit(130)))
    try:
        target.write_bytes(
            original[: mutant.start] + mutant.new.encode() + original[mutant.end :]
        )
        yield
    finally:
        restore()
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _prepare_docker_run(cmd: str) -> tuple[str, str | None]:
    """A `docker run` gets DOCKER_RUN_ENVIRONMENT, and a unique --name when the command
    names none. The returned name is what `_terminate` may `docker rm -f`, so it
    is None whenever the pack did not choose it.

    A hung container cannot be signalled away. `docker run` proxies SIGTERM to
    PID 1, but a PID 1 with no installed handler — pytest, sleep — ignores it by
    kernel rule, and SIGKILL reaches only the local client. `docker rm -f` is the
    only thing that reliably stops it. Measured: the container outlived a
    process-group SIGTERM by 20s+ and died instantly to `docker rm -f`.
    """
    if not DOCKER_RUN_RE.search(cmd):
        return cmd, None
    if "--name" in cmd:
        return DOCKER_RUN_RE.sub(f"docker run {DOCKER_RUN_ENVIRONMENT}", cmd, count=1), None
    name = f"mutation-gate-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    return DOCKER_RUN_RE.sub(f"docker run --name {name} {DOCKER_RUN_ENVIRONMENT}", cmd, count=1), name


def _remote_dir(repo: Repo) -> str:
    identity = f"{socket.gethostname()}:{repo.root}".encode()
    return f"{REMOTE_CACHE}/{hashlib.sha256(identity).hexdigest()[:16]}"


GLOB_METACHARACTERS = re.compile(rb"([\\*?\[])")


def _anchored_patterns(listed_paths: bytes) -> bytes:
    """`--files-from` turns off the recursion `--delete` needs, so the list goes in
    as include patterns. Each path is anchored and escaped to match only itself."""
    return b"\0".join(
        b"/" + GLOB_METACHARACTERS.sub(rb"\\\1", path)
        for path in listed_paths.split(b"\0") if path
    ) + b"\0"


def _sync_to_remote(repo: Repo, remote: str, directory: str) -> None:
    try:
        files = subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"],
            cwd=repo.root, env=_test_env(), capture_output=True, check=True,
        ).stdout
        synced = subprocess.run(
            ["rsync", "-a", "--checksum", "--delete", "--delete-excluded", "--mkpath", "--prune-empty-dirs",
             "--from0", "--include-from=-", "--include=*/", "--exclude=*",
             "./", f"{remote}:{directory.removeprefix('~/')}/"],
            cwd=repo.root, input=_anchored_patterns(files), capture_output=True, check=False,
        )
    except FileNotFoundError as exc:
        raise GateError(f"cannot sync to {remote}: {exc}") from exc
    if synced.returncode != 0:
        raise GateError(
            f"rsync to {remote} failed ({synced.returncode}): "
            f"{synced.stderr.decode(errors='replace').strip()}"
        )


def _on_remote(repo: Repo, cmd: str, timeout: float | None) -> str:
    """`cmd` as it must run, over ssh in a freshly synced copy when
    MUTATION_GATE_REMOTE is set. The directory stays unquoted so the remote
    shell expands `~`."""
    remote = os.environ.get(REMOTE_ENV)
    if not remote:
        return cmd
    directory = _remote_dir(repo)
    _sync_to_remote(repo, remote, directory)
    if timeout is not None:
        cmd = f"timeout --kill-after={TERM_GRACE_SECONDS:g} {timeout:g} sh -c {shlex.quote(cmd)}"
    exports = " ".join(f"{name}={value}" for name, value in UNCUT_SUMMARY_ENVIRONMENT.items())
    return f"ssh {shlex.quote(remote)} {shlex.quote(f'export {exports}; cd {directory} && {cmd}')}"


def _refuse_ssh_failure(returncode: int) -> None:
    if os.environ.get(REMOTE_ENV) and returncode == SSH_TRANSPORT_FAILURE_EXIT_CODE:
        raise GateError(
            f"ssh to {os.environ[REMOTE_ENV]} failed (exit 255): the test command "
            "never ran, so the run proves nothing about the mutant"
        )


class EnvironmentUnavailable(GateError):
    """A docker command reported the daemon unreachable and the gate's own probe agreed."""


def _has_traceback_frame_in(out: bytes, path: str) -> bool:
    """`path` is repo-relative, as pytest's short traceback prints a file under its working directory."""
    frame = rb"^" + re.escape(path.encode()) + rb":\d+: in "
    reported = CAPTURED_SECTION_RE.sub(b"", ANSI_COLOR_RE.sub(b"", out))
    return re.search(frame, reported, re.MULTILINE) is not None


def _environment_causes(out: bytes) -> list[str]:
    reported = CAPTURED_OUTPUT_RE.sub(b"", ANSI_COLOR_RE.sub(b"", out))
    return [
        label for marker, label in ENVIRONMENT_FAILURE_CAUSES.items()
        if (hit := re.search(marker, reported, re.MULTILINE))
        and not TEST_FAILURE_LINE_RE.search(reported[:hit.start()])
    ]


def _is_docker_daemon_unreachable() -> bool:
    """Asked by the gate, since a test can print the daemon's error. A remote daemon
    is never asked, so its outage keeps blocking."""
    if os.environ.get(REMOTE_ENV):
        return False
    try:
        probe = subprocess.run(
            ["docker", "version"], env=_test_env(), capture_output=True,
            timeout=TERM_GRACE_SECONDS, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode != 0


def _is_docker_outage(command: str, found: list[str]) -> bool:
    return bool(
        UNREACHABLE_DOCKER_CAUSE in found
        and DOCKER_COMMAND_RE.search(command)
        and _is_docker_daemon_unreachable()
    )


def _refuse_environment_failure(command: str, returncode: int, found: list[str]) -> None:
    """Bare `MemoryError` is no marker: a mutant can raise it in plain code, a real kill.
    A marker counts only where ERROR_LINE_PATTERN puts it on an error line: pytest
    echoes test source and frame arguments, and a marker there is test code (#465)."""
    refusal = GateError
    if returncode in SIGKILL_EXIT_CODES:
        cause = f"was killed by SIGKILL (exit {returncode}), as the out-of-memory killer does"
    elif returncode != 0 and found:
        cause = f"reported {found[0]} and exited {returncode}"
        if _is_docker_outage(command, found):
            refusal = EnvironmentUnavailable
    else:
        return
    raise refusal(
        f"test command {cause}: the environment failed, not a test the mutant broke, "
        "so the run proves nothing about the mutant. Fix the environment and re-run."
    )


def _terminate(proc: subprocess.Popen, container: str | None) -> None:
    """Remove the container first, then reap the process group it was attached to."""
    if container:
        remote = os.environ.get(REMOTE_ENV)
        removal = ["docker", "rm", "-f", container]
        subprocess.run(
            ["ssh", remote, shlex.join(removal)] if remote else removal,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pgid, signal.SIGTERM)
    try:
        proc.wait(timeout=TERM_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pgid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=TERM_GRACE_SECONDS)


def run_capped(
    repo: Repo, command: str, timeout: float | None = None, mutated_file: str | None = None
) -> str:
    """One of the verdicts above, within `timeout`, with any container the
    command started removed if it overruns. Every subprocess the gate starts
    goes through here, or a hang wedges the run and leaks what it was holding."""
    cmd, container = _prepare_docker_run(command)
    cmd = _on_remote(repo, cmd, timeout)
    pattern = repo.config.pass_pattern
    proc = subprocess.Popen(
        cmd, shell=True, cwd=repo.root,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=True, env=_test_env(),
    )
    try:
        # communicate, not wait: a filled pipe deadlocks a process we also time out.
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _terminate(proc, container)
        return TIMED_OUT
    _refuse_ssh_failure(proc.returncode)
    out = out or b""
    _refuse_environment_failure(command, proc.returncode, _environment_causes(out))
    if proc.returncode in PYTEST_ABORT_EXIT_CODES:
        broke_the_load = mutated_file and _has_traceback_frame_in(out, mutated_file)
        return FAILED if broke_the_load else ABORTED
    if proc.returncode != 0:
        return FAILED
    if pattern and not re.search(pattern, (out or b"").decode(errors="ignore")):
        return NO_PASS_MARKER
    return PASSED


def _run_tests(
    repo: Repo,
    tests: list[str],
    test_command: str,
    timeout: float | None = None,
    mutated_file: str | None = None,
) -> str:
    """Verdict within `timeout`. Timing out is not-green: a mutant can make the
    suite hang — `break` to `continue`, or a divide that never settles — and a
    hung gate is worse than a wrong verdict."""
    for command in _test_commands(test_command, tests):
        verdict = run_capped(repo, command, timeout, mutated_file)
        if verdict != PASSED:
            return verdict
    return PASSED


def _test_commands(test_command: str, tests: list[str]) -> list[str]:
    """One command per slice of `tests` that fits the kernel's 128 KB single-argument
    limit. Past it, node ids collapse to their files, then the files are chunked."""
    command = test_command.format(tests=shlex.join(tests))
    if len(command) <= _COMMAND_LENGTH_BUDGET:
        return [command]
    files = list(dict.fromkeys(test.split("::")[0] for test in tests))
    budget = _COMMAND_LENGTH_BUDGET - len(test_command.format(tests=""))
    commands, chunk, length = [], [], 0
    for path in files:
        cost = len(shlex.quote(path)) + 1
        if chunk and length + cost > budget:
            commands.append(test_command.format(tests=shlex.join(chunk)))
            chunk, length = [], 0
        chunk.append(path)
        length += cost
    commands.append(test_command.format(tests=shlex.join(chunk)))
    return commands


def _looks_like_collection_failure(returncode: int, output: bytes) -> bool:
    """pytest exits 2 when it could not collect; the markers cover a wrapper
    around pytest that does not pass its exit code through unchanged."""
    if returncode == _COLLECTION_FAILURE_EXIT_CODE:
        return True
    text = output.decode(errors="ignore").lower()
    return _COLLECTION_FAILURE_SUBSTRING in text or bool(
        _COLLECTION_FAILURE_INTERRUPTED_RE.search(text)
    )


def _baseline_outcome(repo: Repo, command: str, timeout: float | None) -> str:
    """As `run_capped`, but always captures output — a baseline is a single run,
    so the pipe is affordable, and only here must a collection error be told
    apart from an ordinary failure."""
    cmd, container = _prepare_docker_run(command)
    cmd = _on_remote(repo, cmd, timeout)
    proc = subprocess.Popen(
        cmd, shell=True, cwd=repo.root,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=True, env=_test_env(),
    )
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _terminate(proc, container)
        return TIMED_OUT
    out = out or b""
    _refuse_ssh_failure(proc.returncode)
    if proc.returncode != 0:
        found = _environment_causes(out)
        if _is_docker_outage(command, found):
            _refuse_environment_failure(command, proc.returncode, found)
        if _looks_like_collection_failure(proc.returncode, out):
            return BASELINE_COLLECTION_FAILED
        return FAILED
    pattern = repo.config.pass_pattern
    if pattern and not re.search(pattern, out.decode(errors="ignore")):
        return NO_PASS_MARKER
    return PASSED


def baseline_green(
    repo: Repo, tests: list[str], test_command: str, timeout: float | None = None
) -> float:
    """Seconds the unmutated suite takes. Refuses rather than reporting, because
    a baseline that is not green makes every later verdict a fabrication."""
    start = time.monotonic()
    verdict = PASSED
    for command in _test_commands(test_command, tests):
        verdict = _baseline_outcome(repo, command, timeout or repo.config.baseline_timeout)
        if verdict != PASSED:
            break
    if verdict == NO_PASS_MARKER:
        raise GateError(
            f"baseline exited 0 but printed no pass_pattern "
            f"({repo.config.pass_pattern!r}). The suite did not report a pass, so "
            "every mutant would report SURVIVED. Check the test command, not the "
            "tests — a runner that cannot load the code still exits 0."
        )
    if verdict == BASELINE_COLLECTION_FAILED:
        raise GateError(
            "baseline suite failed to collect unmutated: pytest could not "
            "import the tests, so every mutant would report KILLED for the "
            "wrong reason. This is an environment problem, not a broken test "
            "suite — rebuild the test image (e.g. `docker build -t <image> .`) "
            "and re-run."
        )
    if verdict != PASSED:
        raise GateError(
            f"baseline suite {verdict} unmutated; every mutant would report "
            "KILLED for the wrong reason"
        )
    return time.monotonic() - start


def rerun_unmutated(
    repo: Repo, tests: list[str], test_command: str, timeout: float | None = None
) -> None:
    """Once after the last mutant: restoring the source leaves behind whatever the
    suite built from the final mutant, and the next language's baseline loads it (#449)."""
    verdict = _run_tests(repo, tests, test_command, timeout or repo.config.baseline_timeout)
    if verdict != PASSED:
        raise GateError(
            f"suite {verdict} on the restored source; build output may still hold a mutant"
        )


def classify(
    repo: Repo,
    mutant: Mutant,
    tests: list[str],
    test_command: str,
    timeout: float | None = None,
) -> Result:
    if not tests:
        return Result(mutant, NO_TESTS, [])
    with mutated(repo, mutant):
        verdict = _run_tests(repo, tests, test_command, timeout, mutant.file)
    if verdict == ABORTED:
        raise GateError(
            f"mutant run {verdict} at {mutant.file}:{mutant.line}: no test failed, so "
            "it proves nothing about the mutant. Pytest exits 3-5 on an internal "
            "error, a usage error or no collected tests; check the environment "
            "(an out-of-memory GPU, a missing image) and re-run."
        )
    if verdict == PASSED:
        return Result(mutant, SURVIVED, tests)
    return Result(mutant, KILLED_TIMEOUT if verdict == TIMED_OUT else KILLED, tests)


@contextmanager
def repo_lock(repo: Repo):
    """One gate per repo. A second instance would see the first's backup, restore
    it mid-mutant, and hand both runs a false SURVIVED."""
    path = CACHE_ROOT / repo.key / "lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = _claim(path, repo)
    try:
        os.write(fd, str(os.getpid()).encode())
    finally:
        os.close(fd)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def _claim(path: Path, repo: Repo) -> int:
    """The lock, or GateError. Creation is O_EXCL and never exists()-then-write:
    two gates starting inside the gap between the check and the write both pass
    the check, and each then restores the other's backup mid-mutant (#79)."""
    for cleaned_stale in (False, True):
        try:
            return os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            holder = _holder(path)
            if holder or cleaned_stale:
                raise GateError(
                    f"another mutation-gate (pid {holder or 'unknown'}) is running in "
                    f"{repo.root.name}; concurrent runs corrupt each other"
                ) from None
            path.unlink(missing_ok=True)
    raise AssertionError("unreachable")


def _holder(path: Path) -> str:
    """The live pid holding `path`, or "" if the holder died without releasing."""
    try:
        pid = path.read_text().strip()
    except OSError:
        return ""
    return pid if pid.isdigit() and Path(f"/proc/{pid}").exists() else ""


def guard_clean_start(repo: Repo) -> None:
    restored = recover(repo)
    if restored:
        raise GateError(
            "a previous run left mutated files; restored "
            + ", ".join(restored)
            + " — verify the tree and re-run"
        )
