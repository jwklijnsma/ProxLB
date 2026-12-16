"""Containers with a node-local disk must stay on their node."""
from typing import Any
from unittest.mock import MagicMock

from proxlb.models.guests import Guests
from proxlb.utils.config_parser import Config


def _cfg(keep: bool = True) -> Any:
    cfg = MagicMock()
    cfg.balancing.keep_local_disk_cts = keep
    return cfg


def _api(config: dict[str, str]) -> Any:
    api = MagicMock()
    api.nodes.return_value.lxc.return_value.config.get.return_value = config
    return api


def test_local_storages_excludes_shared() -> None:
    api = MagicMock()
    api.storage.get.return_value = [
        {"storage": "local-lvm", "type": "lvmthin"},
        {"storage": "nfs1", "type": "nfs"},
        {"storage": "ceph", "type": "rbd"},
        {"storage": "dirshared", "type": "dir", "shared": 1},
        {"storage": "zfs", "type": "zfspool"},
    ]
    assert Guests.get_local_storages(api) == {"local-lvm", "zfs"}


def test_rootfs_on_local_storage_is_kept() -> None:
    api = _api({"rootfs": "local-lvm:vm-100-disk-0,size=8G"})
    assert Guests.ct_has_local_disk(api, "node04", 100, "ct", {"local-lvm"}, _cfg())


def test_mountpoint_and_bind_mount_are_kept() -> None:
    api = _api({"rootfs": "ceph:vm-1-disk-0,size=8G", "mp0": "zfs:subvol-1-disk-1,mp=/data"})
    assert Guests.ct_has_local_disk(api, "node04", 1, "ct", {"zfs"}, _cfg())
    api = _api({"rootfs": "ceph:vm-1-disk-0,size=8G", "mp0": "/srv/media,mp=/media"})
    assert Guests.ct_has_local_disk(api, "node04", 1, "ct", set(), _cfg())


def test_shared_only_ct_may_move() -> None:
    api = _api({"rootfs": "ceph:vm-1-disk-0,size=8G"})
    assert not Guests.ct_has_local_disk(api, "node04", 1, "ct", {"local-lvm"}, _cfg())


def test_option_off_never_pins() -> None:
    api = _api({"rootfs": "local-lvm:vm-100-disk-0,size=8G"})
    assert not Guests.ct_has_local_disk(api, "node04", 100, "ct", {"local-lvm"}, _cfg(False))


def test_config_default_enabled() -> None:
    assert Config.Balancing.model_fields["keep_local_disk_cts"].default is True
