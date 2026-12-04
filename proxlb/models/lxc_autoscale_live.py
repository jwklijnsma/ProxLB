"""
Live LXC autoscale: check every `lxc_autoscale.interval` seconds (down to 1 s).

Instead of a full ProxLB run (all guests, RRD history, groups), every check
makes one `GET /cluster/resources` call and keeps a rolling CPU history per
container in memory:

  * scale up on the average of the last `cpu_window` seconds (default 60),
  * scale down only on the average of the last `cpu_window_down` seconds
    (default 3600), so a short pause never shrinks a busy container.

Right after start the history is empty; both averages then fall back to the
container's RRD average of the last hour (one API call per container, once).
Memory and disk use the current values. Cooldown, limits, tiers and the
dry-run flag work exactly as in the normal runs (see LxcAutoscale).

Proxmox refreshes guest usage about every 10 seconds (pvestatd), so checks
faster than that mostly see the same numbers; they still react within one
refresh of a change.
"""

__license__ = "GPL-3.0"


import json
import sys
import time
from collections import deque
from typing import Any, Callable, Optional

from proxlb.models.lxc_autoscale import LxcAutoscale
from proxlb.utils.config_parser import Config
from proxlb.utils.logger import SystemdLogger
from proxlb.utils.proxlb_data import ProxLbData
from proxlb.utils.proxmox_api import ProxmoxApi

logger = SystemdLogger()

Sample = tuple[float, float]  # (timestamp, cpu fraction of the container's cores)


def _metric(total: float, used: float) -> dict[str, Any]:
    return {"total": int(total), "used": float(used), "pressure_some_percent": 0.0, "pressure_full_percent": 0.0,
            "pressure_some_spikes_percent": 0.0, "pressure_full_spikes_percent": 0.0, "pressure_hot": False}


def _node_metric(total: float, used: float) -> dict[str, Any]:
    free = max(total - used, 0)
    pct = (used / total * 100) if total else 0.0
    return dict(_metric(total, used), assigned=0, free=free, assigned_percent=0.0,
                free_percent=100 - pct, used_percent=pct)


def _tags(value: Any) -> list[str]:
    return [t for t in str(value or "").replace(",", ";").replace(" ", ";").split(";") if t]


