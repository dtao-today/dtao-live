"""Two lists of chain facts the control signs need and our own events do not show: which wallets registered on a subnet (as miner or validator) soon after their first TAO, and which miners got a large
part of a subnet's rewards. bootstrap.py makes them from the registration events and the daily rewards.

They say what happened, for every wallet of the chain that meets the number, whoever it belongs to: whether a wallet is the owner's is decided in signs.py, from the
transfers of the owner's keys. What happens after `to_block` is not in them: such a miner is found when the lists are made again (`bootstrap miners`), and until then it is no link."""
from __future__ import annotations

import gzip
import json
import os
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import NamedTuple

from . import addon, past
from .model import SubnetId

FACTS = Path(os.environ.get("DTAO_FACTS") or Path(__file__).resolve().parents[2] / "facts")      # what bootstrap.py wrote
PACKED = FACTS / "miner_facts.json.gz"
WITHIN = 216_000                                 # blocks (30 days) between a wallet's first TAO and its registration
BIG = 0.10                                       # part of the miner rewards of a subnet
DAYS = 180                                       # over this time


class Facts(NamedTuple):
    from_block: int
    to_block: int
    registered: Mapping[SubnetId, Mapping[str, int]]          # subnet -> wallet -> block of its first registration there after its first TAO, within WITHIN blocks of it
    big: Mapping[SubnetId, frozenset[str]]                    # subnet -> wallets that mined BIG or more of the rewards in the DAYS before to_block


def from_doc(d: Mapping[str, object]) -> Facts:
    subnets = d["subnets"]
    assert isinstance(subnets, dict) and isinstance(d["from_block"], int) and isinstance(d["to_block"], int)
    sid = {n: SubnetId(int(n), x["reg_block"]) for n, x in subnets.items()}
    return Facts(d["from_block"], d["to_block"], {sid[n]: dict(x["registered"]) for n, x in subnets.items()}, {sid[n]: frozenset(x["big"]) for n, x in subnets.items()})


@cache
def load() -> Facts:
    """a missing or empty list stops the service: it never means "nobody" """
    if not PACKED.exists():
        raise SystemExit(f"STOP: {PACKED} is missing: run the bootstrap (INSTALL.md), or set DTAO_FACTS to its folder")
    f = from_doc(json.loads(gzip.decompress(PACKED.read_bytes())))
    if past.short() is None and (not any(f.registered.values()) or not any(f.big.values())):
        raise SystemExit(f"STOP: {PACKED.name} names no miners")
    return f


addon.into(globals())
