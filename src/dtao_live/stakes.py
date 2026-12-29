"""Exact stake of wallets at one block (StakeInfoRuntimeApi, never share maths), safe against an answer that is empty by fault.

A real holder answered as "nothing" would read as 0 alpha and give a good grade. So every call also asks for a control wallet whose stake is
proven by another storage map (the largest lock at the block: the chain does not allow a lock above the stake), and an answer in which the
control has less than its lock is refused. A wallet answered empty is asked for once more on a second connection and is 0 only when both say so."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import NamedTuple

from .model import LockPoint, WalletPoint
from .reads import Link, PinnedReader, ReadError, account, integer, plain

COLDKEYS_PER_CALL = 100      # coldkeys of one call, the control included; a failing batch is halved down to one wallet
Stakes = dict[str, dict[int, int] | None]
ByHotkey = dict[tuple[int, str], dict[str, int]]        # (netuid, coldkey) -> hotkey -> rao
Rows = dict[str, dict[tuple[int, str], int]]            # coldkey -> (netuid, hotkey) -> rao
NO_CONTROL = "no control wallet: the locks of the block were not read"


class Control(NamedTuple):
    coldkey: str
    netuid: int
    least: int                # rao it must hold there


def control_of(locks: Mapping[int, Iterable[LockPoint]]) -> Control | None:
    """the wallet with the largest lock on its stake (a pledged lock is not in the stake)"""
    return next(iter(controls_of(locks)), None)


def controls_of(locks: Mapping[int, Iterable[LockPoint]]) -> list[Control]:
    """that one, and the next two wallets: should the chain ever show a lock above its wallet's stake, all scores would hang on this one odd wallet"""
    best: dict[str, Control] = {}
    for held, ck, n in sorted(((x.locked - x.pledged, x.coldkey, n) for n, rows in locks.items() for x in rows), reverse=True):
        if held <= 10**6 or len(best) == 3:
            break
        best.setdefault(ck, Control(ck, n, held - 10**6))
    return list(best.values())


def control_in(wallets: Mapping[tuple[int, str], WalletPoint | None]) -> Control | None:
    """the same from stored points"""
    locks: dict[int, list[LockPoint]] = defaultdict(list)
    for (n, _ck), w in wallets.items():
        locks[n] += w.locks if w else ()
    return control_of(locks)


def read_stakes(r: PinnedReader, coldkeys: Iterable[str], missing: dict[str, str], control: Control | None, hotkeys: ByHotkey | None = None) -> Stakes:
    """coldkey -> {netuid: rao over all hotkeys}; {} = the chain says twice: no stake; None = not read. `hotkeys` gets the same per hotkey."""
    cks = sorted(set(coldkeys))
    if control is None:
        missing.update({f"stake:{ck}": NO_CONTROL for ck in cks})
        return dict.fromkeys(cks)
    rows, failed = _all(r, cks, control, fresh=False)
    empty = [ck for ck, per in rows.items() if not per]
    again, failed_again = _all(r, empty, control, fresh=True)
    failed |= failed_again | {ck: "two reads differ: first no stake, then some" for ck, per in again.items() if per}
    missing.update({f"stake:{ck}": why for ck, why in failed.items()})
    out: Stakes = {}
    for ck in cks:
        if ck in failed:
            out[ck] = None
            continue
        per_net: dict[int, int] = defaultdict(int)
        for (n, hk), a in rows[ck].items():
            per_net[n] += a
            if hotkeys is not None:
                hotkeys.setdefault((n, ck), {})[hk] = a
        out[ck] = dict(per_net)
    return out


def _all(r: PinnedReader, cks: list[str], control: Control, fresh: bool) -> tuple[Rows, dict[str, str]]:
    """(answers, reason per wallet without one)"""
    rows: Rows = {}
    failed: dict[str, str] = {}
    size = COLDKEYS_PER_CALL - 1
    todo = [cks[i:i + size] for i in range(0, len(cks), size)]

    def one(link: Link, part: list[str]) -> tuple[list[str], Rows | str]:
        try:
            return part, _batch(PinnedReader(link.second() if fresh else link, r.pin), part, control)
        except ReadError as e:
            return part, str(e)
    while todo:
        done, todo = r.link.each(one, todo), []
        for part, got in done:
            if not isinstance(got, str):
                rows |= got
            elif len(part) > 1 and "control wallet" not in got:          # without a good control a smaller batch is no better
                todo += [part[:len(part) // 2], part[len(part) // 2:]]
            else:
                failed.update(dict.fromkeys(part, got))
    return rows, failed


def _batch(r: PinnedReader, part: list[str], control: Control) -> Rows:
    ask = part if control.coldkey in part else [*part, control.coldkey]

    def parse(rows) -> Rows:
        got: Rows = {}
        for who, infos in rows or []:
            per: dict[tuple[int, str], int] = defaultdict(int)
            for x in plain(infos) or []:
                x = plain(x)
                per[integer(x["netuid"], "netuid"), account(x["hotkey"])] += integer(x["stake"], "stake")
            got[account(who)] = dict(per)
        return got

    def bad(rows) -> str | None:
        got = parse(rows)
        if set(got) != set(ask):
            return f"{len(got)} of {len(ask)} wallets answered"
        held = sum(a for (n, _hk), a in got[control.coldkey].items() if n == control.netuid)
        return f"the control wallet holds {held} of at least {control.least}" if held < control.least else None
    got = parse(r.api("StakeInfoRuntimeApi", "get_stake_info_for_coldkeys", [ask], bad))
    return {ck: got[ck] for ck in part}
