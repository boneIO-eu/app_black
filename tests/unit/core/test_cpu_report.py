"""What uses the CPU: processes named by the service they belong to."""

from __future__ import annotations

import psutil
import pytest

from boneio.core import containers
from boneio.core.system import cpu_report
from boneio.core.system.cpu_report import (
    CpuSampler,
    CpuSnapshot,
    ProcessUsage,
    label_from_cgroup,
    looks_like_interrupts,
    top_labels,
)

DOCKER_ID = "a" * 64


@pytest.fixture(autouse=True)
def _no_container_names(monkeypatch):
    """Never ask the real helper; a cached map would leak between tests."""
    monkeypatch.setattr(cpu_report, "_container_cache", (0.0, {}))
    monkeypatch.setattr(
        containers, "containers", lambda timeout=30: containers.Result(1, "", "denied", True)
    )


@pytest.mark.parametrize(
    "text,name,expected",
    [
        ("0::/system.slice/mosquitto.service\n", "mosquitto", "mosquitto.service"),
        (f"0::/system.slice/docker-{DOCKER_ID}.scope\n", "node", "docker:" + "a" * 12),
        ("0::/user.slice/user-1000.slice/session-3.scope\n", "bash", "bash"),
        ("0::/\n", "ksoftirqd/0", "ksoftirqd/0"),
        ("0::/init.scope\n", "systemd", "systemd"),
    ],
)
def test_label_from_cgroup(text, name, expected):
    assert label_from_cgroup(text, name) == expected


def test_top_labels_sums_processes_of_one_service():
    snap = CpuSnapshot(
        0.0,
        {},
        [
            ProcessUsage(1, "node", "nodered.service", 40.0),
            ProcessUsage(2, "node", "nodered.service", 20.0),
            ProcessUsage(3, "python3", "boneio.service", 30.0),
        ],
    )
    assert top_labels(snap, 2) == [("nodered.service", 60.0), ("boneio.service", 30.0)]


def test_interrupts_when_softirq_dominates():
    snap = CpuSnapshot(
        0.0, {"user": 5, "system": 5, "iowait": 0, "irq": 10, "softirq": 70, "idle": 10}, []
    )
    assert looks_like_interrupts(snap)


def test_interrupts_when_kernel_irq_thread_on_top():
    snap = CpuSnapshot(
        0.0,
        {"user": 10, "system": 80, "iowait": 0, "irq": 0, "softirq": 0, "idle": 10},
        [ProcessUsage(9, "irq/45-gpio", "irq/45-gpio", 75.0)],
    )
    assert looks_like_interrupts(snap)


def test_not_interrupts_for_a_busy_program():
    snap = CpuSnapshot(
        0.0,
        {"user": 90, "system": 5, "iowait": 0, "irq": 0, "softirq": 1, "idle": 4},
        [ProcessUsage(1, "node", "nodered.service", 90.0)],
    )
    assert not looks_like_interrupts(snap)


def test_first_sample_is_only_a_baseline():
    assert CpuSampler().sample() is None


def test_measure_returns_a_breakdown_that_adds_up():
    snap = CpuSampler().measure(0.2)
    assert set(snap.breakdown) == {"user", "system", "iowait", "irq", "softirq", "idle"}
    assert 99.0 <= sum(snap.breakdown.values()) <= 101.0


class _FakeProcess:
    def __init__(self, pid, name, percent=None, error=None):
        self.pid = pid
        self.info = {"name": name}
        self._percent = percent
        self._error = error

    def cpu_percent(self, interval=None):
        if self._error:
            raise self._error
        return self._percent


def test_a_process_that_vanishes_is_skipped(monkeypatch):
    healthy = _FakeProcess(1, "node", 50.0)
    gone = _FakeProcess(2, "ghost", error=psutil.NoSuchProcess(2))
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: iter([healthy, gone]))
    monkeypatch.setattr(cpu_report, "_read_cgroup", lambda pid: "0::/\n")
    sampler = CpuSampler()
    sampler.sample()
    snap = sampler.sample()
    assert [p.name for p in snap.processes] == ["node"]


def test_container_label_falls_back_when_docker_cannot_be_asked(monkeypatch):
    proc = _FakeProcess(7, "node", 80.0)
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: iter([proc]))
    monkeypatch.setattr(
        cpu_report, "_read_cgroup", lambda pid: f"0::/system.slice/docker-{DOCKER_ID}.scope\n"
    )
    sampler = CpuSampler()
    sampler.sample()
    snap = sampler.sample()
    assert snap.processes[0].label == "docker:" + "a" * 12


def test_container_label_uses_the_container_name(monkeypatch):
    proc = _FakeProcess(7, "node", 80.0)
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: iter([proc]))
    monkeypatch.setattr(
        cpu_report, "_read_cgroup", lambda pid: f"0::/system.slice/docker-{DOCKER_ID}.scope\n"
    )
    listing = '{"ID":"aaaaaaaaaaaa","Names":"nodered"}\n{"ID":"bbbbbbbbbbbb","Names":"caddy"}\n'
    monkeypatch.setattr(
        containers, "containers", lambda timeout=30: containers.Result(0, listing, "", True)
    )
    sampler = CpuSampler()
    sampler.sample()
    snap = sampler.sample()
    assert snap.processes[0].label == "nodered"


def test_the_scan_does_not_blame_the_process_that_runs_it(monkeypatch):
    """The panel measures from inside boneIO; its own scan is not boneIO's load.

    On a BeagleBone a scan is ~300 ms, which over a one-second measurement made
    an idle boneIO look like it used a quarter of the processor. Clocks and the
    process list are made up: a real measurement depends on the machine's load.
    """
    import os

    clock = {"wall": 1000.0, "cpu": 0.0}

    class Own:
        pid = os.getpid()
        info = {"name": "python"}

        def cpu_percent(self, _interval):
            clock["cpu"] += 0.3  # the scan itself, on this thread
            return 31.0  # what psutil saw: the scan plus 1 % of real work

    own = Own()
    monkeypatch.setattr(cpu_report.psutil, "process_iter", lambda _attrs: iter([own]))
    monkeypatch.setattr(cpu_report.time, "thread_time", lambda: clock["cpu"])
    monkeypatch.setattr(cpu_report.time, "monotonic", lambda: clock["wall"])
    monkeypatch.setattr(cpu_report, "_read_cgroup", lambda _pid: "")
    sampler = CpuSampler()
    assert sampler.sample() is None
    clock["wall"] += 1.0
    snap = sampler.sample()
    assert snap is not None
    assert [p.percent for p in snap.processes] == [1.0]


def test_a_stale_baseline_is_replaced_not_reported(monkeypatch):
    """Hours since the last scan would average a runaway process down to nothing."""
    clock = [1000.0]
    monkeypatch.setattr(cpu_report.time, "monotonic", lambda: clock[0])
    sampler = CpuSampler()
    assert sampler.sample() is None
    clock[0] += 200
    assert sampler.sample(max_age=120) is None
    clock[0] += 10
    assert sampler.sample(max_age=120) is not None


def test_an_idle_controller_does_not_suspect_interrupts():
    snap = CpuSnapshot(
        0.0,
        {"user": 2, "system": 1, "iowait": 0, "irq": 0, "softirq": 0, "idle": 97},
        [ProcessUsage(9, "ksoftirqd/0", "ksoftirqd/0", 0.3)],
    )
    assert not looks_like_interrupts(snap)
