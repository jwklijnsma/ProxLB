"""
Vertical autoscaling of LXC containers (CPU cores, memory and root disk) for ProxLB,
inspired by proxmox-lxc-autoscale (https://github.com/fabriziosalmi/proxmox-lxc-autoscale).

Unlike that daemon, ProxLB uses the Proxmox API only (no SSH, no cgroup files)
and the usage values it already collects: the average CPU usage of the last
hour (RRD) and the current memory usage. Changes are applied live with
`PUT /nodes/{node}/lxc/{vmid}/config` (cores, memory) and
`PUT /nodes/{node}/lxc/{vmid}/resize` (rootfs, grow only), which LXC supports
without a restart.
"""

__license__ = "GPL-3.0"


import hashlib
import json
import math
import os
import re
import time
from typing import Any, Callable, Literal, Optional
from pydantic import BaseModel
from proxlb.utils.config_parser import Config
from proxlb.utils.logger import SystemdLogger
from proxlb.utils.proxlb_data import ProxLbData
from proxlb.utils.proxmox_api import ProxmoxApi

logger = SystemdLogger()

MB = 1024 * 1024
GB = 1024 * MB

BUILTIN_LIMITS = Config.LxcAutoscale.Limits(
    cpu_upper_threshold=80, cpu_lower_threshold=20,
    memory_upper_threshold=80, memory_lower_threshold=20,
    min_cores=1, max_cores=4, min_memory=512, max_memory=None,
    core_min_increment=1, core_max_increment=2,
    memory_min_increment=256, min_decrease_chunk=128, scale_down=True, scale_down_cpu=True,
    scale_disk=False, disk_upper_threshold=85, disk_target_threshold=70,
    disk_min_increment=2, max_disk=32,
)


class Limits(BaseModel):
    """Fully resolved limits of one container."""
    tier: str
    cpu_upper_threshold: float
    cpu_lower_threshold: float
    memory_upper_threshold: float
    memory_lower_threshold: float
    min_cores: int
    max_cores: int
    min_memory: int
    max_memory: Optional[int]
    core_min_increment: int
    core_max_increment: int
    memory_min_increment: int
    min_decrease_chunk: int
    scale_down: bool
    scale_down_cpu: bool
    scale_disk: bool
    disk_upper_threshold: float
    disk_target_threshold: float
    disk_min_increment: int
    max_disk: int


class ScaleAction(BaseModel):
    guest: str
    vmid: int
    node: str
    resource: Literal["cores", "memory", "disk"]   # disk in GB, memory in MB
    old: int
    new: int
    usage_percent: float
    tier: str
    reason: str
    applied: bool = False


class AutoscaleState(BaseModel):
    last_change: dict[str, float] = {}
    # OOM guard: journal read up to (per node), recently seen lines, kills per container
    oom_since: dict[str, int] = {}
    oom_seen: list[str] = []
    oom: dict[str, dict[str, Any]] = {}
    # safe scale-down: time of the last scale-down per container and resource,
    # learned minimum sizes after flapping: {vmid: {resource: [size, until]}}
    last_down: dict[str, dict[str, float]] = {}
    floors: dict[str, dict[str, list[float]]] = {}


# Peak usage of a container: (memory MB over memory_peak_window, cores over cpu_peak_window); None = unknown
Peaks = tuple[Optional[float], Optional[float]]
PeakProvider = Callable[[ProxLbData.Guest], Peaks]
PEAK_CACHE_SECONDS = 600


# kernel: "oom-kill:constraint=CONSTRAINT_MEMCG,...,oom_memcg=/lxc/132/ns,task_memcg=...,task=python3,pid=..."
OOM_RE = re.compile(r"oom-kill:.*?oom_memcg=/lxc/(\d+)\b.*?,task=([^,]+)")
OOM_OVERLAP = 10        # seconds of journal read twice (late writes); duplicates are filtered
OOM_SEEN_KEEP = 500     # line hashes kept to filter those duplicates
OOM_REGROW_GAP = 120    # seconds between two OOM growths of the same container


