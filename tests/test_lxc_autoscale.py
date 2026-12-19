"""
Unit tests for the vertical LXC autoscaling.
"""

__license__ = "GPL-3.0"


from pathlib import Path
from typing import Any

from proxlb.models.lxc_autoscale import MB, AutoscaleState, LxcAutoscale, ScaleAction
from proxlb.utils.config_parser import Config
from proxlb.utils.proxlb_data import ProxLbData
from .utils import create_guest, create_node

NOW = 1_000_000.0
GB = 1024 * MB


def _ct(name: str, vmid: int, cores: int, cpu_percent: float, memory_mb: int, used_mb: float, tags: list[str] | None = None) -> ProxLbData.Guest:
    guest = create_guest(name, "node1", "node1")
    guest.id = vmid
    guest.type = Config.GuestType.Ct
    guest.tags = tags or []
    guest.cpu.total = cores
    guest.cpu.used = cpu_percent / 100
    guest.memory.total = memory_mb * MB
    guest.memory.used = used_mb * MB
    return guest


def _nodes(cores: int = 16, memory_gb: int = 64, used_gb: float = 16) -> dict[str, ProxLbData.Node]:
    node = create_node("node1")
    node.cpu.total = cores
    node.memory.total = memory_gb * GB
    node.memory.used = int(used_gb * GB)
    return {"node1": node}


def _config(**kwargs: Any) -> Config.LxcAutoscale:
    # the usage rules on their own: no scale-down cooldown/uptime wait, no step limit
    values: dict[str, Any] = {"enable": True, "dry_run": False, "lxc_containers": [101],
                              "cooldown_down": 0, "min_uptime_down": 0, "down_step_percent": 100}
    values.update(kwargs)
    return Config.LxcAutoscale.model_validate(values)


def _plan(config: Config.LxcAutoscale, *guests: ProxLbData.Guest, nodes: dict[str, ProxLbData.Node] | None = None,
          state: AutoscaleState | None = None) -> list[tuple[str, str, int, int]]:
    actions = LxcAutoscale.plan(config, {g.name: g for g in guests}, nodes or _nodes(), state or AutoscaleState(), NOW)
    return [(a.guest, a.resource, a.old, a.new) for a in actions]


def test_not_in_scope_is_untouched() -> None:
    guest = _ct("ct1", 999, cores=1, cpu_percent=99, memory_mb=512, used_mb=500)
    assert _plan(_config(), guest) == []


def test_vms_are_never_scaled() -> None:
    guest = _ct("vm1", 101, cores=1, cpu_percent=99, memory_mb=512, used_mb=500)
    guest.type = Config.GuestType.Vm
    assert _plan(_config(), guest) == []


def test_cpu_scale_up_within_increments() -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=95, memory_mb=1024, used_mb=500)
    assert _plan(_config(), guest) == [("ct1", "cores", 1, 2)]
    guest = _ct("ct1", 101, cores=2, cpu_percent=100, memory_mb=1024, used_mb=500)
    # needed: ceil(2*100/50)-2 = 2 (core_max_increment 2)
    assert _plan(_config(), guest) == [("ct1", "cores", 2, 4)]


def test_cpu_capped_by_max_cores_and_host_reservation() -> None:
    guest = _ct("ct1", 101, cores=4, cpu_percent=100, memory_mb=1024, used_mb=500)
    assert _plan(_config(), guest) == []  # max_cores 4
    guest = _ct("ct1", 101, cores=3, cpu_percent=100, memory_mb=1024, used_mb=500)
    # host 4 cores, 10% reserve -> 3 usable cores
    assert _plan(_config(), guest, nodes=_nodes(cores=4)) == []


