"""The old days of a wallet that became owner-side just now, without reading every epoch again.

What such a wallet adds to a day is what its hotkeys mined there and its share of what the owner side's validators kept: share / pool x (childkey take - own
take), epoch by epoch (cut.take_parts). The second factor does not depend on the wallet; days made since 0.2.9 keep it ("rate:<owner>:<hotkey>@<block>"), an older
day is read once. Its share only moves when the wallet itself does something. So for a plain wallet a few reads at its own acts are enough.

Plain is checked, never assumed; everybody else goes the full way (cut_days.extend_day):
  - it owns no hotkey at both ends of the time, was in no coldkey swap, and every hotkey it ever had stake on has the same owner at both ends, not the wallet.
    A hotkey can be given up (`disassociate_hotkey`) and we keep no event of it: then its owner is gone, and the wallet is not plain
  - its share is the same right after each of its acts and right before the next one. Miner income, auto-stake, takes and hotkey swaps all move it in between
  - the day has the validator take of that hotkey under the same owner. The days of the first load (snapshot of 0.2.8) name the owner's key of today, also for the
    time before his coldkey swap: the wallet's term was then left out without a word (SN117, found on 24 Dec by comparing with full reads)"""
from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .cut import Parts
from .cut_reads import Plan, grid, mids, parent_labels, take_labels
from .model import DayPart, SubnetId

if TYPE_CHECKING:
    from .cut_days import Day, World

MOST_ACTS = 200                                 # a wallet with more acts than this in the time costs as much as the full way
Late = tuple[SubnetId, int, int]


@dataclass(frozen=True)
class Plain:
    """the stake shares of one plain wallet on the owner side's hotkeys: hotkey -> (its owner, [(first block, share), ..])"""
    shares: Mapping[str, tuple[str, Sequence[tuple[int, float]]]]

    def at(self, hotkey: str, block: int) -> float:
        out = 0.0
        for first, share in self.shares[hotkey][1]:
            if first > block:
                break
            out = share
        return out


def acts(w: World, sid: SubnetId, ck: str) -> tuple[list[int], set[str], bool]:
    """(blocks of every stored event that names the wallet on the subnet, the hotkeys in them, was it in a swap)"""
    blocks, hotkeys, swapped = set[int](), set[str](), any(ck in (x, y) for _b, x, y in w.events.swaps())
    for block, hks, swap in w.events.acts_of(sid, ck):
        blocks.add(block)
        hotkeys |= hks
        swapped |= swap
    return sorted(blocks), hotkeys, swapped


def pieces(blocks: Iterable[int], lo: int, hi: int) -> list[tuple[int, int]]:
    """the stretches of [lo, hi] in which the wallet did nothing: each from the block of an act to the block before the next"""
    cuts = [lo, *sorted({b for b in blocks if lo < b <= hi})]
    return [(a, b - 1) for a, b in zip(cuts, [*cuts[1:], hi + 1], strict=True)]


