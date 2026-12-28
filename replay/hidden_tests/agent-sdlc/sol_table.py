import subprocess
import sys
from pathlib import Path

from gate_repo import CHECKOUT

ROW = "{{value: {}, unit: {}, method: unit_bench, date: 2026-09-16}}"
MODEL = """# Machine model

```yaml
config: {{chip: test, clocks: locked}}
memory:
  dram: {{shared: true}}
units:
{units}fabric:
  knee: {knee}
  theoretical: {{value: 1.0e11, unit: B/s, method: datasheet, measured: false}}
```
"""
GB = 1.0e9


def derive_table(tmp_path: Path, rates: dict[str, float], edges: list[tuple[str, str]] = []) -> dict[str, tuple[float, str]]:
    """Each node moves 1 GB on a fabric whose knee is 1 GB/s. Returns (SOL in ms, winning row)."""
    perf = tmp_path / "perf"
    perf.mkdir()
    latency = ROW.format("0.0", "s")
    units = "".join(
        f"  {node}:\n    sustained_bytes: {ROW.format(rate, 'B/s')}\n"
        f"    dispatch_latency: {latency}\n    completion_latency: {latency}\n"
        for node, rate in rates.items()
    )
    (perf / "machine_model.md").write_text(MODEL.format(units=units, knee=ROW.format(GB, "B/s")))
    (perf / "dataflow.yaml").write_text(
        "target: test\nnodes:\n"
        + "".join(f"  - {{id: {node}, unit: {node}, memory: dram, bytes: {GB}}}\n" for node in rates)
        + ("edges:\n" if edges else "")
        + "".join(f"  - {{from: {src}, to: {dst}}}\n" for src, dst in edges)
    )
    run = subprocess.run(
        [sys.executable, str(CHECKOUT / "skills/sol-budget/scripts/sol.py"), "--perf", str(perf)],
        capture_output=True, text=True,
    )
    assert run.returncode == 0, run.stderr
    rows = [[cell.strip() for cell in line.split("|")[1:-1]] for line in (perf / "sol_table.md").read_text().splitlines()
            if line.startswith("| ")]
    return {row[0]: (float(row[6]), row[7]) for row in rows if row[0] in rates}