class LxcAutoscale:
    """
    Vertical autoscaling of LXC containers.

    Scope (opt-in): a container is scaled when its ID or name is listed in
    `lxc_autoscale.lxc_containers` or in a tier, or when it has the tag
    `plb_autoscale` (all defaults) or `plb_autoscale_<tier>`. `ignore_lxc` wins.

    Per container and run:
      * CPU above `cpu_upper_threshold`: add cores (between `core_min_increment`
        and `core_max_increment`, enough to bring the usage back to the middle
        of both thresholds), up to `max_cores` (0 = the cores of the node) and the host's cores minus
        `reserve_cpu_percent`.
      * CPU below `cpu_lower_threshold`: right-size in one step to the fewest
        cores that keep the usage in the middle of both thresholds, down to
        `min_cores` (not with `scale_down_cpu: False`).
      * Containers outside `min_cores`/`max_cores`/`max_memory` are brought back
        within those limits (`max_*` is also enforced when `scale_down` is off).
      * Memory above `memory_upper_threshold`: add at least `memory_min_increment`
        MB, up to `max_memory` and the free host memory minus `reserve_memory_percent`.
      * Memory below `memory_lower_threshold`: remove at least `min_decrease_chunk`
        MB, never below `min_memory` or below what keeps the usage in the middle
        of both thresholds.
      * Disk (with `scale_disk`): root disk usage above `disk_upper_threshold`:
        grow the rootfs live to the size that brings the usage to
        `disk_target_threshold`, at least `disk_min_increment` GB, never above
        `max_disk` GB. Disks are never shrunk. When applying, the rootfs storage
        must keep `reserve_disk_percent` free.
      * After a change the container is left alone for `cooldown` seconds.
    """

    @staticmethod
    def _key(value: int | str) -> str:
        return str(value).strip()

    HOLD_RESOURCES = {"cpu": "cpu", "ram": "ram", "memory": "ram", "mem": "ram", "disk": "disk"}
    HOLD_DIRECTIONS = ("up", "down")

    @staticmethod
    def holds(config: Config.LxcAutoscale, guest: ProxLbData.Guest) -> set[str]:
        """
        Changes blocked by tags, as "<resource>_<direction>" (cpu/ram/disk, up/down):

          <tag>_no_down / <tag>_no_up          never shrink / never grow (cpu, ram, disk)
          <tag>_no_cpu / <tag>_no_ram          never change the cores / the memory
          <tag>_no_disk                        never grow the disk
          <tag>_no_cpu_down, <tag>_no_ram_up   one resource in one direction (any combination)

        <tag> is `lxc_autoscale.tag` (default plb_autoscale). These tags never put
        a container in scope by themselves.
        """
        prefix = f"{config.tag}_no_"
        blocked: set[str] = set()
        for tag in guest.tags:
            if not tag.startswith(prefix):
                continue
            rest = tag[len(prefix):].split("_")
            resource = LxcAutoscale.HOLD_RESOURCES.get(rest[0])
            if rest[0] in LxcAutoscale.HOLD_DIRECTIONS and len(rest) == 1:
                blocked |= {f"{res}_{rest[0]}" for res in ("cpu", "ram", "disk")}
            elif resource and len(rest) == 1:
                blocked |= {f"{resource}_up", f"{resource}_down"}
            elif resource and len(rest) == 2 and rest[1] in LxcAutoscale.HOLD_DIRECTIONS:
                blocked.add(f"{resource}_{rest[1]}")
        return blocked

    @staticmethod
    def resolve_limits(config: Config.LxcAutoscale, guest: ProxLbData.Guest) -> Optional[Limits]:
        """Return the limits of a container, or None when it is not in scope."""
        keys = {str(guest.id), guest.name}
        if keys & {LxcAutoscale._key(item) for item in config.ignore_lxc}:
            return None

        tier_name: Optional[str] = None
        for name, tier in config.tiers.items():
            if keys & {LxcAutoscale._key(item) for item in tier.lxc_containers}:
                tier_name = name
                break
        if tier_name is None:
            for tag in guest.tags:
                if tag.startswith(f"{config.tag}_") and tag[len(config.tag) + 1:] in config.tiers:
                    tier_name = tag[len(config.tag) + 1:]
                    break
        in_scope = (
            tier_name is not None
            or config.tag in guest.tags
            or bool(keys & {LxcAutoscale._key(item) for item in config.lxc_containers})
        )
        if not in_scope:
            return None

        merged = BUILTIN_LIMITS.model_dump()
        merged.update({k: v for k, v in config.defaults.model_dump().items() if v is not None})
        if tier_name is not None:
            tier_values = config.tiers[tier_name].model_dump(exclude={"lxc_containers"})
            merged.update({k: v for k, v in tier_values.items() if v is not None})
        return Limits(tier=tier_name or "default", **merged)

    @staticmethod
    def plan(
        config: Config.LxcAutoscale,
        guests: dict[str, ProxLbData.Guest],
        nodes: dict[str, ProxLbData.Node],
        state: AutoscaleState,
        now: float,
        cpu_down: Optional[dict[int, Optional[float]]] = None,
        quiet: bool = False,
        peaks: Optional[PeakProvider] = None,
    ) -> list[ScaleAction]:
        """Decide all scaling actions of this run. No side effects.

        `cpu_down` (live mode) holds a separate, longer CPU average per vmid
        (fraction of the container's cores) used for scaling down; `None` as a
        value means "not enough history yet": never scale that container down.
        `quiet` skips the repeated "limit reached" messages (live mode checks
        every few seconds).
        """
        actions: list[ScaleAction] = []
        node_memory_added: dict[str, int] = {}

        for guest in sorted(guests.values(), key=lambda g: g.id):
            if guest.type != Config.GuestType.Ct:
                continue
            limits = LxcAutoscale.resolve_limits(config, guest)
            if limits is None:
                continue
            node = nodes.get(guest.node_current)
            if node is None:
                continue
            hold = LxcAutoscale.holds(config, guest)
            last = state.last_change.get(str(guest.id), 0.0)
            # Scale-down only after cooldown_down since the last change and min_uptime_down after a start
            may_shrink = (limits.scale_down and now - last >= config.cooldown_down
                          and (guest.uptime <= 0 or guest.uptime >= config.min_uptime_down))
            learned = {res: value for res, (value, until) in state.floors.get(str(guest.id), {}).items()
                       if until > now}
            peak_cache: list[Peaks] = []

            def peak() -> Peaks:
                if peaks is None:
                    return (0.0, 0.0)  # no history source: only the usage rules apply
                if not peak_cache:
                    peak_cache.append(peaks(guest))
                return peak_cache[0]

            if now - last < config.cooldown:
                logger.debug(f"LXC autoscale: {guest.name} ({guest.id}) is in cooldown.")
                continue

            # ---- CPU ----
            cores = int(guest.cpu.total)
            cpu_percent = guest.cpu.used * 100  # RRD 'cpu' is relative to the container's cores
            cpu_down_percent: Optional[float] = cpu_percent
            if cpu_down is not None and guest.id in cpu_down:
                down = cpu_down[guest.id]
                cpu_down_percent = None if down is None else down * 100
            cpu_low = cpu_down_percent is not None and cpu_down_percent < limits.cpu_lower_threshold
            target_cpu = (limits.cpu_upper_threshold + limits.cpu_lower_threshold) / 2
            host_cores = max(1, node.cpu.total - math.ceil(node.cpu.total * config.reserve_cpu_percent / 100))
            # max_cores 0 = no own limit: a container may use all cores of its node (minus the reserve)
            max_cores = host_cores if limits.max_cores <= 0 else min(limits.max_cores, host_cores)

            if "cpu_up" not in hold and cpu_percent > limits.cpu_upper_threshold and cores < max_cores:
                needed = math.ceil(cores * cpu_percent / max(target_cpu, 1)) - cores
                step = min(max(needed, limits.core_min_increment), limits.core_max_increment)
                new_cores = min(cores + step, max_cores)
                actions.append(ScaleAction(
                    guest=guest.name, vmid=guest.id, node=guest.node_current, resource="cores", old=cores, new=new_cores,
                    usage_percent=round(cpu_percent, 1), tier=limits.tier,
                    reason=f"cpu {cpu_percent:.1f}% > {limits.cpu_upper_threshold:g}%"))
            elif "cpu_up" not in hold and cores < limits.min_cores and limits.min_cores <= max_cores:
                actions.append(ScaleAction(
                    guest=guest.name, vmid=guest.id, node=guest.node_current, resource="cores", old=cores,
                    new=limits.min_cores, usage_percent=round(cpu_percent, 1), tier=limits.tier,
                    reason=f"cores {cores} < min_cores {limits.min_cores}"))
            elif "cpu_down" not in hold and (cores > max_cores or (may_shrink and limits.scale_down_cpu and cpu_low
                                                                   and cores > limits.min_cores)):
                # Right-size in one step: the fewest cores that bring the usage
                # back to the middle of both thresholds, within min/max_cores.
                usage = cpu_down_percent if cpu_down_percent is not None else cpu_percent
                cores_in_use = cores * usage / 100
                needed = math.ceil(cores_in_use * 100 / max(target_cpu, 1))
                new_cores = min(max(needed, limits.min_cores, 1), max_cores)
                if not (may_shrink and limits.scale_down_cpu and cpu_low):
                    new_cores = max_cores  # only enforce the limit, never shrink below it
                else:
                    # never below the peak, the learned minimum or one step down
                    peak_cores = peak()[1]
                    if peak_cores is None:
                        new_cores = cores  # no history: keep
                    else:
                        new_cores = max(new_cores, math.ceil(peak_cores * config.cpu_peak_headroom - 1e-9),
                                        math.ceil(cores * (1 - config.down_step_percent / 100)),
                                        int(learned.get("cores", 0)))
                        new_cores = min(new_cores, max_cores)
                if new_cores < cores:
                    reason = (f"cores {cores} > max_cores {max_cores}" if cores > max_cores
                              else f"cpu {usage:.1f}% < {limits.cpu_lower_threshold:g}%")
                    actions.append(ScaleAction(
                        guest=guest.name, vmid=guest.id, node=guest.node_current, resource="cores", old=cores,
                        new=new_cores, usage_percent=round(cpu_percent, 1), tier=limits.tier, reason=reason))

            # ---- Disk (rootfs, grow only) ----
            if limits.scale_disk and "disk_up" not in hold and guest.disk.total > 0:
                size_gb = math.ceil(guest.disk.total / GB)
                used_gb = guest.disk.used / GB
                disk_percent = guest.disk.used / guest.disk.total * 100
                if disk_percent > limits.disk_upper_threshold:
                    if size_gb < limits.max_disk:
                        wanted = math.ceil(used_gb * 100 / max(limits.disk_target_threshold, 1)) - size_gb
                        new_gb = min(size_gb + max(wanted, limits.disk_min_increment), limits.max_disk)
                        actions.append(ScaleAction(
                            guest=guest.name, vmid=guest.id, node=guest.node_current, resource="disk", old=size_gb,
                            new=new_gb, usage_percent=round(disk_percent, 1), tier=limits.tier,
                            reason=f"disk {disk_percent:.1f}% > {limits.disk_upper_threshold:g}%"))
                    elif not quiet:
                        logger.warning(f"LXC autoscale: {guest.name} ({guest.id}) disk is {disk_percent:.1f}% full, "
                                       f"but max_disk {limits.max_disk} GB is reached.")

            # ---- Memory ----
            memory_mb = int(guest.memory.total // MB)
            used_mb = guest.memory.used / MB
            if memory_mb <= 0:
                continue
            memory_percent = used_mb / memory_mb * 100
            target_memory = (limits.memory_upper_threshold + limits.memory_lower_threshold) / 2

            if memory_percent > limits.memory_upper_threshold:
                if "ram_up" in hold:
                    continue
                wanted = math.ceil(used_mb * 100 / max(target_memory, 1)) - memory_mb
                increment = max(wanted, limits.memory_min_increment)
                ceiling = limits.max_memory if limits.max_memory is not None else memory_mb + increment
                # free host memory, keeping the reservation and earlier increments of this run
                host_free_mb = int((node.memory.total * (1 - config.reserve_memory_percent / 100) - node.memory.used) // MB)
                host_free_mb -= node_memory_added.get(guest.node_current, 0)
                increment = min(increment, ceiling - memory_mb, host_free_mb)
                if increment >= limits.memory_min_increment or (increment > 0 and memory_mb + increment == ceiling):
                    node_memory_added[guest.node_current] = node_memory_added.get(guest.node_current, 0) + increment
                    actions.append(ScaleAction(
                        guest=guest.name, vmid=guest.id, node=guest.node_current, resource="memory", old=memory_mb,
                        new=memory_mb + increment, usage_percent=round(memory_percent, 1), tier=limits.tier,
                        reason=f"memory {memory_percent:.1f}% > {limits.memory_upper_threshold:g}%"))
                elif not quiet:
                    logger.info(f"LXC autoscale: {guest.name} ({guest.id}) needs memory, but max_memory or the host "
                                f"reservation is reached (memory {memory_percent:.1f}%).")
            elif "ram_down" in hold:
                continue
            elif limits.max_memory is not None and memory_mb > limits.max_memory:
                actions.append(ScaleAction(
                    guest=guest.name, vmid=guest.id, node=guest.node_current, resource="memory", old=memory_mb,
                    new=max(limits.max_memory, limits.min_memory), usage_percent=round(memory_percent, 1),
                    tier=limits.tier, reason=f"memory {memory_mb} MB > max_memory {limits.max_memory} MB"))
            elif may_shrink and memory_percent < limits.memory_lower_threshold and memory_mb > limits.min_memory:
                peak_mb = peak()[0]
                if peak_mb is None:
                    continue  # no history: keep
                floor = max(limits.min_memory, math.ceil(used_mb * 100 / max(target_memory, 1)),
                            math.ceil(peak_mb * config.memory_peak_headroom / 64) * 64,
                            math.ceil(memory_mb * (1 - config.down_step_percent / 100) / 64) * 64,
                            int(learned.get("memory", 0)))
                if limits.max_memory is not None:
                    floor = min(floor, limits.max_memory)
                decrease = memory_mb - floor
                if decrease >= limits.min_decrease_chunk:
                    actions.append(ScaleAction(
                        guest=guest.name, vmid=guest.id, node=guest.node_current, resource="memory", old=memory_mb,
                        new=floor, usage_percent=round(memory_percent, 1), tier=limits.tier,
                        reason=f"memory {memory_percent:.1f}% < {limits.memory_lower_threshold:g}%"))

        return actions

    @staticmethod
    def build_report(proxlb_config: Config, guests: dict[str, ProxLbData.Guest], actions: list[ScaleAction],
                     dry_run: bool = False) -> dict[str, Any]:
        """
        Summary of the autoscaling for the JSON output (-j) and the GUI: the
        containers in scope with their size, usage and limits, plus the actions.
        """
        config = proxlb_config.lxc_autoscale
        report: dict[str, Any] = {"enabled": config.enable, "dry_run": dry_run or config.dry_run,
                                  "containers": [], "actions": []}
        if not config.enable:
            return report
        for guest in sorted(guests.values(), key=lambda g: g.id):
            if guest.type != Config.GuestType.Ct:
                continue
            limits = LxcAutoscale.resolve_limits(config, guest)
            if limits is None:
                continue
            memory_mb = int(guest.memory.total // MB)
            report["containers"].append({
                "vmid": guest.id,
                "name": guest.name,
                "node": guest.node_current,
                "tier": limits.tier,
                "cores": int(guest.cpu.total),
                "cpu_percent": round(guest.cpu.used * 100, 1),
                "memory_mb": memory_mb,
                "memory_percent": round(guest.memory.used / guest.memory.total * 100, 1) if guest.memory.total else 0.0,
                "min_cores": limits.min_cores,
                "max_cores": limits.max_cores,
                "min_memory": limits.min_memory,
                "max_memory": limits.max_memory,
                "disk_gb": math.ceil(guest.disk.total / GB) if guest.disk.total else 0,
                "disk_percent": round(guest.disk.used / guest.disk.total * 100, 1) if guest.disk.total else 0.0,
                "scale_disk": limits.scale_disk,
                "max_disk": limits.max_disk,
                "cpu_thresholds": [limits.cpu_lower_threshold, limits.cpu_upper_threshold],
                "memory_thresholds": [limits.memory_lower_threshold, limits.memory_upper_threshold],
                "holds": sorted(LxcAutoscale.holds(config, guest)),
                "oom": LxcAutoscale.last_state.oom.get(str(guest.id)),
                "floors": {res: int(value) for res, (value, until)
                           in LxcAutoscale.last_state.floors.get(str(guest.id), {}).items() if until > time.time()},
            })
        report["actions"] = [action.model_dump() for action in actions]
        return report

    @staticmethod
    def load_state(path: str) -> AutoscaleState:
        try:
            with open(path, "r", encoding="utf-8") as state_file:
                return AutoscaleState.model_validate(json.load(state_file))
        except FileNotFoundError:
            return AutoscaleState()
        except (OSError, ValueError) as error:
            logger.warning(f"LXC autoscale: could not read state file {path}: {error}.")
            return AutoscaleState()

    @staticmethod
    def save_state(path: str, state: AutoscaleState) -> None:
        try:
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            tmp_path = f"{path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as state_file:
                json.dump(state.model_dump(), state_file)
            os.replace(tmp_path, path)
        except OSError as error:
            logger.warning(f"LXC autoscale: could not write state file {path}: {error}.")

    @staticmethod
    def _disk_space_ok(proxmox_api: ProxmoxApi, action: ScaleAction, reserve_percent: float, prefix: str) -> bool:
        """True when the storage of the container's rootfs keeps `reserve_percent` free after growing it."""
        rootfs = proxmox_api.nodes(action.node).lxc(action.vmid).config.get().get("rootfs", "")
        storage = str(rootfs).split(":", 1)[0]
        if not storage or storage.startswith("/"):
            logger.warning(f"{prefix}: {action.guest} ({action.vmid}): rootfs '{rootfs}' is no storage volume, not resized.")
            return False
        status = proxmox_api.nodes(action.node).storage(storage).status.get()
        total, avail = int(status.get("total", 0)), int(status.get("avail", 0))
        needed = (action.new - action.old) * GB
        if total <= 0 or avail - needed < total * reserve_percent / 100:
            logger.warning(f"{prefix}: {action.guest} ({action.vmid}): storage {storage} has {avail / GB:.1f} GB free, "
                           f"growing by {needed / GB:.0f} GB would leave less than {reserve_percent:g}% free. Not resized.")
            return False
        return True

    @staticmethod
    def run(proxmox_api: ProxmoxApi, guests: dict[str, ProxLbData.Guest], nodes: dict[str, ProxLbData.Node],
            proxlb_config: Config, dry_run: bool = False,
            cpu_down: Optional[dict[int, Optional[float]]] = None, quiet: bool = False) -> list[ScaleAction]:
        """
        Plan and apply the scaling of this run. Applied changes are written back
        into the guest objects, so the following balancing uses the new sizes.
        """
        config = proxlb_config.lxc_autoscale
        if not config.enable:
            return []

        dry_run = dry_run or config.dry_run
        prefix = "LXC autoscale (dry-run)" if dry_run else "LXC autoscale"
        state = LxcAutoscale.load_state(config.state_file)
        now = time.time()
        oom_actions: list[ScaleAction] = []
        state_changed = False
        if config.oom_guard and now - LxcAutoscale._oom_checked >= config.oom_check_interval:
            LxcAutoscale._oom_checked = now
            # A dry-run only previews: it works on a copy, so the kills stay new for the next real run.
            oom_state = state.model_copy(deep=True) if dry_run else state
            kills = LxcAutoscale.scan_oom(proxmox_api, nodes, oom_state, now, config.oom_lookback)
            oom_actions = LxcAutoscale.handle_oom(proxmox_api, config, guests, nodes, oom_state, kills, now, dry_run)
            state_changed = not dry_run
        oom_vmids = {a.vmid for a in oom_actions}
        planned = LxcAutoscale.plan(config, guests, nodes, state, now, cpu_down, quiet,
                                    LxcAutoscale.peak_provider(proxmox_api, config, now))
        actions = oom_actions + [a for a in planned if not (a.vmid in oom_vmids and a.resource == "memory")]
        if not actions:
            logger.debug("LXC autoscale: no container needs scaling.")

        for action in actions:
            logger.info(f"{prefix}: {action.guest} ({action.vmid}) on {action.node} [{action.tier}]: "
                        f"{action.resource} {action.old} -> {action.new} ({action.reason}).")
            if dry_run:
                continue
            try:
                if action.resource == "disk":
                    if not LxcAutoscale._disk_space_ok(proxmox_api, action, config.reserve_disk_percent, prefix):
                        continue
                    proxmox_api.nodes(action.node).lxc(action.vmid).resize.put(disk="rootfs", size=f"{action.new}G")
                else:
                    proxmox_api.nodes(action.node).lxc(action.vmid).config.put(**{action.resource: action.new})
            except Exception as error:  # pylint: disable=broad-except
                logger.error(f"{prefix}: changing {action.resource} of {action.guest} ({action.vmid}) failed: {error}")
                continue
            action.applied = True
            state.last_change[str(action.vmid)] = now
            LxcAutoscale.remember_direction(config, state, action, now, prefix)
            guest = guests.get(action.guest)
            if guest is not None:
                if action.resource == "cores":
                    guest.cpu.used = guest.cpu.used * action.old / action.new
                    guest.cpu.total = action.new
                elif action.resource == "disk":
                    guest.disk.total = action.new * GB
                else:
                    guest.memory.total = action.new * MB

        if (not dry_run and actions) or state_changed:
            LxcAutoscale.save_state(config.state_file, state)
        LxcAutoscale.last_state = state
        return actions

    # -- safe scale-down --------------------------------------------------------
    _peak_cache: dict[int, tuple[float, Peaks]] = {}

    @staticmethod
    def rrd_timeframe(seconds: int) -> str:
        for name, span in (("hour", 3600), ("day", 86400), ("week", 604800), ("month", 2678400)):
            if seconds <= span:
                return name
        return "year"

    @staticmethod
    def peak_provider(proxmox_api: ProxmoxApi, config: Config.LxcAutoscale, now: float) -> PeakProvider:
        """Peak memory (MB) and cores of a container from its RRD history (MAX), cached for 10 minutes."""
        def provider(guest: ProxLbData.Guest) -> Peaks:
            cached = LxcAutoscale._peak_cache.get(guest.id)
            if cached is not None and now - cached[0] < PEAK_CACHE_SECONDS:
                return cached[1]
            result = LxcAutoscale.fetch_peaks(proxmox_api, config, guest, now)
            LxcAutoscale._peak_cache[guest.id] = (now, result)
            return result
        return provider

    @staticmethod
    def fetch_peaks(proxmox_api: ProxmoxApi, config: Config.LxcAutoscale, guest: ProxLbData.Guest,
                    now: float) -> Peaks:
        def points(window: int) -> Optional[list[dict[str, Any]]]:
            try:
                data = proxmox_api.nodes(guest.node_current).lxc(guest.id).rrddata.get(
                    timeframe=LxcAutoscale.rrd_timeframe(window), cf="MAX")
            except Exception as error:  # pylint: disable=broad-except
                logger.warning(f"LXC autoscale: no usage history for {guest.name} ({guest.id}): {error}. "
                               "Not scaled down.")
                return None
            return [p for p in data or [] if float(p.get("time", now)) >= now - window]

        memory_points = points(config.memory_peak_window)
        cpu_points = memory_points if config.cpu_peak_window == config.memory_peak_window \
            else points(config.cpu_peak_window)
        peak_mb: Optional[float] = None
        peak_cores: Optional[float] = None
        if memory_points:
            peak_mb = max(float(p.get("mem") or 0) for p in memory_points) / MB
        if cpu_points:
            peak_cores = max(float(p.get("cpu") or 0) * float(p.get("maxcpu") or guest.cpu.total)
                             for p in cpu_points)
        return peak_mb, peak_cores

    @staticmethod
    def remember_direction(config: Config.LxcAutoscale, state: AutoscaleState, action: ScaleAction,
                           now: float, prefix: str) -> None:
        """Flap guard: remember scale-downs; growing again soon after one makes that size the minimum."""
        if action.resource == "disk":
            return
        key = str(action.vmid)
        if action.new < action.old:
            state.last_down.setdefault(key, {})[action.resource] = now
            return
        down = state.last_down.get(key, {}).get(action.resource)
        if down is not None and now - down <= config.flap_window and config.flap_floor_duration > 0:
            state.floors.setdefault(key, {})[action.resource] = [float(action.new), now + config.flap_floor_duration]
            days = config.flap_floor_duration / 86400
            logger.warning(f"{prefix}: {action.guest} ({action.vmid}) grew again after a scale-down: "
                           f"{action.resource} stays >= {action.new} for {days:g} days.")

    # -- OOM guard ------------------------------------------------------------
    _oom_checked: float = 0.0
    _oom_warned: bool = False
    last_state: AutoscaleState = AutoscaleState()

    @staticmethod
    def scan_oom(proxmox_api: ProxmoxApi, nodes: dict[str, ProxLbData.Node], state: AutoscaleState,
                 now: float, lookback: int) -> dict[int, tuple[int, str]]:
        """
        Read the new journal lines of every node (GET /nodes/{node}/journal,
        needs Sys.Syslog) and count the kernel OOM kills per container:
        {vmid: (kills, last killed task)}.
        """
        kills: dict[int, tuple[int, str]] = {}
        seen = set(state.oom_seen)
        until = int(now)
        for node in nodes:
            since = state.oom_since.get(node, until - lookback) - OOM_OVERLAP
            try:
                lines = proxmox_api.nodes(node).journal.get(since=max(since, 0), until=until)
            except Exception as error:  # pylint: disable=broad-except
                if not LxcAutoscale._oom_warned:
                    logger.warning(f"LXC autoscale: OOM guard cannot read the journal of {node} ({error}). "
                                   "The ProxLB API user needs Sys.Syslog on /nodes.")
                    LxcAutoscale._oom_warned = True
                continue
            state.oom_since[node] = until
            for line in lines or []:
                text = str(line)
                match = OOM_RE.search(text)
                if not match:
                    continue
                digest = hashlib.sha1(f"{node} {text}".encode()).hexdigest()[:16]
                if digest in seen:
                    continue
                seen.add(digest)
                state.oom_seen.append(digest)
                vmid = int(match.group(1))
                count, _ = kills.get(vmid, (0, ""))
                kills[vmid] = (count + 1, match.group(2).strip())
        del state.oom_seen[:-OOM_SEEN_KEEP]
        return kills

    @staticmethod
    def handle_oom(proxmox_api: ProxmoxApi, config: Config.LxcAutoscale, guests: dict[str, ProxLbData.Guest],
                   nodes: dict[str, ProxLbData.Node], state: AutoscaleState, kills: dict[int, tuple[int, str]],
                   now: float, dry_run: bool) -> list[ScaleAction]:
        """
        For every autoscaled container with OOM kills: add the hold tag
        `<tag>_no_ram_down` (memory never goes lower) and grow the memory by
        `oom_grow_percent` right away (ignores the cooldown, keeps max_memory
        and the host reserve).
        """
        prefix = "LXC autoscale (dry-run)" if dry_run else "LXC autoscale"
        by_id = {g.id: g for g in guests.values() if g.type == Config.GuestType.Ct}
        hold_tag = f"{config.tag}_no_ram_down"
        actions: list[ScaleAction] = []
        for vmid, (count, task) in sorted(kills.items()):
            guest = by_id.get(vmid)
            limits = LxcAutoscale.resolve_limits(config, guest) if guest is not None else None
            if guest is None or limits is None:
                logger.info(f"{prefix}: OOM kill in container {vmid} ({task}), not autoscaled: ignored.")
                continue
            previous = state.oom.get(str(vmid), {})
            last_grow = float(previous.get("g", 0.0))
            state.oom[str(vmid)] = {"t": now, "n": int(previous.get("n", 0)) + count, "task": task, "g": last_grow}
            logger.warning(f"{prefix}: {guest.name} ({vmid}) on {guest.node_current}: {count} OOM kill(s) "
                           f"(last: {task}).")
            if hold_tag not in guest.tags:
                if not dry_run:
                    try:
                        proxmox_api.nodes(guest.node_current).lxc(vmid).config.put(
                            tags=";".join(guest.tags + [hold_tag]))
                    except Exception as error:  # pylint: disable=broad-except
                        logger.error(f"{prefix}: tagging {guest.name} ({vmid}) with {hold_tag} failed: {error}")
                logger.info(f"{prefix}: {guest.name} ({vmid}) tagged {hold_tag}: memory is never scaled down.")
                guest.tags.append(hold_tag)  # also in dry-run, so the plan of this run respects it
            if config.oom_grow_percent <= 0 or "ram_up" in LxcAutoscale.holds(config, guest) \
                    or now - last_grow < OOM_REGROW_GAP:
                continue
            memory_mb = int(guest.memory.total // MB)
            new_mb = int(math.ceil(memory_mb * (1 + config.oom_grow_percent / 100) / 64) * 64)
            if limits.max_memory is not None:
                new_mb = min(new_mb, limits.max_memory)
            node = nodes.get(guest.node_current)
            if node is not None:
                host_free_mb = int((node.memory.total * (1 - config.reserve_memory_percent / 100)
                                    - node.memory.used) // MB)
                new_mb = min(new_mb, memory_mb + max(host_free_mb, 0))
            if new_mb <= memory_mb:
                logger.warning(f"{prefix}: {guest.name} ({vmid}) cannot grow after the OOM kill "
                               "(max_memory or host memory reached).")
                continue
            state.oom[str(vmid)]["g"] = now
            actions.append(ScaleAction(
                guest=guest.name, vmid=vmid, node=guest.node_current, resource="memory", old=memory_mb, new=new_mb,
                usage_percent=round(guest.memory.used / guest.memory.total * 100, 1) if guest.memory.total else 0.0,
                tier=limits.tier, reason=f"OOM kill ({task}), +{config.oom_grow_percent}%"))
        return actions
