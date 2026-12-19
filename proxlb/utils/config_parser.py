"""
The ConfigParser class handles the parsing of configuration file
from a given YAML file from any location.
"""

__author__ = "Florian Paul Azim Hoberg <gyptazy>"
__copyright__ = "Copyright (C) 2025 Florian Paul Azim Hoberg (@gyptazy)"
__license__ = "GPL-3.0"


import os
import sys
try:
    import yaml
    PYYAML_PRESENT = True
except ImportError:
    PYYAML_PRESENT = False
from enum import StrEnum
from typing import Any, Optional, assert_never
from pydantic import BaseModel, Field, PrivateAttr, ValidationError
from pathlib import Path
from proxlb.utils.logger import SystemdLogger


if not PYYAML_PRESENT:
    print("Error: The required library 'pyyaml' is not installed.")
    sys.exit(1)

import yaml  # noqa: F811 # keep for pyright

logger = SystemdLogger()


class TimeFormat(StrEnum):
    Hours = "hours"
    Minutes = "minutes"


class Config(BaseModel):

    class AffinityType(StrEnum):
        PositiveAffinity = "affinity"
        NegativeAffinity = "anti-affinity"

    class GuestType(StrEnum):
        Vm = "vm"
        Ct = "ct"

    class ProxmoxAPI(BaseModel):
        hosts: list[str]
        password: Optional[str] = Field(alias="pass", default=None)
        retries: int = 1
        ssl_verification: bool = True
        timeout: int = 1
        token_id: Optional[str] = None
        token_secret: Optional[str] = None
        username: str = Field(alias="user")
        wait_time: int = 1

    class ProxmoxCluster(BaseModel):
        class MaintenanceNodesSchedule(BaseModel):
            duration: int = Field(default=0, ge=0)
            pre_migration: int = Field(default=0, alias="pre-migration", ge=0)
            schedules: dict[str, list[str]] = Field(default_factory=dict)

        _maintenance_nodes_static: list[str] = PrivateAttr(default_factory=list)

        ignore_nodes: list[str] = []
        maintenance_nodes: list[str] = []
        maintenance_nodes_schedule: MaintenanceNodesSchedule = Field(default_factory=MaintenanceNodesSchedule)
        overprovisioning: bool = False

        def model_post_init(self, __context: Any) -> None:
            self._maintenance_nodes_static = list(dict.fromkeys(self.maintenance_nodes))

        def static_maintenance_nodes(self) -> list[str]:
            return list(self._maintenance_nodes_static)

    class Balancing(BaseModel):
        class Resource(StrEnum):
            Cpu = "cpu"
            Disk = "disk"
            Memory = "memory"

        class Mode(StrEnum):
            Assigned = "assigned"
            Psi = "psi"
            Used = "used"

        class Psi(BaseModel):
            class Pressure(BaseModel):
                pressure_full: float
                pressure_some: float
                pressure_spikes: float
            guests: dict["Config.Balancing.Resource", Pressure]
            nodes: dict["Config.Balancing.Resource", Pressure]

        class Pool(BaseModel):
            pin: Optional[list[str]] = None
            strict: bool = True
            type: Optional["Config.AffinityType"] = None

        balance_larger_guests_first: bool = False
        balance_types: list["Config.GuestType"] = []
        balanciness: int = 10
        cpu_overcommit: float = 2.0
        cpu_threshold: Optional[int] = None
        enable: bool = False
        enforce_affinity: bool = False
        enforce_pinning: bool = False
        ignore_guests: list[str] = []
        ignore_zfs_arc: bool = False
        live: bool = True
        # Move ignored guests off nodes in maintenance (opt-in, see #130).
        maintenance_overrides_ignore: bool = False
        max_job_validation: int = 1800
        max_node_inflow: Optional[int] = 1
        memory_threshold: Optional[int] = None
        disk_threshold: Optional[int] = None
        method: "Config.Balancing.Resource" = Resource.Memory
        method_weights: Optional[dict["Config.Balancing.Resource", float]] = None
        mode: Mode = Mode.Used
        node_resource_reserve: Optional[dict[str, dict["Config.Balancing.Resource", int]]] = None
        parallel: bool = False
        parallel_jobs: int = 5
        pools: Optional[dict[str, Pool]] = None
        psi: Optional[Psi] = None
        with_conntrack_state: bool = True
        with_local_disks: bool = True
        keep_local_disk_cts: bool = True

        def threshold(self, method: "Config.Balancing.Resource") -> Optional[int]:
            if method == self.Resource.Cpu:
                return self.cpu_threshold
            elif method == self.Resource.Disk:
                return self.disk_threshold
            elif method == self.Resource.Memory:
                return self.memory_threshold
            else:
                assert_never(method)

        def active_method_weights(self) -> Optional[dict["Config.Balancing.Resource", float]]:
            """
            Return the normalised weights of a combined balancing method, or None
            when a single `method` is used. Weights <= 0 are dropped; when no
            positive weight is left, the single `method` is used.
            """
            if not self.method_weights:
                return None
            weights = {resource: float(weight) for resource, weight in self.method_weights.items() if weight > 0}
            total = sum(weights.values())
            if total <= 0:
                return None
            return {resource: weight / total for resource, weight in weights.items()}

    class Service(BaseModel):

        class LogLevel(StrEnum):
            CRITICAL = "CRITICAL"
            DEBUG = "DEBUG"
            ERROR = "ERROR"
            INFO = "INFO"
            WARNING = "WARNING"

        class Delay(BaseModel):
            enable: bool = False
            format: TimeFormat = TimeFormat.Hours
            time: int = 1

            @property
            def seconds(self) -> int:
                return self.time * 3600 if self.format == TimeFormat.Hours else self.time * 60

            def __str__(self) -> str:
                return f"{self.time} {self.format}"

        class Schedule(BaseModel):
            format: TimeFormat = TimeFormat.Hours
            interval: int = 12

            @property
            def seconds(self) -> int:
                return self.interval * 3600 if self.format == TimeFormat.Hours else self.interval * 60

            def __str__(self) -> str:
                return f"{self.interval} {self.format}"

        daemon: bool = True
        enable_ha: bool = False
        delay: Delay = Delay()
        log_level: "Config.Service.LogLevel" = LogLevel.INFO
        schedule: Schedule = Schedule()

    class Solver(BaseModel):
        class Method(StrEnum):
            Cpu = "cpu"
            CpuPsi = "cpu_psi"
            CpuSmart = "cpu_smart"
            Disk = "disk"
            GlobalSmart = "global_smart"
            IoPsi = "io_psi"
            IoSmart = "io_smart"
            Memory = "memory"
            MemoryPsi = "memory_psi"
            MemorySmart = "memory_smart"

        class Mode(StrEnum):
            Active = "active"
            Shadow = "shadow"

        active_step_retries: int = 3
        enable: bool = False
        fallback_to_greedy: bool = True
        log_dir: str = "/var/log/proxlb/solver"
        # Overrides balancing.method for the solver only; None uses balancing.method.
        method: Optional[Method] = None
        mode: Mode = Mode.Shadow
        timeout_seconds: float = 30.0
        use_reservations: bool = True

    class LxcAutoscale(BaseModel):
        """
        Vertical autoscaling of LXC containers (CPU cores and memory), inspired by
        proxmox-lxc-autoscale. Opt-in per container (list, tier or tag).
        """
        class Limits(BaseModel):
            """Thresholds and limits; all optional in a tier, which falls back to `defaults`."""
            cpu_upper_threshold: Optional[float] = Field(default=None, ge=0, le=100)
            cpu_lower_threshold: Optional[float] = Field(default=None, ge=0, le=100)
            memory_upper_threshold: Optional[float] = Field(default=None, ge=0, le=100)
            memory_lower_threshold: Optional[float] = Field(default=None, ge=0, le=100)
            min_cores: Optional[int] = Field(default=None, ge=1)
            max_cores: Optional[int] = Field(default=None, ge=0)   # 0 = the cores of the node the container runs on
            min_memory: Optional[int] = Field(default=None, ge=16)      # MB
            max_memory: Optional[int] = Field(default=None, ge=16)      # MB, None = no limit besides the host
            core_min_increment: Optional[int] = Field(default=None, ge=1)
            core_max_increment: Optional[int] = Field(default=None, ge=1)
            memory_min_increment: Optional[int] = Field(default=None, ge=1)  # MB
            min_decrease_chunk: Optional[int] = Field(default=None, ge=1)    # MB
            scale_down: Optional[bool] = None
            scale_down_cpu: Optional[bool] = None   # False: never lower the cores (memory may still shrink)
            # Disk (rootfs): grown live, never shrunk (LXC volumes cannot shrink online).
            scale_disk: Optional[bool] = None
            disk_upper_threshold: Optional[float] = Field(default=None, ge=1, le=100)
            disk_target_threshold: Optional[float] = Field(default=None, ge=1, le=100)
            disk_min_increment: Optional[int] = Field(default=None, ge=1)    # GB
            max_disk: Optional[int] = Field(default=None, ge=1)              # GB

        class Tier(Limits):
            lxc_containers: list[int | str] = []

        enable: bool = False
        dry_run: bool = True
        tag: str = "plb_autoscale"
        lxc_containers: list[int | str] = []
        ignore_lxc: list[int | str] = []
        defaults: Limits = Field(default_factory=lambda: Config.LxcAutoscale.Limits(
            cpu_upper_threshold=80, cpu_lower_threshold=20,
            memory_upper_threshold=80, memory_lower_threshold=20,
            min_cores=1, max_cores=4, min_memory=512, max_memory=None,
            core_min_increment=1, core_max_increment=2,
            memory_min_increment=256, min_decrease_chunk=128, scale_down=True, scale_down_cpu=True,
            scale_disk=False, disk_upper_threshold=85, disk_target_threshold=70,
            disk_min_increment=2, max_disk=32,
        ))
        tiers: dict[str, Tier] = {}
        reserve_cpu_percent: float = Field(default=10, ge=0, le=90)
        reserve_memory_percent: float = Field(default=10, ge=0, le=90)
        # Free space kept on the storage of a container's rootfs when growing it.
        reserve_disk_percent: float = Field(default=10, ge=0, le=90)
        cooldown: int = Field(default=600, ge=0)
        # Seconds between live autoscale checks by proxlb-agent (0 = only with
        # the normal balancing runs). 1 = every second.
        interval: int = Field(default=0, ge=0)
        # Live mode: scale up on the CPU average of the last `cpu_window` seconds,
        # scale down only on the average of the last `cpu_window_down` seconds.
        cpu_window: int = Field(default=60, ge=1)
        cpu_window_down: int = Field(default=3600, ge=1)
        # OOM guard: read the node journals every `oom_check_interval` seconds
        # (needs Sys.Syslog); on an OOM kill in an autoscaled container add the
        # tag <tag>_no_ram_down and grow its memory by `oom_grow_percent` (0 = only tag).
        # The first scan looks back `oom_lookback` seconds.
        oom_guard: bool = True
        oom_check_interval: int = Field(default=30, ge=1)
        oom_grow_percent: int = Field(default=50, ge=0)
        oom_lookback: int = Field(default=86400, ge=0)
        # Safe scale-down: never below the peak usage (memory over `memory_peak_window`,
        # CPU over `cpu_peak_window`, from the RRD history) times the headroom; only
        # `cooldown_down` seconds after the last change and `min_uptime_down` seconds
        # after a (re)start; at most `down_step_percent` per step. A container that
        # has to grow within `flap_window` after a scale-down keeps that size as its
        # minimum for `flap_floor_duration` seconds.
        cooldown_down: int = Field(default=86400, ge=0)
        min_uptime_down: int = Field(default=86400, ge=0)
        down_step_percent: int = Field(default=50, ge=1, le=100)
        memory_peak_window: int = Field(default=604800, ge=0)
        memory_peak_headroom: float = Field(default=1.3, ge=1.0)
        cpu_peak_window: int = Field(default=86400, ge=0)
        cpu_peak_headroom: float = Field(default=1.25, ge=1.0)
        flap_window: int = Field(default=604800, ge=0)
        flap_floor_duration: int = Field(default=2592000, ge=0)
        state_file: str = "/var/lib/proxlb/lxc_autoscale.json"

    class PowerManagement(BaseModel):
        """
        Experimental power management (DPM): put eligible nodes into standby
        (shutdown) when the cluster load is low and wake them (Wake-on-LAN via
        the Proxmox API) when the load rises.
        """
        enable: bool = False
        dry_run: bool = True
        nodes: list[str] = []
        min_online_nodes: int = Field(default=2, ge=1)
        low_threshold: int = Field(default=40, ge=0, le=100)
        high_threshold: int = Field(default=75, ge=0, le=100)
        resources: list["Config.Balancing.Resource"] = Field(default_factory=lambda: [Config.Balancing.Resource.Memory, Config.Balancing.Resource.Cpu])
        cooldown: int = Field(default=3600, ge=0)
        drain_timeout: int = Field(default=3600, ge=0)
        wake_wait: int = Field(default=600, ge=0)
        state_file: str = "/var/lib/proxlb/power_management.json"

    proxmox_api: ProxmoxAPI
    proxmox_cluster: ProxmoxCluster = ProxmoxCluster()
    balancing: Balancing = Field(default_factory=Balancing)
    service: Service = Field(default_factory=Service)
    solver: Solver = Field(default_factory=Solver)
    power_management: PowerManagement = Field(default_factory=PowerManagement)
    lxc_autoscale: LxcAutoscale = Field(default_factory=LxcAutoscale)


