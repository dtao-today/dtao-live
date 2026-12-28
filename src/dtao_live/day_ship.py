"""Old days that the release brings for wallets linked by its new rules. What such a wallet mined and its share of the validator take can only be read where the state of those blocks
still is, at an archive; the release made these days before (tools/day_export.py) and brings them in one file, one member per subnet.

Nothing is written at the start: a stored day that covers a wallet nobody has linked would be made again without it. When an update finds that a stored day lacks a wallet that is
linked now, it looks here first, and an archive is asked only for what is still missing (cut_live.DailyChecks._shipped). A shipped day takes the place of the stored one only when it is
the same day of the same subnet, has the same chain facts, lacks nothing the stored day has, and covers more. No file, or a broken one: as if there were none.

The file also has the chain values that were read for the day that was open when it was made (v/<block>.json). A node that is no archive keeps some thousand blocks of old state: a host that gets the
release later finds in them what its node has lost by then."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import zipfile
from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, NamedTuple

from .class_change import WAS, WAS_LOCK
from .cut import LockEvent, Parts
from .cut_days import AGAIN, Who, uncovered
from .cut_gone import MARK
from .db.codec import pubkey
from .model import DayPart, SubnetId

log = logging.getLogger("dtao.day_ship")
PACKED = Path(__file__).with_name("day_parts.zip")               # <netuid>.json = {"reg": block, "days": [[from, to, parts], ..], "miners": [[coldkey, block, 0 or 1], ..]}
SAME = ("new_alpha", "owner_slot", "validator_slot", "mined")    # what a day says about the subnet, whoever is linked
KNOWN = (*SAME, "take", "locks", "pieces", "miner_tao", "withheld", "inc_owner_hotkey", "chain_buys_tao", "root_sells_tao")
Miners = dict[tuple[int, str, int], bool]                        # (netuid, wallet, block) -> was it a miner of the subnet then


def pack(path: Path, subnets: Iterable[tuple[SubnetId, Iterable[DayPart], Miners]], values: Mapping[int, Mapping[str, bytes | None]] | None = None) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_LZMA) as z:
        for sid, days, miners in subnets:
            doc = {"reg": sid.reg_block, "days": [[p.from_block, p.to_block, dict(p.parts)] for p in days], "miners": [[ck, b, int(x)] for (_n, ck, b), x in sorted(miners.items())]}
            z.writestr(zipfile.ZipInfo(f"{sid.netuid}.json"), json.dumps(doc, separators=(",", ":"), sort_keys=True), zipfile.ZIP_LZMA)
        for b, per in sorted((values or {}).items()):
            z.writestr(zipfile.ZipInfo(f"v/{b}.json"), json.dumps({k: x if x is None else x.hex() for k, x in per.items()}, separators=(",", ":"), sort_keys=True), zipfile.ZIP_LZMA)


def values(block: int, path: Path | None = None) -> dict[str, bytes | None]:
    """label -> what the chain said at this block (cut_values.py); {} = the file does not have the block"""
    path = path or PACKED
    try:
        if not has_block(block, path):
            return {}
        with zipfile.ZipFile(path) as z:
            return _hexed(z.read(f"v/{block}.json"))
    except Exception as e:  # noqa: BLE001
        log.warning("the shipped values of block %s cannot be used (%s: %s)", block, type(e).__name__, str(e)[:200])
        return {}


def has_block(block: int, path: Path | None = None) -> bool:
    path = path or PACKED
    return block in _blocks(path, path.stat().st_mtime_ns if path.exists() else 0)


@lru_cache(maxsize=2)
def _blocks(path: Path, changed: int) -> frozenset[int]:
    """the blocks the file has values of; a broken file has none, and is told of once"""
    if not changed:
        return frozenset()
    try:
        with zipfile.ZipFile(path) as z:
            return frozenset(int(n[2:-5]) for n in z.namelist() if n.startswith("v/"))
    except Exception as e:  # noqa: BLE001
        log.warning("%s cannot be used (%s: %s)", path.name, type(e).__name__, str(e)[:200])
        return frozenset()


def _day(sid: SubnetId, row: Any) -> DayPart:
    """raises on what is no day: a value that is neither a finite number nor null would stop the update of all subnets later"""
    a, b, parts = row
    if type(a) is not int or type(b) is not int or not sid.reg_block <= a < b:
        raise ValueError(f"no day: blocks {a} to {b}")
    for k, v in parts.items():
        if v is not None and (type(v) not in (int, float) or not math.isfinite(v)):
            raise ValueError(f"{k} is {v!r}"[:200])
        if k.startswith("lock_ev:"):
            LockEvent.parse(k, v)
    return DayPart(sid, a, b, dict(parts))


class Contents(NamedTuple):
    subnets: dict[int, tuple[int, int, int, frozenset[str]]]     # netuid -> (first block, last block, number of days, owner-side wallets that every one of its days covers)
    sha256: str
    blocks: tuple[int, int, int]                                  # (first, last, number) of the blocks with the values of the open day; (0, 0, 0) = none


def contents(path: Path | None = None) -> Contents:
    """what the file has, for the build of the release; raises when anything in it is missing or wrong, where the service goes on without it"""
    raw, out = (path or PACKED).read_bytes(), dict[int, tuple[int, int, int, frozenset[str]]]()
    with zipfile.ZipFile(BytesIO(raw)) as z:
        at = sorted(int(n[2:-5]) for n in z.namelist() if n.startswith("v/"))
        for b in at:
            _hexed(z.read(f"v/{b}.json"))
        for name in z.namelist():
            if name.startswith("v/"):
                continue
            doc = json.loads(z.read(name))
            sid = SubnetId(int(name.removesuffix(".json")), int(doc["reg"]))
            days = [_day(sid, x) for x in doc["days"]]
            if not days or any(p.to_block != q.from_block for p, q in zip(days, days[1:], strict=False)):
                raise ValueError(f"SN{sid.netuid}: no days, or a hole between them")
            _miners(sid, doc)
            out[sid.netuid] = days[0].from_block, days[-1].to_block, len(days), frozenset.intersection(*(_of(dict(p.parts), "covers:") for p in days))
    return Contents(out, hashlib.sha256(raw).hexdigest(), (at[0], at[-1], len(at)) if at else (0, 0, 0))


def _hexed(raw: bytes) -> dict[str, bytes | None]:
    return {str(k): None if x is None else bytes.fromhex(x) for k, x in json.loads(raw).items()}


def _miners(sid: SubnetId, doc: Mapping[str, Any]) -> Miners:
    for ck, _b, _x in doc["miners"]:
        pubkey(ck)                                                # raises on what is no address
    return {(sid.netuid, str(ck), int(b)): bool(x) for ck, b, x in doc["miners"]}


def shipped(sid: SubnetId, path: Path | None = None) -> tuple[dict[tuple[int, int], DayPart], Miners]:
    """(the days of the release for this subnet by their first and last block, what is known about the receivers of its payments)"""
    path = path or PACKED
    if not path.exists():
        return {}, {}
    try:
        with zipfile.ZipFile(path) as z:
            if f"{sid.netuid}.json" not in z.namelist():
                return {}, {}
            doc: dict[str, Any] = json.loads(z.read(f"{sid.netuid}.json"))
        if doc["reg"] != sid.reg_block:                           # another subnet had the netuid then
            return {}, {}
        miners, days, bad = _miners(sid, doc), dict[tuple[int, int], DayPart](), list[str]()
        for row in doc["days"]:
            try:
                p = _day(sid, row)
                days[p.from_block, p.to_block] = p
            except Exception as e:  # noqa: BLE001 - a bad value costs its own day
                bad.append(f"{type(e).__name__}: {str(e)[:100]}")
        if bad:
            log.warning("%s shipped days of SN%s cannot be used (%s); an archive is asked for them", len(bad), sid.netuid, bad[0])
        return days, miners
    except Exception as e:  # noqa: BLE001 - whatever is wrong with the file: the days are read from an archive then, as without it
        log.warning("the shipped days of SN%s cannot be used (%s: %s); an archive is asked for them", sid.netuid, type(e).__name__, str(e)[:200])
        return {}, {}


def better(days: Iterable[DayPart], ours: dict[tuple[int, int], DayPart], who: Who) -> list[DayPart]:
    """the shipped days that take the place of stored ones for the links of now"""
    out = []
    for old in days:
        if not (lacks := uncovered(old, who)[0]) or (new := ours.get((old.from_block, old.to_block))) is None:
            continue
        got = joined(old, new, who)
        if got is not None and uncovered(got, who)[0] < lacks:
            out.append(got)
    return out


def _of(parts: Parts, *heads: str) -> frozenset[str]:
    return frozenset(k[len(h):] for h in heads for k, v in parts.items() if v and k.startswith(h))


def _known(p: Parts) -> dict[str, float | int]:
    return {k: v for k, v in p.items() if k.split("@")[0] in KNOWN and v is not None}


def joined(old: DayPart, new: DayPart, who: Who) -> DayPart | None:
    """the shipped day with what only the stored one has of the wallets linked now; None = the stored day stays. A linked wallet that is not on the owner side can be joined in: what is
    known about it are its locks, and its payouts are worked out again from our events. An owner-side wallet cannot: its part of the validator take is one sum with that of the others.
    A wallet whose link has ended is no reason to keep the stored day: nothing of it counts any more (0.2.8 has days with wallets that the rules of 0.2.9 let go). Should it be linked
    again, its old days are read as for any new link. The payouts are worked out again from our own events, whatever release made the file"""
    a, b = dict(old.parts), dict(new.parts)
    if (b.get("mined") is not None and sum(float(v or 0) for k, v in b.items() if k.startswith(("mined:", "mined_unknown"))) > float(b["mined"] or 0) * (1 + 1e-9) + 1000):
        return None                                               # a reward under two names: up to release 0.2.13 on SN68 and SN89
    if b.get(MARK) and not a.get(MARK) or _known(a).keys() - _known(b).keys():
        return None
    if any(not math.isclose(float(a[k] or 0), float(b[k] or 0), rel_tol=1e-6, abs_tol=2) for k in SAME if a.get(k) is not None):
        return None
    if (_of(a, "covers:", WAS) - _of(b, "covers:", WAS)) & who.read:
        return None
    if not (more := (_of(a, "covers_lock:", WAS_LOCK) - _of(b, "covers_lock:", WAS_LOCK)) & who.everyone):
        return replace(new, parts=b | {AGAIN: 1})
    return None if (add := _theirs(a, b, more)) is None else replace(new, parts=b | add | {AGAIN: 1})


def _theirs(a: Parts, b: Parts, more: Collection[str]) -> Parts | None:
    """what the stored day `a` says about the linked wallets `more`, marked as left out for a while: so the day is made again with them, without a chain read (class_change.py)"""
    out: Parts = {WAS_LOCK + ck: 1 for ck in more}
    seen = {(e.block, e.idx, e.kind) for k, v in b.items() if k.startswith("lock_ev:") for e in [LockEvent.parse(k, v)]}
    for k, v in a.items():
        head, *rest = k.split(":")
        if k in b or not rest:
            continue
        if head == "lock_ev":
            e = LockEvent.parse(k, v)
            if {e.coldkey, e.to} & set(more):
                if (e.block, e.idx, e.kind) in seen:               # one act in two forms: which one is right for all wallets together is not for us to say
                    return None
                out[k] = v
        elif rest[0].split("@")[0] in more and head in ("mined", "inc", "lock", "lock_mode", "lock_start_perm", "lock_start_rel", "lock_start_mode"):
            out[k] = v
    if b.get("mined_unknown") is not None:
        out["mined_unknown"] = max(float(b["mined_unknown"] or 0) - sum(float(v or 0) for k, v in out.items() if k.startswith("mined:")), 0.0)
    return out
