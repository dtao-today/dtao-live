"""Checks of one score block. Pure. Each returns the reasons why a subnet may not be published; an empty list = passed."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from .db.codec import Row
from .model import RAO, Kind, Move, Result, View, WalletPoint
from .rule_code import RULES

SLACK = RAO                          # 1 alpha: rounding of share pools over many legs
SLACK_PART = 1e-4                    # and 0.01% of the holding
FEE_PART = 1e-3                      # and 0.1% of what was sold: the event of a sale names the alpha after the pool's fee (33 of 65,535 = 0.05% on every subnet, 23 Dec)
EPOCH_SLACK = 7200                   # blocks of emission that may be paid out at once (slow epochs)
IN, OUT = (Kind.BUY, Kind.XFER_IN), (Kind.SELL, Kind.XFER_OUT)
# events that change a holding without a stake leg: the alpha amount is in the named column and leaves the first account
LEAVES = {"SubtensorModule.AlphaBurned": "amount", "SubtensorModule.AlphaRecycled": "amount", "SubtensorModule.TransactionFeePaidWithAlpha": "amount"}
# after one of these the holding cannot be followed by amounts alone
REKEYED = frozenset({"SubtensorModule.ColdkeySwapped", "SubtensorModule.HotkeySwapped", "SubtensorModule.HotkeySwappedOnSubnet"})


@dataclass(frozen=True)
class Gap:
    coldkey: str
    diff: int                        # chain minus expected, rao

    def __str__(self) -> str:
        return f"{self.coldkey[:8]}... holds {abs(self.diff) / RAO:,.1f} alpha {'more' if self.diff > 0 else 'less'} than its trades explain"


def side_effects(rows: Iterable[Row], netuid: int, address: Mapping[bytes, str]) -> tuple[dict[str, int], set[str]]:
    """(alpha that left without a stake leg, wallets that cannot be followed) from the subnet's other events of the range"""
    out: dict[str, int] = defaultdict(int)
    skip: set[str] = set()
    for r in rows:
        if r.name in REKEYED:
            skip |= {address[k] for k in (r.ck, r.ck2) if k in address}
        elif r.name in LEAVES and r.netuid == netuid and r.ck in address:
            out[address[r.ck]] += getattr(r, LEAVES[r.name]) or 0
    return dict(out), skip


def reconcile(before: Mapping[str, WalletPoint], now: Mapping[str, WalletPoint], moves: Iterable[Move], left: Mapping[str, int], skip: Iterable[str],
              blocks: int) -> list[Gap]:
    """Exact holding at the earlier block + the stored trades of the range must give the exact holding now. More is allowed up to the emission
    the subnet could have paid out (rewards leave no event); less never is. Only wallets read at both blocks can be tested."""
    net: dict[str, int] = defaultdict(int)
    sold: dict[str, int] = defaultdict(int)
    unknown = set(skip)
    for m in moves:
        if m.alpha is None:
            unknown.add(m.coldkey)
        elif m.kind in IN:
            net[m.coldkey] += m.alpha
        elif m.kind in OUT:
            net[m.coldkey] -= m.alpha
            sold[m.coldkey] += m.alpha if m.kind is Kind.SELL else 0
    bad = []
    for ck in sorted(before.keys() & now.keys() - unknown):
        a, b = before[ck], now[ck]
        if a.sid != b.sid or a.collateral != b.collateral:
            continue
        diff = b.alpha - (a.alpha + net[ck] - left.get(ck, 0))
        slack = SLACK + int(SLACK_PART * max(a.alpha, b.alpha))
        if diff < -slack - int(FEE_PART * sold[ck]) or diff > slack + (blocks + EPOCH_SLACK) * RAO:
            bad.append(Gap(ck, diff))
    return bad


def _near(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))


def totals(results: Mapping[View, Result]) -> list[str]:
    """the wallet rows of each check add up to its figure, and every figure is in its possible range"""
    out = []
    for view, r in results.items():
        for name, check, column, total in (("lock", r.lock, "locked", "locked"), ("rug", r.rug, "unlocked", "unlocked"), ("flow", r.flow, "tao", "tao")):
            if check.value is None:
                continue
            rows = sum(x[column] + sum(e["tao"] for e in x.get("to_exchange") or ()) for x in check.rows)             # what a wallet sent to exchanges stands beside what it sold in the pool
            want = check.parts.get(total)
            if want is None or not _near(rows, want):
                out.append(f"{view} {name}: rows give {rows}, the total is {want}")
            if name != "flow" and not -1e-9 <= check.value <= 100 + 1e-9:
                out.append(f"{view} {name}: {check.value} is not a percentage")
        if r.grade is not None and (r.why_unrated or not 0 <= r.grade <= RULES.BEST):
            out.append(f"{view}: grade {r.grade} with reason {r.why_unrated!r}")
        if r.grade is None and not r.why_unrated:
            out.append(f"{view}: no score and no reason")
    return out


def too_many(states: Sequence[str], share: float = 0.20) -> bool:
    """mass failure: more than `share` of the subnets are not ok"""
    return bool(states) and sum(s != "ok" for s in states) > share * len(states)