def test_cpu_scale_down_only_when_safe() -> None:
    guest = _ct("ct1", 101, cores=4, cpu_percent=10, memory_mb=1024, used_mb=500)
    # 0.4 cores in use -> ceil(0.4*100/50) = 1 core, in one step
    assert _plan(_config(), guest) == [("ct1", "cores", 4, 1)]
    guest = _ct("ct1", 101, cores=4, cpu_percent=15, memory_mb=1024, used_mb=500)
    # 0.6 cores in use -> ceil(1.2) = 2 cores
    assert _plan(_config(), guest) == [("ct1", "cores", 4, 2)]
    guest = _ct("ct1", 101, cores=1, cpu_percent=5, memory_mb=1024, used_mb=500)
    assert _plan(_config(), guest) == []  # min_cores
    config = _config(defaults={"scale_down": False})
    guest = _ct("ct1", 101, cores=4, cpu_percent=10, memory_mb=1024, used_mb=500)
    assert _plan(config, guest) == []


def test_cores_above_max_cores_are_right_sized_in_one_step() -> None:
    # idle container with 12 cores and max_cores 4 -> straight to min_cores
    guest = _ct("ct1", 101, cores=12, cpu_percent=0, memory_mb=1024, used_mb=500)
    assert _plan(_config(), guest) == [("ct1", "cores", 12, 1)]
    # busy container above max_cores is clamped to max_cores
    guest = _ct("ct1", 101, cores=12, cpu_percent=90, memory_mb=1024, used_mb=500)
    assert _plan(_config(), guest) == [("ct1", "cores", 12, 4)]
    # also without scale_down: max_cores is a hard limit
    guest = _ct("ct1", 101, cores=12, cpu_percent=0, memory_mb=1024, used_mb=500)
    assert _plan(_config(defaults={"scale_down": False}), guest) == [("ct1", "cores", 12, 4)]


def test_cores_below_min_cores_are_raised() -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=5, memory_mb=1024, used_mb=500)
    assert _plan(_config(defaults={"min_cores": 2}), guest) == [("ct1", "cores", 1, 2)]


def test_memory_above_max_memory_is_clamped() -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=50, memory_mb=4096, used_mb=1500)
    assert _plan(_config(defaults={"max_memory": 2048}), guest) == [("ct1", "memory", 4096, 2048)]


def test_memory_scale_up_to_target() -> None:
    guest = _ct("ct1", 101, cores=2, cpu_percent=50, memory_mb=1024, used_mb=950)
    # wanted: ceil(950*100/50) - 1024 = 876 MB
    assert _plan(_config(), guest) == [("ct1", "memory", 1024, 1900)]


def test_memory_respects_max_memory_and_host_reservation() -> None:
    guest = _ct("ct1", 101, cores=2, cpu_percent=50, memory_mb=1024, used_mb=950)
    assert _plan(_config(defaults={"max_memory": 1536}), guest) == [("ct1", "memory", 1024, 1536)]
    # host 4 GB, 10% reserved, 3.5 GB used -> only ~102 MB free: below the 256 MB minimum increment
    assert _plan(_config(), guest, nodes=_nodes(memory_gb=4, used_gb=3.5)) == []


def test_memory_scale_down_keeps_headroom_and_minimum() -> None:
    guest = _ct("ct1", 101, cores=2, cpu_percent=50, memory_mb=4096, used_mb=300)
    # floor: max(512, ceil(300*100/50)=600) = 600
    assert _plan(_config(), guest) == [("ct1", "memory", 4096, 600)]
    guest = _ct("ct1", 101, cores=2, cpu_percent=50, memory_mb=600, used_mb=50)
    assert _plan(_config(), guest) == []  # 600 -> 512 is below min_decrease_chunk 128


