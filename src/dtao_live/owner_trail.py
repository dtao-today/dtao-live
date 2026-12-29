"""What the trail of the owner's alpha (RULES 10.3, ledger.py) needs from the time before our own events begin, as the release brings it along (owner_trail.json.xz). Read only, nothing of it
goes into the database: so there is nothing to undo on a way back, and nothing to fill at the first start. After `facts_to` everything comes from the stored events and from chain reads.

The file: {"schema": 1, "full_from": block, "facts_to": block, "rewards": [first, last block], "accounts": [64 hex, ..], "miner_fact": [[netuid, wallet, block, alpha, had a UID 0/1], ..],
"reward": [[netuid, block, [alpha per uid, ..]], ..], "holder": [[netuid, uid, from, to, hotkey], ..], "stake": [[netuid, wallet, block, alpha], ..], "pool": [[netuid, block, tao, alpha], ..],
"linked": [[netuid, reg_block, wallet, from, change, a key of the owner himself 0/1], ..], "former": [[netuid, reg_block, from_block, to_block, {name: value}], ..]}; amounts in rao, accounts as their place in `accounts`."""
from __future__ import annotations

import functools
import json
import lzma
from array import array
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .model import DayPart, SubnetId
from .reads import ss58

PACKED = Path(__file__).with_name("owner_trail.json.xz")
SCHEMA = 1


@dataclass(frozen=True)
class Trail:
    full_from: int                                                 # ledger.REWARDS_FROM: from this block on the reward events cover the 216,000 blocks before a transfer
    facts_to: int                                                  # every transfer up to this block to a wallet that had a UID, or that had mined in the 216,000 blocks before, is in `facts`
    rewards_from: int
    rewards_to: int
    facts: Mapping[tuple[int, str, int], tuple[int, bool]]         # (netuid, wallet, block of a transfer to it) -> (rao it mined in the 216,000 blocks before; 0 before full_from, had it a UID)
    rewards: Mapping[int, Sequence[tuple[int, Sequence[int]]]]     # netuid -> (block, rao per uid), in order of the blocks
    holders: Mapping[tuple[int, str], Sequence[tuple[int, int, int | None]]]  # (netuid, hotkey) -> (uid, from block, to block or None: until a later event), those that ended after rewards_from
    stakes: Mapping[tuple[int, str, int], int]                     # (netuid, wallet, block) -> what it held on the subnet: wallets that left the owner side
    pools: Mapping[tuple[int, int], tuple[int, int]]               # (netuid, block) -> (TAO, alpha): before a deposit at an exchange
    linked: Mapping[SubnetId, Sequence[tuple[str, int, int, bool]]]  # wallets of a former owner that no event names: (wallet, from, block of the owner change, his own key: True, one he controlled: False)
    former: Mapping[SubnetId, Sequence[DayPart]]                   # what a former owner's keys add to the old days of a subnet


@functools.lru_cache(maxsize=1)
def load(path: Path = PACKED) -> Trail:
    """raises ValueError when the file is not whole: a release without it cannot work out Owner flow, and must not start as if nobody had mined"""
    try:
        return parse(json.loads(lzma.decompress(path.read_bytes())))
    except (OSError, lzma.LZMAError, KeyError, TypeError, IndexError, OverflowError) as e:
        raise ValueError(f"{path.name} cannot be used: {type(e).__name__}: {str(e)[:200]}") from e


def parse(doc: Mapping[str, Any]) -> Trail:
    if doc["schema"] != SCHEMA:
        raise ValueError(f"owner_trail: schema {doc['schema']}, this release reads {SCHEMA}")
    names = [ss58(bytes.fromhex(x)) for x in doc["accounts"]]
    lo, hi = doc["rewards"]
    rewards: dict[int, list[tuple[int, Sequence[int]]]] = defaultdict(list)
    for n, block, x in doc["reward"]:
        if not lo <= block <= hi:
            raise ValueError("owner_trail: a reward outside its range of blocks")
        rewards[n].append((block, array("Q", x)))                # 8 bytes a number: there are four million. A fraction or a negative number is refused here too
    holders: dict[tuple[int, str], list[tuple[int, int, int | None]]] = defaultdict(list)
    for n, uid, a, b, hk in doc["holder"]:
        holders[n, names[hk]].append((uid, a, b))
    linked: dict[SubnetId, list[tuple[str, int, int, bool]]] = defaultdict(list)
    for n, reg, ck, a, b, key in doc["linked"]:
        linked[SubnetId(n, reg)].append((names[ck], a, b, bool(key)))
    former: dict[SubnetId, list[DayPart]] = defaultdict(list)
    for n, reg, a, b, parts in doc["former"]:
        sid = SubnetId(n, reg)
        former[sid].append(DayPart(sid, a, b, parts))
    return Trail(int(doc["full_from"]), int(doc["facts_to"]), lo, hi, _once("miner_fact", (((n, names[ck], b), (_whole(x), bool(uid))) for n, ck, b, x, uid in doc["miner_fact"])),
                 {n: tuple(sorted(x)) for n, x in rewards.items()}, dict(holders), _once("stake", (((n, names[ck], b), _whole(x)) for n, ck, b, x in doc["stake"])),
                 _once("pool", (((n, b), (_whole(t), _whole(x))) for n, b, t, x in doc["pool"])), dict(linked), {k: tuple(sorted(v, key=lambda p: p.from_block)) for k, v in former.items()})


def _once[K, V](what: str, rows: Iterable[tuple[K, V]]) -> dict[K, V]:
    out: dict[K, V] = {}
    for k, v in rows:
        if k in out:
            raise ValueError(f"owner_trail: {what} has two rows for {k}")
        out[k] = v
    return out


def _whole(x: Any) -> int:
    if not isinstance(x, int) or isinstance(x, bool) or x < 0:
        raise ValueError(f"owner_trail: {x!r} is no amount in rao")
    return x
