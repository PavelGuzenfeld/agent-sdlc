import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from native_build import build_native_modules

LESSON = "ai-cpp-l4"
NATIVE_MODULES = ["bbox_native", "buffer_pool_native", "history_view_native"]


@pytest.fixture(scope="module")
def built_modules(tmp_path_factory):
    return build_native_modules(LESSON, tmp_path_factory.mktemp("build"))


def _run_benchmark(built_modules, tmp_path, modules):
    for name in ("benchmark_nanobind.py", "bbox_slow.py"):
        shutil.copy(Path.cwd() / LESSON / name, tmp_path)
    for name in modules:
        shutil.copy(built_modules / f"{name}.so", tmp_path)
    return subprocess.run(
        [sys.executable, "benchmark_nanobind.py"], cwd=tmp_path, capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin"},
    )


@pytest.mark.parametrize("missing", NATIVE_MODULES)
def test_the_benchmark_exits_nonzero_when_a_native_module_is_missing(built_modules, tmp_path, missing):
    run = _run_benchmark(built_modules, tmp_path, [name for name in NATIVE_MODULES if name != missing])
    assert run.returncode != 0, run.stdout


def test_the_benchmark_exits_zero_when_every_native_module_is_present(built_modules, tmp_path):
    run = _run_benchmark(built_modules, tmp_path, NATIVE_MODULES)
    assert run.returncode == 0, run.stderr