def test_tier_by_list_and_by_tag_and_ignore() -> None:
    config = _config(
        lxc_containers=[],
        tiers={"db": {"lxc_containers": ["db1"], "max_cores": 8, "core_max_increment": 4}},
        ignore_lxc=[103],
    )
    db = _ct("db1", 102, cores=4, cpu_percent=100, memory_mb=4096, used_mb=2000)
    tagged = _ct("web1", 104, cores=4, cpu_percent=100, memory_mb=4096, used_mb=2000, tags=["plb_autoscale_db"])
    plain_tag = _ct("app1", 105, cores=4, cpu_percent=100, memory_mb=4096, used_mb=2000, tags=["plb_autoscale"])
    ignored = _ct("ign1", 103, cores=1, cpu_percent=100, memory_mb=512, used_mb=500, tags=["plb_autoscale"])
    assert _plan(config, db, tagged, plain_tag, ignored) == [
        ("db1", "cores", 4, 8),
        ("web1", "cores", 4, 8),
    ]  # app1 uses the defaults (max_cores 4), ign1 is ignored


def test_cooldown() -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=95, memory_mb=1024, used_mb=500)
    state = AutoscaleState(last_change={"101": NOW - 60})
    assert _plan(_config(), guest, state=state) == []


class FakeApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int, dict[str, Any]]] = []

    def nodes(self, node: str) -> Any:
        outer = self

        class _Lxc:
            def __init__(self, vmid: int) -> None:
                self.vmid = vmid

            @property
            def config(self) -> Any:
                vmid = self.vmid

                class _Config:
                    @staticmethod
                    def put(**kwargs: Any) -> None:
                        outer.calls.append((node, vmid, kwargs))
                return _Config()

        class _Node:
            @staticmethod
            def lxc(vmid: int) -> _Lxc:
                return _Lxc(vmid)

        return _Node()


def _proxlb_config(tmp_path: Path, **kwargs: Any) -> Config:
    autoscale = _config(state_file=str(tmp_path / "as.json"), **kwargs)
    return Config(proxmox_api=Config.ProxmoxAPI(hosts=[], user=""), lxc_autoscale=autoscale)


def test_run_applies_and_updates_guest(tmp_path: Path) -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=95, memory_mb=1024, used_mb=950)
    api = FakeApi()
    actions = LxcAutoscale.run(api, {"ct1": guest}, _nodes(), _proxlb_config(tmp_path))  # type: ignore[arg-type]
    assert len(actions) == 2
    assert api.calls == [("node1", 101, {"cores": 2}), ("node1", 101, {"memory": 1900})]
    assert guest.cpu.total == 2 and guest.memory.total == 1900 * MB
    assert "101" in LxcAutoscale.load_state(str(tmp_path / "as.json")).last_change


def test_run_dry_run_and_disabled(tmp_path: Path) -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=95, memory_mb=1024, used_mb=950)
    api = FakeApi()
    actions = LxcAutoscale.run(api, {"ct1": guest}, _nodes(), _proxlb_config(tmp_path, dry_run=True))  # type: ignore[arg-type]
    assert len(actions) == 2 and api.calls == [] and guest.cpu.total == 1
    assert not (tmp_path / "as.json").exists()
    assert LxcAutoscale.run(api, {"ct1": guest}, _nodes(), _proxlb_config(tmp_path, enable=False)) == []  # type: ignore[arg-type]


def test_build_report(tmp_path: Path) -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=95, memory_mb=1024, used_mb=950)
    other = _ct("ct2", 999, cores=1, cpu_percent=95, memory_mb=1024, used_mb=950)
    proxlb_config = _proxlb_config(tmp_path)
    actions = LxcAutoscale.run(FakeApi(), {"ct1": guest, "ct2": other}, _nodes(), proxlb_config)  # type: ignore[arg-type]
    report = LxcAutoscale.build_report(proxlb_config, {"ct1": guest, "ct2": other}, actions)
    assert report["enabled"] is True and report["dry_run"] is False
    assert [c["vmid"] for c in report["containers"]] == [101]
    assert report["containers"][0]["cores"] == 2 and report["containers"][0]["max_cores"] == 4
    assert [(a["resource"], a["applied"]) for a in report["actions"]] == [("cores", True), ("memory", True)]
    disabled = _proxlb_config(tmp_path, enable=False)
    assert LxcAutoscale.build_report(disabled, {"ct1": guest}, []) == {"enabled": False, "dry_run": False, "containers": [], "actions": []}


