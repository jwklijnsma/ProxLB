"""
The -a / --autoscale-only flag of the ProxLB command line.
"""

__license__ = "GPL-3.0"


import sys
from unittest.mock import patch

from proxlb.utils.cli_parser import CliParser
from proxlb.utils.config_parser import Config


def _parse(*args: str):  # type: ignore[no-untyped-def]
    with patch.object(sys, "argv", ["proxlb", *args]):
        return CliParser().parse_args()


def test_autoscale_only_flag() -> None:
    assert _parse("-a", "-j").autoscale_only is True
    assert _parse("--autoscale-only").autoscale_only is True
    assert _parse("-j").autoscale_only is False


def test_autoscale_interval_default_and_value() -> None:
    assert Config.LxcAutoscale().interval == 0
    assert Config.LxcAutoscale.model_validate({"interval": 60}).interval == 60
