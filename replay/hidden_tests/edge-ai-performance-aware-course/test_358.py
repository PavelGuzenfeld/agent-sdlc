import importlib.util
import io
import subprocess
import sys
import time
from pathlib import Path

import pytest

LESSON = Path.cwd() / "ai-cpp-l24"
BYTES_PER_FRAME = {"P1": 100, "P2": 10, "P3": 0}
MODEL_COST_S = 0.01


def _load_arm():
    spec = importlib.util.spec_from_file_location("arm_a", LESSON / "arms" / "a" / "arm_a.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["arm_a"] = module
    spec.loader.exec_module(module)
    return module


class FakeClock:
    now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeCapture:
    def grab(self):
        return True

    def retrieve(self):
        return bytes(48)

    def rewind(self):
        pass


@pytest.mark.parametrize("mode", ["realtime", "capacity"])
def test_arm_a_bytes_per_frame_is_per_source_frame_not_per_pipeline_frame(tmp_path, mode):
    arm_a, clock = _load_arm(), FakeClock()

    def build_pipeline(name, counter):
        def run(frame):
            counter.total += BYTES_PER_FRAME[name]
            clock.sleep(MODEL_COST_S)
            time.sleep(0.002)

        return run

    out, out_dir, log = io.StringIO(), tmp_path / "out", tmp_path / "arm.log"
    out_dir.mkdir()
    backend = arm_a.Backend(lambda path: FakeCapture(), build_pipeline, clock, clock.sleep)
    assert arm_a.main([mode, "clip.mp4", "0", "1", str(out_dir)], backend, out) == 0
    log.write_text(f"@@ arm=a mode={mode} repeat=1 measured_s=1.00\n{out.getvalue()}cpu_cores=1.00\n")
    table = subprocess.run([sys.executable, str(LESSON / "arm_table.py"), str(log)], capture_output=True, text=True)
    assert table.returncode == 0, table.stderr
    rows = [[cell.strip() for cell in line.split("|")] for line in table.stdout.splitlines() if line.startswith("|")]
    column = next(row for row in rows if "Bytes/frame" in row).index("Bytes/frame")
    all_pipelines = next(row for row in rows if row[1:3] == ["a", "all"])
    assert all_pipelines[column].split()[0] == str(sum(BYTES_PER_FRAME.values()))