# ---- Disk (rootfs, grow only) ----

def _disk_ct(size_gb: int, used_gb: float, vmid: int = 101) -> ProxLbData.Guest:
    guest = _ct("ct1", vmid, cores=2, cpu_percent=50, memory_mb=1024, used_mb=500)
    guest.disk.total = size_gb * GB
    guest.disk.used = used_gb * GB
    return guest


def test_disk_not_scaled_unless_enabled() -> None:
    assert _plan(_config(), _disk_ct(8, 7.9)) == []


def test_disk_grows_to_target_with_min_increment() -> None:
    config = _config(defaults={"scale_disk": True})
    # 7/8 = 87.5% > 85%: ceil(7*100/70)=10 -> +2 GB
    assert _plan(config, _disk_ct(8, 7)) == [("ct1", "disk", 8, 10)]
    # 8.6/10 = 86%: ceil(8.6*100/70)=13 -> +3 GB
    assert _plan(config, _disk_ct(10, 8.6)) == [("ct1", "disk", 10, 13)]
    # below the threshold: nothing, and never shrunk
    assert _plan(config, _disk_ct(20, 1)) == []


def test_disk_capped_by_max_disk() -> None:
    config = _config(defaults={"scale_disk": True, "max_disk": 12})
    assert _plan(config, _disk_ct(10, 9.5)) == [("ct1", "disk", 10, 12)]
    assert _plan(config, _disk_ct(12, 11.9)) == []
    assert _plan(config, _disk_ct(40, 39)) == []  # larger than max_disk: left alone, never shrunk


def test_disk_tier_overrides_defaults() -> None:
    config = _config(lxc_containers=[], tiers={"big": {"lxc_containers": [101], "scale_disk": True, "max_disk": 100,
                                                       "disk_min_increment": 10}})
    assert _plan(config, _disk_ct(20, 18)) == [("ct1", "disk", 20, 30)]


class FakeDiskApi:
    def __init__(self, rootfs: str = "data:vm-101-disk-0,size=8G", total_gb: int = 100, avail_gb: int = 50) -> None:
        self.rootfs, self.total, self.avail = rootfs, total_gb * GB, avail_gb * GB
        self.resizes: list[tuple[str, int, dict[str, Any]]] = []

    def nodes(self, node: str) -> Any:
        outer = self

        class _Resize:
            def __init__(self, vmid: int) -> None:
                self.vmid = vmid

            def put(self, **kwargs: Any) -> None:
                outer.resizes.append((node, self.vmid, kwargs))

        class _Config:
            @staticmethod
            def get() -> dict[str, Any]:
                return {"rootfs": outer.rootfs}

            @staticmethod
            def put(**kwargs: Any) -> None:
                raise AssertionError(f"unexpected config change {kwargs}")

        class _Lxc:
            def __init__(self, vmid: int) -> None:
                self.config = _Config()
                self.resize = _Resize(vmid)

        class _Status:
            @staticmethod
            def get() -> dict[str, Any]:
                return {"total": outer.total, "avail": outer.avail}

        class _Storage:
            status = _Status()

        class _Node:
            @staticmethod
            def lxc(vmid: int) -> _Lxc:
                return _Lxc(vmid)

            @staticmethod
            def storage(_name: str) -> _Storage:
                return _Storage()

        return _Node()


def test_run_resizes_rootfs(tmp_path: Path) -> None:
    guest = _disk_ct(8, 7)
    api = FakeDiskApi()
    actions = LxcAutoscale.run(api, {"ct1": guest}, _nodes(), _proxlb_config(tmp_path, defaults={"scale_disk": True}))  # type: ignore[arg-type]
    assert [(a.resource, a.applied) for a in actions] == [("disk", True)]
    assert api.resizes == [("node1", 101, {"disk": "rootfs", "size": "10G"})]
    assert guest.disk.total == 10 * GB


