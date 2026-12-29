"""What a stored value of Owner cut lock or Core flow was made with. The mark stands in the wallet list beside the value (kept_check.covers, epoch_check.covers), so an older release that
writes the row again takes it away by itself, and nothing has to be done on the way back.

A release that works out a stored value in another way, by a rule or by a repair, must have another number of the rules. After such an update no value of before is used for a new score: the
last scores stay with their time until the search, the hour and the scores are made again (HourlyChecks.of_older_rules, Service.score_hold)."""
from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .limits import RULES_VERSION, same_values

RULES, RELEASE = "rules", "release"
__all__ = ["RELEASE", "RULES", "RULES_VERSION", "UNMARKED", "marked", "ours", "rules_of", "same_values"]
UNMARKED = "7.4"                                 # 0.2.16 wrote no mark; what an older one made is behind its first hour
_folder = Path(__file__).resolve().parents[2].name                       # /opt/dtao-live/releases/0.2.17
OURS = _folder if re.fullmatch(r"\d+\.\d+\.\d+\w*", _folder) else ""


def marked(covers: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return None if covers is None else {**covers, RULES: RULES_VERSION, RELEASE: OURS}


def rules_of(covers: Mapping[str, Any] | None) -> str:
    return str((covers or {}).get(RULES) or UNMARKED)


def ours(covers: Mapping[str, Any] | None) -> bool:
    """was it worked out as today?"""
    return same_values(rules_of(covers))
