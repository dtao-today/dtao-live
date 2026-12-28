"""New = under 60 days of trading, counted from the start of trading and not from the registration, and how many days that is, small under the word New"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

BLOCKS_PER_DAY, NEW_DAYS = 7200, 60


def opened(sub: Mapping[str, Any]) -> int:
    """the block trading opened at, never before the registration; while it has not opened: the registration"""
    reg = int(sub["sid"]["reg_block"])
    return max(reg, int(sub["activation"])) if sub.get("activation") is not None else reg


def days(block: int, sub: Mapping[str, Any]) -> int:
    """whole days since then"""
    return max(0, block - opened(sub)) // BLOCKS_PER_DAY


def young(block: int, sub: Mapping[str, Any]) -> bool:
    return days(block, sub) < NEW_DAYS
