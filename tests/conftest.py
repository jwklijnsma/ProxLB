"""
Shared test fixtures.
"""

__license__ = "GPL-3.0"


from typing import Iterator

import pytest

from proxlb.models.lxc_autoscale import LxcAutoscale


@pytest.fixture(autouse=True)
def _reset_autoscale_caches() -> Iterator[None]:
    """Class-level caches of the LXC autoscaling must not leak between tests."""
    LxcAutoscale._peak_cache.clear()
    yield
    LxcAutoscale._peak_cache.clear()
