"""Per-file lazy coverage (decisions 25, 26).

No whole-repo map: for each changed file, the transitive import closure gives
candidate tests, one instrumented run narrows them to real coverers, and the
result is cached under the candidate-set blob hashes.
"""

from __future__ import annotations

import ast
import json
import re
import shlex
import sqlite3
import time
from pathlib import Path, PurePosixPath

from . import mutants, runner
from .repo import CACHE_ROOT, Repo, git


def _module_names(path: Path) -> set[str]:
    try:
        tree = ast.parse(path.read_text(errors="ignore"))
    except (SyntaxError, OSError):
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


def _module_path(root: Path, module: str, extra_roots: tuple[Path, ...] = ()) -> Path | None:
    rel = module.replace(".", "/")
    search = (root, *extra_roots)
    for base in search:
        for candidate in (base / f"{rel}.py", base / rel / "__init__.py"):
            if candidate.exists():
                return candidate
    return None


def _resolve_path_expr(node: ast.AST, file_path: Path, names: dict[str, Path]) -> Path | None:
    """`Path(__file__).resolve().parent...`, `.parents[N]`, `NAME / "sub"` chains
    and a `str(...)` wrapper — the shapes a sys.path.insert argument actually
    takes. Anything else is not resolvable statically and yields None, same as
    never having seen the hop."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "str":
        return _resolve_path_expr(node.args[0], file_path, names) if node.args else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _resolve_path_expr(node.left, file_path, names)
        if left is None or not (
            isinstance(node.right, ast.Constant) and isinstance(node.right.value, str)
        ):
            return None
        return left / node.right.value
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        owner = _resolve_path_expr(node.value, file_path, names)
        return None if owner is None else owner.parent
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "parents"
    ):
        owner = _resolve_path_expr(node.value.value, file_path, names)
        idx = node.slice
        if owner is None or not (isinstance(idx, ast.Constant) and isinstance(idx.value, int)):
            return None
        for _ in range(idx.value + 1):
            owner = owner.parent
        return owner
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "resolve":
        return _resolve_path_expr(node.func.value, file_path, names)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Path":
        if len(node.args) == 1 and isinstance(node.args[0], ast.Name) and node.args[0].id == "__file__":
            return file_path
        return None
    return None


def _sys_path_roots(path: Path) -> list[Path]:
    """Directories a test adds to sys.path before a bare import, e.g.
    `sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))` then
    `from geo_frame import ...`. Without this the import-closure hop below never
    sees the module — the test imports `geo_frame`, not `tools.geo_frame`."""
    try:
        tree = ast.parse(path.read_text(errors="ignore"))
    except (SyntaxError, OSError):
        return []
    file_path = path.resolve()
    names: dict[str, Path] = {}
    roots: list[Path] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            resolved = _resolve_path_expr(node.value, file_path, names)
            if resolved is not None:
                names[node.targets[0].id] = resolved
        else:
            for added in _sys_path_additions(node):
                resolved = _resolve_path_expr(added, file_path, names)
                if resolved is not None:
                    roots.append(resolved)
    return roots


def _is_sys_path(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "path"


def _list_elements(node: ast.AST) -> list[ast.expr]:
    return node.elts if isinstance(node, ast.List) else []


def _sys_path_additions(node: ast.AST) -> list[ast.expr]:
    if (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Subscript)
        and _is_sys_path(node.targets[0].value)
        and isinstance(node.targets[0].slice, ast.Slice)
    ):
        return _list_elements(node.value)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and _is_sys_path(node.func.value)
    ):
        if node.func.attr == "insert" and len(node.args) == 2:
            return [node.args[1]]
        if node.func.attr == "append" and len(node.args) == 1:
            return [node.args[0]]
        if node.func.attr == "extend" and len(node.args) == 1:
            return _list_elements(node.args[0])
    return []


def _test_files(repo: Repo, language: str, suffix: str) -> list[Path]:
    out: list[Path] = []
    for tp in repo.config.for_language(language).test_paths:
        base = repo.root / tp
        if base.exists():
            out.extend(sorted(base.rglob(f"test_*{suffix}")))
            out.extend(sorted(base.rglob(f"*_test{suffix}")))
    out.extend(_globbed(repo, language, (suffix,)))
    return sorted(set(out))


def _globbed(repo: Repo, language: str, suffixes: tuple[str, ...]) -> list[Path]:
    return [
        repo.root / rel for rel in repo.glob_tests(language) if rel.endswith(suffixes)
    ]


CPP_SUFFIXES = (".cpp", ".hpp", ".cc", ".h", ".cu", ".cuh")
TS_SUFFIXES = (".ts", ".tsx")


def _ts_test_files(repo: Repo) -> list[Path]:
    """Vitest names tests `*.test.ts(x)`, not `test_*`/`*_test`, so `_test_files`'s
    glob doesn't apply."""
    out: list[Path] = []
    for tp in repo.config.for_language("typescript").test_paths:
        base = repo.root / tp
        if base.exists():
            out.extend(sorted(base.rglob("*.test.ts")))
            out.extend(sorted(base.rglob("*.test.tsx")))
    out.extend(_globbed(repo, "typescript", TS_SUFFIXES))
    return sorted(set(out))


