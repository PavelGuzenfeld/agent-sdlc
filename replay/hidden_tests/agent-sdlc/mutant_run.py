from pathlib import Path

import pytest
from gate_repo import PYTEST

from mutation_gate import runner
from mutation_gate.mutants import Mutant
from mutation_gate.repo import Config, GateError, Repo

MUTANT = Mutant(file="src/x.py", line=1, start=0, end=1, old="a", new="b", kind="op")
REFUSED = "refused"


@pytest.fixture
def score_mutant(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(runner, "CACHE_ROOT", tmp_path / "cache")
    root = tmp_path / "work"
    (root / "src").mkdir(parents=True)
    (root / "src/x.py").write_text("a")
    repo = Repo(root=root, origin="", remotes=(), config=Config())

    def score(test_source: str, options: str = "", command: str = "") -> str:
        (root / "test_t.py").write_text(test_source)
        try:
            return runner.classify(repo, MUTANT, ["test_t.py"], command or f"{PYTEST} {options} {{tests}}", 60.0).verdict
        except GateError:
            return REFUSED
        finally:
            assert (root / "src/x.py").read_text() == "a"

    return score