def test_run_keeps_storage_reserve(tmp_path: Path) -> None:
    guest = _disk_ct(8, 7)
    api = FakeDiskApi(total_gb=100, avail_gb=11)  # +2 GB leaves 9 GB < 10% of 100 GB
    actions = LxcAutoscale.run(api, {"ct1": guest}, _nodes(), _proxlb_config(tmp_path, defaults={"scale_disk": True}))  # type: ignore[arg-type]
    assert [(a.resource, a.applied) for a in actions] == [("disk", False)]
    assert api.resizes == [] and guest.disk.total == 8 * GB


def test_hold_tags_are_parsed() -> None:
    config = _config()

    def holds(*tags: str) -> set[str]:
        return LxcAutoscale.holds(config, _ct("ct1", 101, 1, 0, 512, 100, list(tags)))

    assert holds() == set()
    assert holds("plb_autoscale_no_down") == {"cpu_down", "ram_down", "disk_down"}
    assert holds("plb_autoscale_no_up") == {"cpu_up", "ram_up", "disk_up"}
    assert holds("plb_autoscale_no_cpu") == {"cpu_up", "cpu_down"}
    assert holds("plb_autoscale_no_ram") == {"ram_up", "ram_down"}
    assert holds("plb_autoscale_no_memory_down") == {"ram_down"}
    assert holds("plb_autoscale_no_cpu_up", "plb_autoscale_no_ram_down") == {"cpu_up", "ram_down"}
    assert holds("plb_autoscale_no_disk") == {"disk_up", "disk_down"}
    assert holds("plb_autoscale_no_bogus", "plb_autoscale_no_cpu_sideways", "other_no_down") == set()


def test_hold_tags_do_not_put_a_container_in_scope() -> None:
    guest = _ct("ct1", 999, cores=1, cpu_percent=99, memory_mb=512, used_mb=500, tags=["plb_autoscale_no_down"])
    assert _plan(_config(), guest) == []


def test_no_down_keeps_cores_and_memory() -> None:
    idle = ["plb_autoscale_no_down"]
    guest = _ct("ct1", 101, cores=4, cpu_percent=1, memory_mb=8192, used_mb=500, tags=idle)
    assert _plan(_config(), guest) == []
    # also no clamp down to max_cores / max_memory
    guest = _ct("ct1", 101, cores=12, cpu_percent=1, memory_mb=8192, used_mb=500, tags=idle)
    assert _plan(_config(defaults={"max_memory": 4096}), guest) == []
    # growing still works
    guest = _ct("ct1", 101, cores=1, cpu_percent=95, memory_mb=1024, used_mb=1000, tags=idle)
    assert [r for _, r, _, _ in _plan(_config(), guest)] == ["cores", "memory"]


def test_no_up_and_single_resource_holds() -> None:
    busy = _ct("ct1", 101, cores=1, cpu_percent=95, memory_mb=1024, used_mb=1000, tags=["plb_autoscale_no_up"])
    assert _plan(_config(), busy) == []
    busy.tags = ["plb_autoscale_no_cpu_up"]
    assert [r for _, r, _, _ in _plan(_config(), busy)] == ["memory"]
    busy.tags = ["plb_autoscale_no_ram"]
    assert [r for _, r, _, _ in _plan(_config(), busy)] == ["cores"]
    idle = _ct("ct1", 101, cores=4, cpu_percent=1, memory_mb=8192, used_mb=500, tags=["plb_autoscale_no_cpu_down"])
    assert [r for _, r, _, _ in _plan(_config(), idle)] == ["memory"]
    idle.tags = ["plb_autoscale_no_ram_down"]
    assert [r for _, r, _, _ in _plan(_config(), idle)] == ["cores"]
    # below min_cores is a "grow" and is blocked by no_cpu_up
    small = _ct("ct1", 101, cores=1, cpu_percent=50, memory_mb=1024, used_mb=500, tags=["plb_autoscale_no_cpu_up"])
    assert _plan(_config(defaults={"min_cores": 2}), small) == []