class LiveAutoscale:
    """Rolling-window LXC autoscale on /cluster/resources."""

    def __init__(self, proxmox_api: ProxmoxApi, proxlb_config: Config, dry_run: bool = False,
                 clock: Callable[[], float] = time.time) -> None:
        self.api = proxmox_api
        self.proxlb_config = proxlb_config
        self.config = proxlb_config.lxc_autoscale
        self.dry_run = dry_run
        self.clock = clock
        self.samples: dict[int, deque[Sample]] = {}
        self.seed: dict[int, Optional[float]] = {}

    # -- data -----------------------------------------------------------------
    def hour_average(self, node: str, vmid: int) -> Optional[float]:
        """RRD CPU average of the last hour (fraction of the container's cores)."""
        try:
            points = self.api.nodes(node).lxc(vmid).rrddata.get(timeframe="hour", cf="AVERAGE")
        except Exception as error:  # pylint: disable=broad-except
            logger.debug(f"LXC autoscale (live): no RRD data for {vmid}: {error}")
            return None
        values = [float(p["cpu"]) for p in points or [] if p.get("cpu") is not None]
        return sum(values) / len(values) if values else None

    def build(self, resources: list[dict[str, Any]]) -> tuple[dict[str, ProxLbData.Guest], dict[str, ProxLbData.Node]]:
        nodes: dict[str, ProxLbData.Node] = {}
        for res in resources:
            if res.get("type") != "node" or res.get("status") != "online":
                continue
            nodes[res["node"]] = ProxLbData.Node.model_validate({
                "name": res["node"], "pve_version": "", "pressure_hot": False, "maintenance": False,
                "cpu": _node_metric(res.get("maxcpu", 0), res.get("cpu", 0) * res.get("maxcpu", 0)),
                "disk": _node_metric(res.get("maxdisk", 0), res.get("disk", 0)),
                "memory": _node_metric(res.get("maxmem", 0), res.get("mem", 0)),
            })
        guests: dict[str, ProxLbData.Guest] = {}
        for res in resources:
            if res.get("type") != "lxc" or res.get("status") != "running" or res.get("node") not in nodes:
                continue
            guests[str(res.get("name") or res["vmid"])] = ProxLbData.Guest.model_validate({
                "name": str(res.get("name") or res["vmid"]), "id": int(res["vmid"]),
                "node_current": res["node"], "node_target": res["node"], "processed": False, "pressure_hot": False,
                "uptime": int(res.get("uptime") or 0),
                "tags": _tags(res.get("tags")), "pools": [res["pool"]] if res.get("pool") else [],
                "ha_rules": [], "affinity_groups": [], "anti_affinity_groups": [], "ignore": False,
                "node_relationships": [], "node_relationships_strict": False, "type": Config.GuestType.Ct,
                "cpu": _metric(res.get("maxcpu", 0), res.get("cpu", 0)),
                "disk": _metric(res.get("maxdisk", 0), res.get("disk", 0)),
                "memory": _metric(res.get("maxmem", 0), res.get("mem", 0)),
            })
        return guests, nodes

    @staticmethod
    def window_average(samples: deque[Sample], now: float, window: float) -> tuple[Optional[float], float]:
        """Average CPU of the samples in the last `window` seconds and the time span they cover."""
        values = [cpu for ts, cpu in samples if ts >= now - window]
        if not values:
            return None, 0.0
        oldest = next(ts for ts, _ in samples if ts >= now - window)
        return sum(values) / len(values), now - oldest

    def cpu_values(self, guest: ProxLbData.Guest, now: float) -> tuple[float, Optional[float]]:
        """CPU (fraction of cores) for scaling up and for scaling down."""
        history = self.samples.setdefault(guest.id, deque())
        history.append((now, guest.cpu.used))
        keep = max(self.config.cpu_window, self.config.cpu_window_down)
        while history and history[0][0] < now - keep:
            history.popleft()
        if guest.id not in self.seed:
            self.seed[guest.id] = self.hour_average(guest.node_current, guest.id)
        seed = self.seed[guest.id]

        up, up_span = self.window_average(history, now, self.config.cpu_window)
        # a single sample is noise: use the hour average until a quarter of the window is covered
        if up is None or up_span < min(self.config.cpu_window / 4, 15):
            up = seed if seed is not None else guest.cpu.used
        down, down_span = self.window_average(history, now, self.config.cpu_window_down)
        if down is None or down_span < self.config.cpu_window_down * 0.9:
            down = seed  # None (no RRD) = never scale down until the window is full
        return up, down

    # -- one check --------------------------------------------------------------
    def check(self) -> dict[str, Any]:
        now = self.clock()
        resources = self.api.cluster.resources.get()
        guests, nodes = self.build(resources)
        cpu_down: dict[int, Optional[float]] = {}
        for guest in guests.values():
            if LxcAutoscale.resolve_limits(self.config, guest) is None:
                continue
            guest.cpu.used, cpu_down[guest.id] = self.cpu_values(guest, now)
        seen = {g.id for g in guests.values()}
        for vmid in [v for v in self.samples if v not in seen]:  # stopped or removed
            self.samples.pop(vmid, None)
            self.seed.pop(vmid, None)
        actions = LxcAutoscale.run(self.api, guests, nodes, self.proxlb_config, self.dry_run, cpu_down, quiet=True)
        return LxcAutoscale.build_report(self.proxlb_config, guests, actions, self.dry_run)

    def loop(self, interval: int, out: Any = None, max_checks: Optional[int] = None) -> None:
        """Check every `interval` seconds and print one JSON line per check."""
        stream = out or sys.stdout
        interval = max(int(interval), 1)
        logger.info(f"LXC autoscale (live): checking every {interval} s, scale up on {self.config.cpu_window} s, "
                    f"scale down on {self.config.cpu_window_down} s CPU average"
                    + (" (dry-run)" if self.dry_run or self.config.dry_run else ""))
        checks = 0
        while max_checks is None or checks < max_checks:
            started = time.monotonic()
            try:
                report = self.check()
                stream.write(json.dumps({"autoscale": report, "t": int(self.clock())}, separators=(",", ":")) + "\n")
                stream.flush()
            except Exception as error:  # pylint: disable=broad-except
                logger.error(f"LXC autoscale (live): check failed: {error}")
            checks += 1
            if max_checks is not None and checks >= max_checks:
                break
            time.sleep(max(0.0, interval - (time.monotonic() - started)))
