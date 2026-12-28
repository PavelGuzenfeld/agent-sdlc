import re
import subprocess
import sys
from pathlib import Path

from native_build import build_native_modules


def test_the_flag_table_shows_043_and_044_ns_with_a_digit_to_spare(tmp_path):
    binary = tmp_path / "polynomial_flags"
    source = Path.cwd() / "ai-cpp-l12" / "polynomial_flags.cpp"
    subprocess.run(["g++", "-O2", "-std=c++23", str(source), "-o", str(binary)], check=True)
    out = subprocess.run([str(binary)], check=True, capture_output=True, text=True).stdout
    assert len(re.search(r"time_per_iter = \d+\.(\d+) ns", out).group(1)) >= 3


def test_the_tax_table_shows_24_and_26_ns_with_a_digit_to_spare(tmp_path):
    native = build_native_modules("ai-cpp-l21", tmp_path)
    run = subprocess.run(
        [sys.executable, "measure_tax.py"], cwd=Path.cwd() / "ai-cpp-l21", capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(native)},
    )
    assert run.returncode == 0, run.stderr
    assert len(re.search(r"^mutex lock\+unlock.*?\d+\.(\d+)\s*$", run.stdout, re.M).group(1)) >= 2