def plans(w: World, late: Sequence[Late], parts: Mapping[tuple[SubnetId, int], DayPart], new: Mapping[Late, Collection[str]]) -> Iterator[Plan]:
    """what to read, each plan after the answers of the one before; fills w.plain: netuid -> wallet -> Plain. `new` = day -> the owner-side wallets it was made without"""
    span: dict[tuple[SubnetId, str], tuple[int, int]] = {}
    for x in late:
        for ck in new[x]:
            lo, hi = span.get((x[0], ck), (x[1], x[2]))
            span[x[0], ck] = min(lo, x[1]), max(hi, x[2])
    ends = {k: (grid(lo, hi)[0], hi) for k, (lo, hi) in span.items()}
    seen = {k: acts(w, *k) for k in span}
    yield _plan((x, f"{k}|{ck}") for (_s, ck), at in ends.items() for x in at for k in ("OH", "STH"))
    v = w.values
    maybe = {k: {hk for x in at for hk in v.accounts(x, f"STH|{k[1]}")} | seen[k][1] for k, at in ends.items() if not seen[k][2] and not any(v.owned(x, k[1]) for x in at)}
    yield _plan((x, f"POW|{hk}") for k, hks in maybe.items() for x in ends[k] for hk in hks)
    runs: dict[tuple[SubnetId, str], tuple[dict[str, str], list[tuple[int, int]]]] = {}
    for k, hks in maybe.items():
        (s, ck), at = k, ends[k]
        owner = {hk: [v.account(x, f"POW|{hk}") for x in at] for hk in hks}
        run = pieces(seen[k][0], *at)
        if len(run) <= MOST_ACTS and all(a is not None and a == b != ck for a, b in owner.values()):
            runs[k] = {hk: str(a) for hk, (a, _b) in owner.items() if a in w.who_at(s.netuid, *span[k]).read}, run
    yield _plan((x, f"SH|{s.netuid}|{hk}|{ck}") for (s, ck), (hks, run) in runs.items() for hk in hks for y in run for x in y)
    for (s, ck), (hks, run) in runs.items():
        n = s.netuid
        got = {hk: [(a, v.share(a, f"SH|{n}|{hk}|{ck}"), v.share(b, f"SH|{n}|{hk}|{ck}")) for a, b in run] for hk in hks}
        if all(x == y for rows in got.values() for _a, x, y in rows):
            w.plain.setdefault(n, {})[ck] = Plain({hk: (hks[hk], [(a, x) for a, x, _y in rows]) for hk, rows in got.items()})
    doubt = {(x, hk) for x in late if is_plain(w, x, new[x]) for _ck, hk, owner in _held(w, x, new[x]) if f"take:{owner}" not in parts[x[0], x[1]].parts}
    yield _plan((y, f"AD|{x[0].netuid}|{hk}") for x, hk in doubt for y in _points(x))
    w.other_name |= {(x[0], x[1]) for x, hk in doubt if any(v.num(y, f"AD|{x[0].netuid}|{hk}") for y in _points(x))}
    yield _plan((y, f"CK|{x[0].netuid}|{hk}") for x in late if is_plain(w, x, new[x]) and _no_take(parts[x[0], x[1]])
                for hk, _owner in _unread(w, x, parts[x[0], x[1]], new[x]) for y in w.points(*_nab(x)))
    need = [(x, hk) for x in late if is_plain(w, x, new[x]) for hk in sorted(_unknown(w, x, parts[x[0], x[1]], new[x]))]
    yield _plan((x, lb) for (s, a, b), hk in need for x in w.points(s.netuid, a, b) for lb in take_labels(s.netuid, [hk], ()))
    more = {(x, hk): w.day(*x).exact(hk) for x, hk in need}
    yield _plan(w.optional((y, lb) for (x, hk), ys in more.items() for y in ys for lb in take_labels(x[0].netuid, [hk], ())))
    parents = {(x, hk): w.parents(x[0].netuid, hk, [*w.points(*_nab(x)), *ys]) for (x, hk), ys in more.items()}
    yield _plan([*((y, lb) for (x, _hk), ps in parents.items() if ps for y in w.points(*_nab(x)) for lb in parent_labels(x[0].netuid, ps)),
                 *w.optional((y, lb) for k, ps in parents.items() if ps for y in more[k] for lb in parent_labels(k[0][0].netuid, ps))])


def is_plain(w: World, x: Late, new: Collection[str]) -> bool:
    """can the day be extended the cheap way: all its new owner-side wallets are plain, and it names the hotkeys' owners as the chain does"""
    return bool(new) and (x[0], x[1]) not in w.other_name and set(new) <= w.plain.get(x[0].netuid, {}).keys()


def _nab(x: Late) -> tuple[int, int, int]:
    return x[0].netuid, x[1], x[2]


def _points(x: Late) -> list[int]:
    """enough to see whether a hotkey earned under an owner the day does not name: the day itself looks behind every epoch (cut_days.Day.looked) and names whoever earned"""
    return [x[1], *mids(x[1], x[2]), x[2]]


