"""The slow price (SubtensorModule.SubnetMovingPrice, a moving average of about 30 days) once a day: at every block that is a multiple of 7,200. One transfer is
valued at the last such block before it; before the subnet's first price of its registration, at that first price. bootstrap.py reads the days of
the past, the service the later ones, one block a day (cycle.py), into the table slow_price. A value of 0 is never a price."""
from __future__ import annotations

import bisect
import gzip
import json
from collections.abc import Iterable, Mapping
from pathlib import Path

from .miner_facts import FACTS
from .reads import Link, PinnedReader, ReadError, key_netuid, pin_older

STEP = 7_200
FIRST = 4_924_800
ONE = 2**32                               # I96F32: raw bits / 2**32
PACKED = FACTS / "slow_prices.json.gz"          # not made by the bootstrap, which writes into the table; the tests have one


def days(lo: int, hi: int) -> range:
    """the price blocks in (lo, hi]"""
    return range((lo // STEP + 1) * STEP, hi + 1, STEP)


def packed(path: Path = PACKED) -> dict[int, dict[int, int]]:
    """block -> netuid -> raw price; without a file nothing: then the days are in the table"""
    if not path.exists():
        return {}
    doc = json.loads(gzip.decompress(path.read_bytes()))
    return {int(b): {int(n): int(v) for n, v in per.items()} for b, per in doc.items()}


class SlowPrices:
    def __init__(self, known: Mapping[int, Mapping[int, int]]) -> None:
        self._at: dict[int, tuple[list[int], list[int]]] = {}
        self.last = 0
        self.add(known)

    def add(self, more: Mapping[int, Mapping[int, int]]) -> None:
        by: dict[int, dict[int, int]] = {n: dict(zip(*x, strict=True)) for n, x in self._at.items()}
        for b, per in more.items():
            for n, v in per.items():
                if v > 0:
                    by.setdefault(n, {})[b] = v
        self._at = {n: (sorted(x), [x[b] for b in sorted(x)]) for n, x in by.items()}
        self.last = max([self.last, *more])

    def at(self, netuid: int, reg_block: int, block: int) -> float | None:
        """TAO per alpha for a transfer at `block`; None = no price of this registration is read yet, or the day before it is missing"""
        blocks, raw = self._at.get(netuid, ([], []))
        i = bisect.bisect_right(blocks, block) - 1
        if i < 0 or blocks[i] <= reg_block:
            i += 1                                       # before its first price: the first one
            if i >= len(blocks):
                return None
        elif block - blocks[i] >= STEP and block // STEP * STEP > reg_block:
            return None                                  # a day is missing: never an older price in its place
        return raw[i] / ONE


def read_day(link: Link, block: int, netuids: Iterable[int]) -> dict[int, int]:
    """netuid -> raw price at a price block; an empty or zero value counts only when a second connection says the same, and is then left out"""
    keys = {n: key_netuid("SubtensorModule", "SubnetMovingPrice", n) for n in netuids}
    r = PinnedReader(link, pin_older(link, block))
    got = r.storage(list(keys.values()))
    if empty := [k for k in keys.values() if not (got[k] or b"").strip(b"\0")]:
        if PinnedReader(link.second(), r.pin).storage(empty, again=True) != {k: got[k] for k in empty}:
            raise ReadError("two reads of the slow price differ")
    return {n: v for n, k in keys.items() if (v := int.from_bytes(got[k] or b"", "little", signed=True)) > 0}
