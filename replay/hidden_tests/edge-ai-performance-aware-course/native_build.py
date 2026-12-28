import subprocess
from pathlib import Path


def build_native_modules(lesson: str, build: Path) -> Path:
    for command in (
        ["cmake", "-S", str(Path.cwd() / lesson), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release"],
        ["cmake", "--build", str(build), "-j2"],
    ):
        run = subprocess.run(command, capture_output=True, text=True)
        assert run.returncode == 0, run.stdout + run.stderr
    return build
