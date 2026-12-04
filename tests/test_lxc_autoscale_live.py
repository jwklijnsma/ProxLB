"""
Unit tests for the live LXC autoscale (check every few seconds on /cluster/resources).
"""

__license__ = "GPL-3.0"


import io
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from proxlb.models.lxc_autoscale import MB, AutoscaleState, LxcAutoscale
from proxlb.models.lxc_autoscale_live import LiveAutoscale
from proxlb.utils.config_parser import Config
from .test_lxc_autoscale import NOW, _config, _ct, _nodes

GB = 1024 * MB


def test_scale_down_uses_the_long_window() -> None:
    guest = _ct("ct1", 101, cores=4, cpu_percent=5, memory_mb=1024, used_mb=500)
    guests = {guest.name: guest}
    # short window idle, but the long window was busy: keep the cores
    actions = LxcAutoscale.plan(_config(), guests, _nodes(), AutoscaleState(), NOW, cpu_down={101: 0.5})
    assert [a.resource for a in actions] == []
    # not enough history yet: never scale down
    actions = LxcAutoscale.plan(_config(), guests, _nodes(), AutoscaleState(), NOW, cpu_down={101: None})
    assert actions == []
    # long window idle too: right-size from the long window (0.4 cores -> 1)
    actions = LxcAutoscale.plan(_config(), guests, _nodes(), AutoscaleState(), NOW, cpu_down={101: 0.1})
    assert [(a.resource, a.old, a.new) for a in actions] == [("cores", 4, 1)]


def test_scale_up_ignores_the_long_window() -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=95, memory_mb=1024, used_mb=500)
    actions = LxcAutoscale.plan(_config(), {guest.name: guest}, _nodes(), AutoscaleState(), NOW, cpu_down={101: 0.05})
    assert [(a.resource, a.old, a.new) for a in actions] == [("cores", 1, 2)]


class Clock:
    def __init__(self, start: float) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def _resources(cpu: float, cores: int = 4, mem_used_mb: int = 400, mem_mb: int = 1024) -> list[dict[str, Any]]:
    return [
        {"type": "node", "node": "node1", "status": "online", "cpu": 0.1, "maxcpu": 16,
         "mem": 16 * GB, "maxmem": 64 * GB, "disk": 0, "maxdisk": 100 * GB},
        {"type": "lxc", "vmid": 101, "name": "ct1", "node": "node1", "status": "running", "tags": "web;plb_autoscale",
         "cpu": cpu, "maxcpu": cores, "mem": mem_used_mb * MB, "maxmem": mem_mb * MB, "disk": 1 * GB, "maxdisk": 8 * GB},
        {"type": "lxc", "vmid": 102, "name": "stopped", "node": "node1", "status": "stopped", "tags": "plb_autoscale",
         "cpu": 0, "maxcpu": 1, "mem": 0, "maxmem": 512 * MB, "disk": 0, "maxdisk": 8 * GB},
        {"type": "qemu", "vmid": 200, "name": "vm", "node": "node1", "status": "running",
         "cpu": 1, "maxcpu": 2, "mem": 1, "maxmem": 2, "disk": 0, "maxdisk": 1},
    ]


def _live(tmp_path: Path, resources: list[dict[str, Any]], hour_cpu: float | None, clock: Clock,
          **cfg: Any) -> tuple[LiveAutoscale, MagicMock]:
    config = Config.model_validate({
        "proxmox_api": {"hosts": ["pve1"], "user": "root@pam", "pass": "x"},
        "lxc_autoscale": dict({"enable": True, "dry_run": False, "interval": 1, "lxc_containers": [],
                               "state_file": str(tmp_path / "state.json"),
                               "cooldown_down": 0, "min_uptime_down": 0, "down_step_percent": 100}, **cfg),
    })
    api = MagicMock()
    api.cluster.resources.get.return_value = resources
    rrd = [] if hour_cpu is None else [{"cpu": hour_cpu}, {"cpu": hour_cpu}]
    api.nodes.return_value.lxc.return_value.rrddata.get.return_value = rrd
    return LiveAutoscale(api, config, clock=clock), api


