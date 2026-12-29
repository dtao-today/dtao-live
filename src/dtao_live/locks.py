"""Every lock of a block (RULES 4.1): the Lock map, the locks behind buy-longs, and the chain's own totals per hotkey as a check on both.

Two answers that are empty or cut short in the same way would look like "no lock". So the locks of each hotkey are added up and compared with HotkeyLock and
DecayingHotkeyLock, which the chain keeps by itself and which include pledged locks. A subnet whose sums differ has no lock value at that block."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from .model import RAO, LockPoint
from .reads import Lost, PinnedReader, ReadError, account, integer, key_account, lock_now, plain, prefix, rules, ss58

ROUNDING = 10**6                                      # 0.001 alpha, or 1e-6 of the total: every change of a total rounds once


@dataclass
class Locks:
    rows: dict[int, list[LockPoint]]                  # netuid -> every lock, value at the block
    wrong: dict[int, str] = field(default_factory=dict)      # netuid -> how its locks differ from the chain's totals


def read_locks(r: PinnedReader) -> Locks:
    """Lock + DecayingLock maps and the locks behind buy-longs, valued at the block (RULES 4.1). A coldkey's lock is permanent only when DecayingLock
    says false."""
    rows, modes = r.map("SubtensorModule", "Lock"), r.map("SubtensorModule", "DecayingLock")
    if not rows or not modes:
        raise ReadError(f"lock maps empty at {r.pin.block} (Lock {len(rows)}, DecayingLock {len(modes)})")
    tau = integer(r.link.do("UnlockRate", lambda s: s.query("SubtensorModule", "UnlockRate", block_hash=r.pin.hash),
                            lambda v: None if plain(v) else "zero"), "UnlockRate")
    decays = {(account(k[0]), integer(k[1], "netuid")): bool(plain(v)) for k, v in modes}
    every, odd = [], dict[int, str]()
    for k, v in rows:                                       # one odd lock is the matter of its own subnet
        n = integer(k[1], "netuid")
        try:
            every.append(((account(k[0]), n, account(k[2])), integer(v["locked_mass"], "locked_mass"), integer(v["last_update"], "last_update"), False))
        except (KeyError, TypeError, ReadError) as e:
            odd.setdefault(n, f"a lock has another form: {type(e).__name__} {str(e)[:100]}")
    if not every:
        raise Lost(f"no lock can be read: {next(iter(odd.values()))}")
    every += [((ck, n, hk), mass, last, True) for (n, ck), (hk, mass, last) in read_pledged(r).items()]
    out: dict[tuple[str, int, str], LockPoint] = {}
    for (ck, n, hk), mass, last, pledged in every:
        if not 0 < last <= r.pin.block:
            odd.setdefault(n, f"lock of {ck} on {n}: last_update {last}")
            continue
        perpetual = decays.get((ck, n), True) is False
        now = lock_now(mass, perpetual, r.pin.block - last, tau)
        if now:
            x = out.get((ck, n, hk), LockPoint(ck, hk, 0, 0))
            out[ck, n, hk] = LockPoint(ck, hk, x.locked + now, x.releasing + (0 if perpetual else now), x.pledged + (now if pledged else 0))
    by: dict[int, list[LockPoint]] = defaultdict(list)
    for (_ck, n, _hk), x in sorted(out.items()):
        by[n].append(x)
    return Locks(dict(by), compare_totals(by, read_totals(r, tau)) | odd)


def read_pledged(r: PinnedReader) -> dict[tuple[int, str], tuple[str, int, int]]:
    """(netuid, coldkey) -> (hotkey, mass, last update) of the locks that back a buy-long. Since runtime 601 such a lock leaves the Lock map for
    Lending.BuyLongLockedCollateral, without an event, and stays a lock (RULES 10.21). Read raw: key = netuid, blake2 16 + coldkey; value = hotkey,
    mass u64, conviction 16 bytes, last_update u64. An older runtime has no such map: empty, as a second connection must say too."""
    pallet, item = "Lending", "BuyLongLockedCollateral"
    keys = r.keys(pallet, item)
    if not keys and PinnedReader(r.link.second(), r.pin).keys(pallet, item):
        raise ReadError(f"{item}: empty, but a second connection has entries")
    got, out = r.storage(keys) if keys else {}, {}
    for k in keys:
        raw, v = bytes.fromhex(k[2:]), got[k]
        if len(raw) != 82 or v is None or len(v) != 64:
            raise ReadError(f"{item} has another form: key {len(raw)} bytes, value {None if v is None else len(v)}")
        out[int.from_bytes(raw[32:34], "little"), ss58(raw[50:82])] = ss58(v[:32]), int.from_bytes(v[32:40], "little"), int.from_bytes(v[56:64], "little")
    return out


def pledged_now(r: PinnedReader) -> dict[tuple[int, str], int]:
    """(netuid, coldkey) -> what is still locked at the block of the lock behind its buy-long, the same number as in read_locks. Three calls: for the price step, which reads no other lock"""
    rows, rate = read_pledged(r), prefix("SubtensorModule", "UnlockRate")
    mode = {(n, ck): key_account("DecayingLock", ck) + n.to_bytes(2, "little").hex() for n, ck in rows}
    got = r.storage([*mode.values(), rate])
    tau = integer(int.from_bytes(got[rate] or b"", "little") or rules().LOCK_TAU, "UnlockRate")                      # absent = the value the chain was built with
    return {k: lock_now(mass, got[mode[k]] is not None and not any(got[mode[k]] or b""), r.pin.block - last, tau) for k, (_hk, mass, last) in rows.items()}


def read_totals(r: PinnedReader, tau: int) -> dict[tuple[int, str], int]:
    """(netuid, hotkey) -> rao locked on it at the block, by the chain's own books"""
    out: dict[tuple[int, str], int] = defaultdict(int)
    for item in ("HotkeyLock", "DecayingHotkeyLock"):
        keys = r.keys("SubtensorModule", item)
        got = r.storage(keys) if keys else {}
        for k in keys:
            raw, v = bytes.fromhex(k[2:]), got[k]
            if len(raw) != 82 or v is None or len(v) != 32:
                raise ReadError(f"{item} has another form: key {len(raw)} bytes, value {None if v is None else len(v)}")
            since = r.pin.block - int.from_bytes(v[24:], "little")
            out[int.from_bytes(raw[32:34], "little"), ss58(raw[50:82])] += int(lock_now(int.from_bytes(v[:8], "little"), item == "HotkeyLock", since, tau))
    return dict(out)


def compare_totals(rows: dict[int, list[LockPoint]], totals: dict[tuple[int, str], int]) -> dict[int, str]:
    """netuid -> the first hotkey whose locks do not add up"""
    mine: dict[tuple[int, str], int] = defaultdict(int)
    for n, points in rows.items():
        for x in points:
            mine[n, x.hotkey] += x.locked
    out: dict[int, str] = {}
    for n, hk in sorted(_differ(mine.keys() | totals.keys(), mine, totals)):
        d = totals.get((n, hk), 0) - mine.get((n, hk), 0)
        out.setdefault(n, f"locks on {hk}: the chain's total is {abs(d) / RAO:,.3f} {'more' if d > 0 else 'less'} than the locks read")
    return out


def _differ(keys: Iterable[tuple[int, str]], mine: dict[tuple[int, str], int], totals: dict[tuple[int, str], int]) -> Iterable[tuple[int, str]]:
    return (k for k in keys if abs(totals.get(k, 0) - mine.get(k, 0)) > max(ROUNDING, 1e-6 * totals.get(k, 0)))
