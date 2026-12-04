"""
Unit tests for the OOM guard of the LXC autoscaling: OOM kills in the node
journals tag the container <tag>_no_ram_down and grow its memory.
"""

__license__ = "GPL-3.0"


from pathlib import Path
from typing import Any, Iterator
from unittest.mock import MagicMock

import pytest

from proxlb.models.lxc_autoscale import MB, AutoscaleState, LxcAutoscale
from proxlb.utils.config_parser import Config
from .test_lxc_autoscale import _ct, _nodes

NOW = 2_000_000.0


def _kill(vmid: int, task: str = "python3", pid: int = 1234) -> str:
    return (f"Dec 04 23:50:12 node1 kernel: oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=ns,"
            f"mems_allowed=0,oom_memcg=/lxc/{vmid}/ns,task_memcg=/lxc/{vmid}/ns/system.slice/app.service,"
            f"task={task},pid={pid},uid=100000")


@pytest.fixture(autouse=True)
def _reset_guard() -> Iterator[None]:
    LxcAutoscale._oom_checked = 0.0
    LxcAutoscale._oom_warned = False
    LxcAutoscale.last_state = AutoscaleState()
    yield


def _config(tmp_path: Path, **kwargs: Any) -> Config:
    autoscale: dict[str, Any] = {"enable": True, "dry_run": False, "lxc_containers": [101],
                                 "state_file": str(tmp_path / "state.json")}
    autoscale.update(kwargs)
    return Config.model_validate({"proxmox_api": {"hosts": ["pve1"], "user": "root@pam", "pass": "x"},
                                  "lxc_autoscale": autoscale})


def _api(journal: list[str]) -> MagicMock:
    api = MagicMock()
    api.nodes.return_value.journal.get.return_value = journal
    return api


def test_scan_counts_kills_per_container_and_skips_duplicates() -> None:
    state = AutoscaleState()
    api = _api([_kill(101, "python3", 1), _kill(101, "systemd", 2), _kill(202, "java"), "Dec 04 kernel: other line"])
    kills = LxcAutoscale.scan_oom(api, _nodes(), state, NOW, lookback=600)
    assert kills == {101: (2, "systemd"), 202: (1, "java")}
    api.nodes.return_value.journal.get.assert_called_once_with(since=int(NOW) - 600 - 10, until=int(NOW))
    assert state.oom_since == {"node1": int(NOW)}
    # the overlap reads the same lines again: they are not counted twice
    assert LxcAutoscale.scan_oom(api, _nodes(), state, NOW + 30, lookback=600) == {}
    assert api.nodes.return_value.journal.get.call_args.kwargs["since"] == int(NOW) - 10


def test_scan_without_permission_warns_and_keeps_position() -> None:
    state = AutoscaleState()
    api = MagicMock()
    api.nodes.return_value.journal.get.side_effect = RuntimeError("403 Forbidden: Permission check failed")
    assert LxcAutoscale.scan_oom(api, _nodes(), state, NOW, lookback=600) == {}
    assert state.oom_since == {}
    assert LxcAutoscale._oom_warned


def test_oom_tags_container_and_grows_memory(tmp_path: Path) -> None:
    config = _config(tmp_path)
    guest = _ct("ct1", 101, cores=1, cpu_percent=5, memory_mb=512, used_mb=100, tags=["web"])
    api = _api([_kill(101, "python3")])
    actions = LxcAutoscale.run(api, {guest.name: guest}, _nodes(), config)
    # tag added in Proxmox (existing tags kept) and in memory
    api.nodes.return_value.lxc.return_value.config.put.assert_any_call(tags="web;plb_autoscale_no_ram_down")
    assert "plb_autoscale_no_ram_down" in guest.tags
    # memory +50% right away, the low usage does not shrink it
    assert [(a.resource, a.old, a.new, a.applied) for a in actions] == [("memory", 512, 768, True)]
    assert "OOM kill (python3)" in actions[0].reason
    api.nodes.return_value.lxc.return_value.config.put.assert_any_call(memory=768)
    state = LxcAutoscale.load_state(config.lxc_autoscale.state_file)
    assert state.oom["101"]["n"] == 1
    assert state.oom["101"]["task"] == "python3"
    # the report carries it for the GUI
    report = LxcAutoscale.build_report(config, {guest.name: guest}, actions)
    assert report["containers"][0]["oom"]["n"] == 1
    assert "ram_down" in report["containers"][0]["holds"]


def test_tagged_container_is_never_scaled_down_again(tmp_path: Path) -> None:
    config = _config(tmp_path)
    guest = _ct("ct1", 101, cores=1, cpu_percent=5, memory_mb=4096, used_mb=100, tags=[])
    api = _api([_kill(101)])
    actions = LxcAutoscale.run(api, {guest.name: guest}, _nodes(), config, dry_run=True)
    # dry-run: no API changes, but the plan already respects the hold (no 4096 -> 512)
    api.nodes.return_value.lxc.return_value.config.put.assert_not_called()
    assert [(a.resource, a.new) for a in actions] == [("memory", 6144)]
    LxcAutoscale._oom_checked = 0.0
    api.nodes.return_value.journal.get.return_value = []
    guest.tags = ["plb_autoscale_no_ram_down"]
    assert LxcAutoscale.run(api, {guest.name: guest}, _nodes(), config, dry_run=True) == []


