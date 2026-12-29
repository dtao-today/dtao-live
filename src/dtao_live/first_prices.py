"""The price at the start of each window for subnets that did not trade when the site was built: they have no window start in our tables.

The site build writes first_prices.json next to its site: {"<netuid>": {"reg": registration block, "30": rao, "180": rao, "start": {"30": block, "180": block}}}.
build_release.py puts it into the release. pages/live.py uses a price only when its block is still the start of the window. For a subnet that is older than
the window that start moves with every block: its price there comes from our own reads (pool_grid.py). So does that of a subnet the file doesn't have: one registered
after the site was built, and every one in an installation without a site. Without a price only the price change is missing."""
from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import addon
from .model import BLOCKS_PER_DAY, SubnetId

log = logging.getLogger("dtao.publish")
PACKED = Path(__file__).with_name("first_prices.json")
BUILDS = Path(__file__).resolve().parents[2] / "site"
Prices = dict[str, dict[str, Any]]


def newest(builds: Path = BUILDS) -> Path | None:
    """the file of the site build with the highest number (live027) in the project tree; the time of a file says nothing, older builds are written again at times"""
    return max((p for p in builds.glob("live*/first_prices.json") if p.parent.name[4:].isdigit()), key=lambda p: int(p.parent.name[4:]), default=None)


def load(packed: Path = PACKED, builds: Path = BUILDS) -> Prices:
    p = packed if packed.exists() else newest(builds)
    if p is None:
        log.warning("no first_prices.json: no price change for subnets that do not trade yet")
        return {}
    doc = json.loads(p.read_text())
    for n, x in doc.items():
        at = x.get("start")
        whole = [x.get("reg"), *(v for d in ("30", "180") if d in x or d in (at or {}) for v in (x.get(d), (at or {}).get(d)))]
        if not n.isdigit() or not isinstance(at, dict) or not all(type(v) is int and v > 0 for v in whole):
            raise ValueError(f"{p.name}: the entry of SN{n} is not {{reg, 30, 180, start: {{30, 180}}}} in whole numbers above 0")
    return doc


def of(prices: Prices, sids: Iterable[SubnetId], block: int, now: Mapping[int, Mapping[int, int]]) -> Prices:
    """the entries of these subnets; that of an earlier subnet with the same netuid is not used. now: days -> netuid -> price where the window starts (State.idle_starts)"""
    out = {}
    for s in sids:
        x = prices.get(str(s.netuid)) or {}
        if x.get("reg") != s.reg_block:
            x = {"reg": s.reg_block, "start": {}}
        read = {str(d): per[s.netuid] for d, per in now.items() if s.netuid in per}
        if start := x["start"] | {d: max(block - int(d) * BLOCKS_PER_DAY, s.reg_block) for d in read}:
            out[str(s.netuid)] = x | read | {"start": start}
    return out


addon.into(globals())