def _held(w: World, x: Late, new: Collection[str]) -> Iterator[tuple[str, str, str]]:
    """(wallet, hotkey, its owner) with a share at some epoch of the day"""
    s, a, b = x
    for ck in sorted(new):
        p = w.plain[s.netuid][ck]
        yield from ((ck, hk, owner) for hk, (owner, _rows) in sorted(p.shares.items()) if any(p.at(hk, y) for y in w.points(s.netuid, a, b)))


def _rates(part: Mapping[str, float | int | None], owner: str, hk: str) -> dict[int, float]:
    head = f"rate:{owner}:{hk}@"
    return {int(k[len(head):]): v for k, v in part.items() if k.startswith(head) and v is not None}


def _unread(w: World, x: Late, part: DayPart, new: Collection[str]) -> list[tuple[str, str]]:
    """(hotkey, owner) that earned that day and whose rates the day does not have"""
    p = part.parts
    return sorted({(hk, owner) for _ck, hk, owner in _held(w, x, new) if not p.get("rates") and f"take:{owner}" in p and not _rates(p, owner, hk)})


def _no_take(part: DayPart) -> bool:
    """did the owner side keep nothing at all that day, less than 1 rao?"""
    if part.parts.get("take") is None:
        return False
    return abs(math.fsum(v or 0.0 for k, v in part.parts.items() if k.startswith("take:"))) < 1                       # "take" itself says only that it was read: the amount is in the terms


def _nothing_kept(w: World, x: Late, part: DayPart, hk: str) -> bool:
    """has a new wallet no term on this hotkey that day? The day's take is a sum of terms t D (1 - g) + g C (cut.take_parts), none of them negative. Is it 0, then in every
    epoch the owner took nothing for himself (t D = 0) or all stake was the owner side's (g = 1), and then the new wallet had none. What is left is the childkey take C.
    It must be read, because with no owner-side stake (g = 0) the total does not show it. KNOWN LIMIT: the chain allows a raise once in 30 days and a cut at any time, and we
    store no event of either; so it is read behind every epoch"""
    return _no_take(part) and all(w.values.has(y, lb) and not w.values.num(y, lb) for lb in [f"CK|{x[0].netuid}|{hk}"] for y in w.points(*_nab(x)))


def _unknown(w: World, x: Late, part: DayPart, new: Collection[str]) -> set[str]:
    """hotkeys whose epochs must be read: the owner side can have kept something on them that day, and the day does not have the rates"""
    return {hk for hk, owner in _unread(w, x, part, new) if not _nothing_kept(w, x, part, hk)}


def take_of(d: Day, p: Mapping[str, float | int | None], new: Collection[str]) -> Parts:
    """the new wallets' own terms of the day's validator take, and the rates that had to be read"""
    x, out = (d.sid, d.a, d.b), dict[str, float | int | None]()
    kept = DayPart(d.sid, d.a, d.b, dict(p))
    for hk in sorted(_unknown(d.w, x, kept, new)):
        owner = next(o for _ck, h, o in _held(d.w, x, new) if h == hk)
        out |= d.rates(hk, owner)
    known = {**p, **out}
    for ck, hk, owner in _held(d.w, x, new):
        if f"take:{owner}" not in p:
            continue                                                             # nothing earned there that day
        if _nothing_kept(d.w, x, kept, hk):
            out.setdefault(f"take:{owner}:{ck}", 0.0)
        for block, rate in _rates(known, owner, hk).items():
            if s := d.w.plain[d.nu][ck].at(hk, block):
                out[f"take:{owner}:{ck}"] = (out.get(f"take:{owner}:{ck}") or 0.0) + s * rate
    return out


def _plan(pairs: Iterable[tuple[int, str]]) -> Plan:
    out: dict[int, dict[str, None]] = {}
    for b, label in pairs:
        out.setdefault(b, {})[label] = None
    return out