class ConfigParser:
    """
    The ConfigParser class handles the parsing of a configuration file.

    Methods:
    __init__(config_path: str)

    test_config_path(config_path: Path) -> None
        Checks if the configuration file is present at the given config path.

    get_config() -> Dict[str, Any]
        Parses and returns the configuration data from the YAML file.
    """
    def __init__(self, config_path: Path):
        """
        Initializes the configuration file parser and validates the config file.
        """
        logger.debug("Starting: ConfigParser.")
        self.config_path = self.test_config_path(config_path)
        logger.debug("Finished: ConfigParser.")

    def test_config_path(self, config_path: Path) -> Path:
        """
        Checks if configuration file is present at given config path.
        """
        logger.debug("Starting: test_config_path.")

        if os.path.exists(config_path):
            logger.debug(f"The file {config_path} exists.")
        else:
            print(f"The config file {config_path} does not exist.")
            logger.critical(f"The config file {config_path} does not exist.")
            sys.exit(1)

        logger.debug("Finished: test_config_path.")
        return config_path

    def get_config(self) -> Config:
        """
        Parses and returns CLI arguments.
        """
        logger.debug("Starting: get_config.")
        logger.info(f"Using config path: {self.config_path}")

        try:
            with self.config_path.open(encoding="utf-8") as config_file:
                return Config(**yaml.load(config_file, Loader=yaml.FullLoader))
        except yaml.YAMLError as exception_error:
            msg = f"Error loading YAML file: {exception_error}"
            print(msg)
            logger.critical(msg)
            sys.exit(1)
        except (TypeError, ValidationError) as exception_error:
            msg = f"Error parsing {self.config_path}: {exception_error}"
            print(msg)
            logger.critical(msg)
            sys.exit(1)