def test_growth_respects_limits_holds_and_gap(tmp_path: Path) -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=5, memory_mb=1024, used_mb=900, tags=[])
    # max_memory caps the growth
    actions = LxcAutoscale.run(_api([_kill(101)]), {guest.name: guest}, _nodes(),
                               _config(tmp_path, defaults={"max_memory": 1280}), dry_run=True)
    assert [(a.old, a.new) for a in actions] == [(1024, 1280)]
    # ram_up hold: only the tag
    LxcAutoscale._oom_checked = 0.0
    guest2 = _ct("ct2", 101, cores=1, cpu_percent=5, memory_mb=1024, used_mb=900, tags=["plb_autoscale_no_ram_up"])
    api = _api([_kill(101, pid=7)])
    assert LxcAutoscale.run(api, {guest2.name: guest2}, _nodes(), _config(tmp_path / "b")) == []
    api.nodes.return_value.lxc.return_value.config.put.assert_called_once_with(
        tags="plb_autoscale_no_ram_up;plb_autoscale_no_ram_down")
    # oom_grow_percent 0: only the tag
    LxcAutoscale._oom_checked = 0.0
    guest3 = _ct("ct3", 101, cores=1, cpu_percent=50, memory_mb=1024, used_mb=500, tags=[])
    assert LxcAutoscale.run(_api([_kill(101, pid=8)]), {guest3.name: guest3}, _nodes(),
                            _config(tmp_path / "c", oom_grow_percent=0), dry_run=True) == []
    # a second kill within 2 minutes does not grow again
    state = AutoscaleState(oom={"101": {"t": NOW, "n": 1, "task": "x", "g": NOW - 30}})
    acts = LxcAutoscale.handle_oom(MagicMock(), _config(tmp_path).lxc_autoscale, {guest3.name: guest3}, _nodes(),
                                   state, {101: (1, "x")}, NOW, dry_run=True)
    assert acts == []
    assert state.oom["101"]["n"] == 2


def test_host_memory_limits_the_growth(tmp_path: Path) -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=5, memory_mb=4096, used_mb=4000, tags=[])
    nodes = _nodes(memory_gb=64, used_gb=57)  # 10% reserve: ~0.6 GB free
    actions = LxcAutoscale.run(_api([_kill(101)]), {guest.name: guest}, nodes, _config(tmp_path), dry_run=True)
    assert len(actions) == 1
    assert actions[0].new - actions[0].old <= 0.7 * 1024


def test_kills_outside_scope_are_ignored(tmp_path: Path) -> None:
    guest = _ct("ct1", 999, cores=1, cpu_percent=5, memory_mb=512, used_mb=100, tags=[])
    api = _api([_kill(999)])
    assert LxcAutoscale.run(api, {guest.name: guest}, _nodes(), _config(tmp_path)) == []
    api.nodes.return_value.lxc.return_value.config.put.assert_not_called()


def test_guard_runs_only_every_check_interval(tmp_path: Path) -> None:
    config = _config(tmp_path, oom_check_interval=30)
    guest = _ct("ct1", 101, cores=1, cpu_percent=50, memory_mb=1024, used_mb=500, tags=[])
    api = _api([])
    LxcAutoscale.run(api, {guest.name: guest}, _nodes(), config)
    LxcAutoscale.run(api, {guest.name: guest}, _nodes(), config)
    assert api.nodes.return_value.journal.get.call_count == 1
    off = _config(tmp_path / "off", oom_guard=False)
    LxcAutoscale._oom_checked = 0.0
    api2 = _api([])
    LxcAutoscale.run(api2, {guest.name: guest}, _nodes(), off)
    api2.nodes.return_value.journal.get.assert_not_called()


def test_memory_mb_helper_consistent() -> None:
    assert MB == 1024 * 1024


def test_dry_run_does_not_consume_kills(tmp_path: Path) -> None:
    config = _config(tmp_path)
    guest = _ct("ct1", 101, cores=1, cpu_percent=50, memory_mb=512, used_mb=300, tags=[])
    api = _api([_kill(101, "python3")])
    preview = LxcAutoscale.run(api, {guest.name: guest}, _nodes(), config, dry_run=True)
    assert [(a.resource, a.applied) for a in preview] == [("memory", False)]
    api.nodes.return_value.lxc.return_value.config.put.assert_not_called()
    state = LxcAutoscale.load_state(config.lxc_autoscale.state_file)
    assert state.oom == {} and state.oom_since == {}
    # the next real run still sees the kill and acts on it
    LxcAutoscale._oom_checked = 0.0
    guest.tags = []
    actions = LxcAutoscale.run(api, {guest.name: guest}, _nodes(), config)
    assert [(a.resource, a.old, a.new, a.applied) for a in actions] == [("memory", 512, 768, True)]
    api.nodes.return_value.lxc.return_value.config.put.assert_any_call(tags="plb_autoscale_no_ram_down")