def test_report_lists_holds() -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=50, memory_mb=1024, used_mb=500, tags=["plb_autoscale_no_cpu_down"])
    config = Config.model_validate({"proxmox_api": {"hosts": ["pve1"], "user": "root@pam", "pass": "x"},
                                    "lxc_autoscale": {"enable": True, "lxc_containers": [101]}})
    report = LxcAutoscale.build_report(config, {guest.name: guest}, [])
    assert report["containers"][0]["holds"] == ["cpu_down"]


# -- safe scale-down (defaults) -------------------------------------------------
def _safe(**kwargs: Any) -> Config.LxcAutoscale:
    values: dict[str, Any] = {"enable": True, "dry_run": False, "lxc_containers": [101]}
    values.update(kwargs)
    return Config.LxcAutoscale.model_validate(values)


def _peaks(memory_mb: float | None, cores: float | None) -> Any:
    return lambda guest: (memory_mb, cores)


def _safe_plan(config: Config.LxcAutoscale, guest: ProxLbData.Guest, peaks: Any,
               state: AutoscaleState | None = None) -> list[tuple[str, int, int]]:
    actions = LxcAutoscale.plan(config, {guest.name: guest}, _nodes(), state or AutoscaleState(), NOW,
                                peaks=peaks)
    return [(a.resource, a.old, a.new) for a in actions]


def _idle(memory_mb: int = 8192, cores: int = 4, uptime: int = 10 * 86400) -> ProxLbData.Guest:
    guest = _ct("ct1", 101, cores=cores, cpu_percent=1, memory_mb=memory_mb, used_mb=200)
    guest.uptime = uptime
    return guest


def test_safe_defaults() -> None:
    config = _safe()
    assert (config.cooldown_down, config.min_uptime_down, config.down_step_percent) == (86400, 86400, 50)
    assert (config.memory_peak_headroom, config.cpu_peak_headroom) == (1.3, 1.25)


def test_scale_down_never_below_the_peak() -> None:
    # used 200 MB now, but 3000 MB at the peak of the week -> keep >= 3900 MB (1.3x)
    assert _safe_plan(_safe(down_step_percent=100), _idle(), _peaks(3000, 0.5)) == [
        ("cores", 4, 1), ("memory", 8192, 3904)]
    # CPU: peak 3 cores -> keep 4 (1.25x): no change of the cores
    assert [r for r, _, _ in _safe_plan(_safe(down_step_percent=100), _idle(), _peaks(100, 3.0))] == ["memory"]
    # peak 1.5 cores -> 2
    assert _safe_plan(_safe(down_step_percent=100), _idle(), _peaks(100, 1.5))[0] == ("cores", 4, 2)


def test_scale_down_in_steps() -> None:
    # at most 50% per step: 8192 -> 4096, 4 -> 2 cores
    assert _safe_plan(_safe(), _idle(), _peaks(100, 0.1)) == [("cores", 4, 2), ("memory", 8192, 4096)]


def test_no_scale_down_without_history() -> None:
    assert _safe_plan(_safe(), _idle(), _peaks(None, None)) == []


def test_no_scale_down_soon_after_a_change_or_a_start() -> None:
    state = AutoscaleState(last_change={"101": NOW - 3600})  # changed an hour ago
    assert _safe_plan(_safe(), _idle(), _peaks(100, 0.1), state) == []
    assert _safe_plan(_safe(), _idle(uptime=3600), _peaks(100, 0.1)) == []  # restarted an hour ago
    state = AutoscaleState(last_change={"101": NOW - 2 * 86400})
    assert _safe_plan(_safe(), _idle(), _peaks(100, 0.1), state) != []


def test_scale_up_is_not_slowed_down() -> None:
    guest = _ct("ct1", 101, cores=1, cpu_percent=95, memory_mb=1024, used_mb=1000)
    guest.uptime = 60
    state = AutoscaleState(last_change={"101": NOW - 700})
    assert [r for r, _, _ in _safe_plan(_safe(), guest, _peaks(None, None), state)] == ["cores", "memory"]