def test_live_check_uses_one_api_call_and_hour_seed(tmp_path: Path) -> None:
    clock = Clock(NOW)
    live, api = _live(tmp_path, _resources(cpu=0.0), hour_cpu=0.02, clock=clock)
    report = live.check()
    # only the tagged, running container; one resources call; one RRD seed call
    assert [c["vmid"] for c in report["containers"]] == [101]
    assert api.cluster.resources.get.call_count == 1
    # one RRD call for the CPU seed, two for the peaks (memory week, CPU day)
    assert api.nodes.return_value.lxc.return_value.rrddata.get.call_count == 3
    # hour average 2% < 20%: right-sized right away from the seed (0.08 cores -> 1)
    assert [(a["resource"], a["old"], a["new"], a["applied"]) for a in report["actions"]] == [("cores", 4, 1, True)]
    api.nodes.return_value.lxc.return_value.config.put.assert_called_once_with(cores=1)
    # next check: same container in cooldown, no second seed call
    clock.now += 1
    assert live.check()["actions"] == []
    assert api.nodes.return_value.lxc.return_value.rrddata.get.call_count == 3  # seed and peaks are cached


def test_live_without_history_never_scales_down(tmp_path: Path) -> None:
    clock = Clock(NOW)
    live, api = _live(tmp_path, _resources(cpu=0.0), hour_cpu=None, clock=clock)
    assert live.check()["actions"] == []
    api.nodes.return_value.lxc.return_value.config.put.assert_not_called()


def test_live_scales_up_on_the_short_window(tmp_path: Path) -> None:
    clock = Clock(NOW)
    live, api = _live(tmp_path, _resources(cpu=0.3, cores=1), hour_cpu=0.3, clock=clock, cpu_window=20)
    for _ in range(4):  # 30% busy: nothing to do
        assert live.check()["actions"] == []
        clock.now += 1
    api.cluster.resources.get.return_value = _resources(cpu=1.0, cores=1)
    actions: list[dict[str, Any]] = []
    for _ in range(20):  # busy: scales up once the 20 s average passes 80%
        actions = live.check()["actions"]
        if actions:
            break
        clock.now += 1
    assert [(a["resource"], a["old"], a["new"]) for a in actions] == [("cores", 1, 2)]
    assert clock.now - NOW < 25


def test_live_scale_down_waits_for_the_long_window(tmp_path: Path) -> None:
    clock = Clock(NOW)
    # busy hour average: the seed blocks scale-down until the long window is full
    live, api = _live(tmp_path, _resources(cpu=0.0), hour_cpu=0.5, clock=clock, cpu_window_down=100)
    for _ in range(80):
        assert live.check()["actions"] == []
        clock.now += 1
    actions: list[dict[str, Any]] = []
    for _ in range(30):
        actions = live.check()["actions"]
        if actions:
            break
        clock.now += 1
    # the history (50% of 4 cores = 2 cores peak) keeps 3 cores (1.25x)
    assert [(a["resource"], a["old"], a["new"]) for a in actions] == [("cores", 4, 3)]


def test_live_loop_prints_one_json_line_per_check(tmp_path: Path) -> None:
    clock = Clock(NOW)
    live, _ = _live(tmp_path, _resources(cpu=0.3), hour_cpu=0.3, clock=clock)
    out = io.StringIO()
    live.loop(1, out=out, max_checks=2)
    lines = out.getvalue().splitlines()
    assert len(lines) == 2
    data = json.loads(lines[0])
    assert data["t"] == int(NOW)
    assert data["autoscale"]["enabled"] is True
    assert lines[0].startswith('{"autoscale"')


def test_live_check_failure_keeps_running(tmp_path: Path) -> None:
    clock = Clock(NOW)
    live, api = _live(tmp_path, _resources(cpu=0.3), hour_cpu=0.3, clock=clock)
    api.cluster.resources.get.side_effect = [RuntimeError("API down"), _resources(cpu=0.3)]
    out = io.StringIO()
    live.loop(1, out=out, max_checks=2)
    assert len(out.getvalue().splitlines()) == 1
