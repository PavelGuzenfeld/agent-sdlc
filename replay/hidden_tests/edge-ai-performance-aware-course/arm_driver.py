import subprocess
from pathlib import Path

DRIVER = Path.cwd() / "ai-cpp-l24" / "arm_bench.sh"
MEASURED_WINDOW = (
    'touch -d @1000 "$5/window_start"\ntouch -d @1001 "$5/window_end"\n'
    "echo frame pipeline=P1 latency_ms=1\necho frames_in count=1\n"
    "echo bytes_copied total=100\necho drops pipeline=P1 count=0\n"
)


def drive_arm(tmp_path: Path, arm_body: str, work: Path, **overrides: str) -> subprocess.CompletedProcess:
    run = tmp_path / "arms" / "fake" / "run"
    run.parent.mkdir(parents=True)
    run.write_text("#!/bin/bash\n" + arm_body)
    run.chmod(0o755)
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    (tmp_path / "stat").write_text("cpu 0 0 0 1000000 0 0 0 0 0 0\n")
    env = {
        "PATH": "/usr/bin:/bin", "WORK": str(work), "ARMS_DIR": str(tmp_path / "arms"), "CLIP": str(clip),
        "ARM": "fake", "MODE": "realtime", "WARMUP_S": "0", "MEASURE_S": "1", "REPEATS": "1",
        "MAX_LOAD": "100000", "PROC_STAT": str(tmp_path / "stat"), "CLK_TCK": "100", "WINDOW_WAIT_S": "5",
    } | overrides
    return subprocess.run(["bash", str(DRIVER)], env=env, capture_output=True, text=True)
