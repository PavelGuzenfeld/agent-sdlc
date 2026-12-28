import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


class FakeTensor:
    def __init__(self, device, copies):
        self.device, self.copies = device, copies

    def _record(self, source, target):
        self.copies.append(f"{source}->{target}")

    def __add__(self, other):
        return FakeTensor(self.device, self.copies)

    def to(self, device, **_):
        self._record(self.device, "gpu")
        return FakeTensor("gpu", self.copies)

    def cuda(self, *_, **__):
        return self.to("gpu")

    def cpu(self):
        self._record(self.device, "cpu")
        return FakeTensor("cpu", self.copies)

    def copy_(self, source, **_):
        self._record(source.device, self.device)
        return self


class FakeEvent:
    def __init__(self, **_):
        pass

    def record(self):
        pass

    def elapsed_time(self, end):
        return 1.0


def _fake_torch(copies):
    def allocate(*_, device=None, **__):
        return FakeTensor("gpu" if device else "cpu", copies)

    cuda = SimpleNamespace(
        is_available=lambda: True, get_device_name=lambda *_: "fake", synchronize=lambda *_: None, Event=FakeEvent,
    )
    return SimpleNamespace(cuda=cuda, device=str, float32="float32", randn=allocate, empty=allocate, zeros=allocate)


@pytest.mark.parametrize("script, benchmark", [
    ("ai-cpp-l7/benchmark_cuda_ipc.py", "benchmark_transfer_overhead"),
    ("course/jetson/jetson-benchmarks.py", "benchmark_data_sharing"),
])
def test_no_round_trip_row_copies_from_device_to_device(monkeypatch, capsys, script, benchmark):
    copies = []
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(copies))
    spec = importlib.util.spec_from_file_location("benchmark_under_test", Path.cwd() / script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    getattr(module, benchmark)()
    assert "Pageable" in capsys.readouterr().out
    assert {"gpu->cpu", "cpu->gpu"} <= set(copies)
    assert "gpu->gpu" not in copies