def test_learned_floor_blocks_scale_down() -> None:
    state = AutoscaleState(floors={"101": {"memory": [6144.0, NOW + 3600], "cores": [3.0, NOW - 1]}})
    # memory floor still valid, cores floor expired
    assert _safe_plan(_safe(down_step_percent=100), _idle(), _peaks(100, 0.1), state) == [
        ("cores", 4, 1), ("memory", 8192, 6144)]
    state.floors["101"]["cores"] = [3.0, NOW + 3600]
    assert _safe_plan(_safe(down_step_percent=100), _idle(), _peaks(100, 0.1), state)[0] == ("cores", 4, 3)


def test_flap_guard_learns_a_floor() -> None:
    config = _safe()
    state = AutoscaleState()
    down = ScaleAction(guest="ct1", vmid=101, node="node1", resource="memory", old=4096, new=2048,
                       usage_percent=10, tier="default", reason="")
    LxcAutoscale.remember_direction(config, state, down, NOW, "x")
    assert state.last_down == {"101": {"memory": NOW}}
    up = down.model_copy(update={"old": 2048, "new": 3072})
    LxcAutoscale.remember_direction(config, state, up, NOW + 86400, "x")
    assert state.floors["101"]["memory"] == [3072.0, NOW + 86400 + 30 * 86400]
    # growing long after the scale-down: no floor
    state2 = AutoscaleState(last_down={"101": {"memory": NOW - 30 * 86400}})
    LxcAutoscale.remember_direction(config, state2, up, NOW, "x")
    assert state2.floors == {}


def test_fetch_peaks_from_rrd() -> None:
    from unittest.mock import MagicMock
    api = MagicMock()
    api.nodes.return_value.lxc.return_value.rrddata.get.return_value = [
        {"time": NOW - 100, "mem": 1000 * MB, "cpu": 0.5, "maxcpu": 4},
        {"time": NOW - 200, "mem": 3000 * MB, "cpu": 0.1, "maxcpu": 4},
        {"time": NOW - 9 * 86400, "mem": 9000 * MB, "cpu": 1.0, "maxcpu": 4},  # outside the window
    ]
    guest = _idle()
    peak_mb, peak_cores = LxcAutoscale.fetch_peaks(api, _safe(), guest, NOW)
    assert peak_mb == 3000 and peak_cores == 2.0
    assert LxcAutoscale.rrd_timeframe(604800) == "week" and LxcAutoscale.rrd_timeframe(86400) == "day"
    api.nodes.return_value.lxc.return_value.rrddata.get.side_effect = RuntimeError("down")
    assert LxcAutoscale.fetch_peaks(api, _safe(), guest, NOW) == (None, None)


def test_max_cores_zero_uses_the_cores_of_the_node() -> None:
    guest = _ct("ct1", 101, cores=4, cpu_percent=100, memory_mb=1024, used_mb=500)
    assert _plan(_config(), guest) == []  # default max_cores 4
    config = _config(defaults={"max_cores": 0})
    assert _plan(config, guest) == [("ct1", "cores", 4, 6)]
    # the host reservation still applies: 8 cores - 10% = 7
    assert _plan(config, _ct("ct1", 101, cores=6, cpu_percent=100, memory_mb=1024, used_mb=500),
                 nodes=_nodes(cores=8)) == [("ct1", "cores", 6, 7)]


def test_scale_down_cpu_false_keeps_the_cores_but_memory_still_shrinks() -> None:
    idle = _ct("ct1", 101, cores=4, cpu_percent=2, memory_mb=4096, used_mb=100)
    assert ("ct1", "cores", 4, 1) in _plan(_config(), idle)
    plan = _plan(_config(defaults={"scale_down_cpu": False}), idle)
    assert not any(resource == "cores" for _, resource, _, _ in plan)
    assert any(resource == "memory" for _, resource, _, _ in plan)