def _godot_project_root(repo: Repo, target: str) -> Path:
    for parent in (repo.root / target).parents:
        if (parent / "project.godot").is_file() or parent == repo.root:
            return parent
    return repo.root


_QUOTED_RESOURCE = re.compile(r"[\"']([^\"'\n]+\.(?:gd|tscn))[\"']")
_AUTOLOAD_ENTRY = re.compile(r"^(\w+)=\"\*?res://([^\"]+)\"", re.M)


def _resource_paths(project: Path, source: Path) -> set[Path]:
    """`res://` resolves against project.godot's directory, a bare path against `source`'s."""
    return {((project / quoted.removeprefix("res://")) if quoted.startswith("res://")
             else (source.parent / quoted)).resolve()
            for quoted in _QUOTED_RESOURCE.findall(source.read_text())}


def _global_names(project: Path, reached: set[Path]) -> re.Pattern[str] | None:
    """A `class_name` or an autoload reaches a script with no path in the caller."""
    names = {declared.group(1) for script in reached if script.suffix == ".gd"
             if (declared := re.search(r"^class_name\s+(\w+)", script.read_text(), re.M))}
    settings = project / "project.godot"
    if settings.is_file():
        autoloads = settings.read_text().partition("[autoload]")[2].split("\n[", 1)[0]
        names |= {name for name, path in _AUTOLOAD_ENTRY.findall(autoloads)
                  if (project / path).resolve() in reached}
    return re.compile("|".join(rf"\b{name}\b" for name in sorted(names))) if names else None


def _reaches(project: Path, source: Path, reached: set[Path]) -> bool:
    names = _global_names(project, reached)
    return bool(_resource_paths(project, source) & reached) or bool(
        names and names.search(source.read_text()))


def _gdscript_tests(repo: Repo, target: str, depth: int) -> tuple[list[Path], list[Path]]:
    """(named after the target, reaching it). A scene attaching the target
    counts as the target; other hops count against `depth`."""
    tests = _test_files(repo, "gdscript", ".gd")
    project = _godot_project_root(repo, target)
    scenes = sorted(project.rglob("*.tscn"))
    reached = {(repo.root / target).resolve()}
    reached |= {s.resolve() for s in scenes if _resource_paths(project, s) & reached}
    sources = [f for f in sorted(project.rglob("*.gd")) + scenes if f not in tests]
    for _ in range(max(1, depth) - 1):
        reached |= {f.resolve() for f in sources if _reaches(project, f, reached)}
    stem = Path(target).stem
    return ([t for t in tests if t.stem in (f"{stem}_test", f"test_{stem}")],
            [t for t in tests if _reaches(project, t, reached)])


def _gdscript_candidates(repo: Repo, target: str) -> list[Path]:
    named, reaching = _gdscript_tests(repo, target, repo.config.closure_depth)
    tests = _test_files(repo, "gdscript", ".gd")
    return [t for t in tests if t in named or t in reaching] or tests


def gdscript_narrow_tests(repo: Repo, target: str) -> list[Path]:
    """The tests named after `target`, else the ones reaching it in one hop."""
    named, direct = _gdscript_tests(repo, target, 1)
    return named or direct


def candidates(repo: Repo, target: str) -> list[Path]:
    """Test files reaching `target` within `closure_depth` import hops.

    Depth 1 (direct import) is the default because unbounded closure selects
    almost the whole suite: a module importing a common `core` is reachable from
    nearly every test, and the instrumented run then costs what the whole-repo
    map of decision 25 exists to avoid. Measured on naval-planner's geometry.py, the 5
    direct importers gave verdicts identical to the full 1318-test tier on all
    14 ground-truth mutants.

    Misses tests that reach code without importing it — subprocess and spawn
    tests. Documented caveat of decision 26, not a defect.
    """
    if target.endswith(".gd"):
        return _gdscript_candidates(repo, target)
    if target.endswith(CPP_SUFFIXES):
        # Whole suite, no narrowing: a compiled C++ suite runs in seconds, so a
        # name or include heuristic buys nothing and a miss is a false SURVIVED.
        return sorted(
            {repo.root / rel for rel in repo.glob_tests("cpp")}
            | set(_test_files(repo, "cpp", ".cpp"))
        )
    if target.endswith(TS_SUFFIXES):
        # Same reasoning as C++: a vitest suite this fast (debris-scatter's 125
        # tests run in well under a second) makes narrowing not worth building,
        # and `covering_tests` already treats every non-.py target this way.
        return _ts_test_files(repo)
    target_path = (repo.root / target).resolve()
    config_roots = tuple(repo.root / r for r in repo.config.import_roots)
    hits: list[Path] = []
    for test in _test_files(repo, mutants.language_of(target) or "python", ".py"):
        seen: set[Path] = {test.resolve()}
        frontier, found_it = [test], False
        for _ in range(max(1, repo.config.closure_depth)):
            nxt: list[Path] = []
            for current in frontier:
                extra_roots = (*config_roots, *_sys_path_roots(current))
                for module in _module_names(current):
                    hop = _module_path(repo.root, module, extra_roots)
                    if hop is None or hop.resolve() in seen:
                        continue
                    if hop.resolve() == target_path:
                        found_it = True
                        break
                    seen.add(hop.resolve())
                    nxt.append(hop)
                if found_it:
                    break
            if found_it or not nxt:
                break
            frontier = nxt
        if found_it:
            hits.append(test)
    return hits


def blob_hashes(repo: Repo, paths: list[Path]) -> list[str]:
    rels = [str(p.relative_to(repo.root)) for p in paths]
    if not rels:
        return []
    out = git("hash-object", *rels, cwd=repo.root)
    return sorted(out.split())


_CACHE_VERSION = "3"
_COARSEST_MTIME_STEP_S = 2.0


def _cache_path(repo: Repo, target: str, fingerprint: str) -> Path:
    safe = target.replace("/", "__")
    return CACHE_ROOT / repo.key / "coverage" / f"{safe}.{_CACHE_VERSION}.{fingerprint}.json"


def _cov_scope(target: str) -> str:
    """`--cov=<dir>/<file>.py` warns module-not-imported and yields no contexts
    (#133); the containing directory still gets measured, and `_read_contexts`
    narrows the result back down to `target` by path."""
    return str(Path(target).parent)


class EmptyCoverageError(Exception):
    pass


def covering_tests(
    repo: Repo, target: str, cands: list[Path], fingerprint: str
) -> dict[int, list[str]]:
    """line -> test ids that executed it, cached by the candidate-set fingerprint.
    A line run only at import maps to []; a line nothing ran is absent."""
    if not target.endswith(".py"):
        return {}  # coverage.py contexts are the only per-line source there is
    cache = _cache_path(repo, target, fingerprint)
    if cache.exists():
        return {int(k): v for k, v in json.loads(cache.read_text()).items()}

    if not cands:
        return {}
    lang_cfg = repo.config.for_language("python")
    rels = shlex.join(str(p.relative_to(repo.root)) for p in cands)
    cmd = lang_cfg.coverage_command.format(file=_cov_scope(target), tests=rels)
    # Same suite plus instrumentation, so the baseline cap is the honest bound.
    run_start = time.time()
    verdict = runner.run_capped(repo, cmd, repo.config.baseline_timeout_for(target))
    if verdict in (runner.FAILED, runner.ABORTED, runner.TIMED_OUT):
        raise EmptyCoverageError(f"the coverage run {verdict}")
    data_file = repo.root / lang_cfg.coverage_data_file
    if data_file.exists() and data_file.stat().st_mtime < run_start - _COARSEST_MTIME_STEP_S:
        raise EmptyCoverageError(f"{lang_cfg.coverage_data_file} predates this coverage run")

    mapping = _read_contexts(repo, target, lang_cfg.coverage_data_file)
    if not any(mapping.values()):
        raise EmptyCoverageError(f"no test recorded a line of {target}")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({str(k): v for k, v in mapping.items()}))
    return mapping


def _numbits_to_lines(numbits: bytes) -> list[int]:
    """Decode coverage.py's line bitmap: byte i, bit j -> line i*8+j, matching
    coveragepy's own `nums_to_numbits` (#133). Read directly so the host needs
    no `coverage` install (decision behind #49)."""
    return [
        i * 8 + j
        for i, byte in enumerate(numbits)
        for j in range(8)
        if byte & (1 << j)
    ]


def _measured_file_id(repo: Repo, target: str, files: list[tuple[int, str]]) -> int:
    """A test_command run in docker records the container's mount path, not the host's
    (#358), so a lone row ending in `target`'s components stands in for an exact match.
    Two such rows are ambiguous: no mapping is safer than narrowing to the wrong file's tests."""
    target_path = (repo.root / target).resolve()
    exact = [fid for fid, path in files if Path(path).resolve() == target_path]
    if exact:
        return exact[0]
    parts = Path(target).parts
    tails = [fid for fid, path in files if PurePosixPath(path).parts[-len(parts):] == parts]
    if not tails:
        raise EmptyCoverageError(f"no row in the data file matches {target}")
    if len(tails) > 1:
        raise EmptyCoverageError(f"{len(tails)} rows in the data file end in {target}")
    return tails[0]


def _read_contexts(repo: Repo, target: str, coverage_data_file: str) -> dict[int, list[str]]:
    data_file = repo.root / coverage_data_file
    if not data_file.exists():
        raise EmptyCoverageError(f"no data file at {coverage_data_file}")
    con = sqlite3.connect(f"file:{data_file}?mode=ro", uri=True)
    try:
        file_id = _measured_file_id(repo, target, con.execute("SELECT id, path FROM file").fetchall())
        rows = con.execute(
            "SELECT line_bits.numbits, context.context FROM line_bits "
            "JOIN context ON context.id = line_bits.context_id "
            "WHERE line_bits.file_id = ?",
            (file_id,),
        ).fetchall()
    except sqlite3.DatabaseError:
        raise EmptyCoverageError(f"{coverage_data_file} is not a readable coverage database") from None
    finally:
        con.close()
    result: dict[int, list[str]] = {}
    for numbits, context in rows:
        for line in _numbits_to_lines(numbits):
            ids = result.setdefault(line, [])
            if context:
                ids.append(context)
    return result
