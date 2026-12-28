"""One subnet, one block -> the four views. Pure: no file, network, clock or environment is read by any function here.

The rule arithmetic comes from rules/dc_rules.py (imported). One formula stands here, from RULES 4.2: `rug_pct`. Owner flow and Core flow are the same simulated trade for the net TAO, on the same pool of now.

What a Bundle must carry for this file (a missing one gives None with a reason, never 0):
  members   PAID and PASSED_ON rows with `evidence` = every (block, event_idx) of an alpha transfer to the wallet that counts as a payment:
            from the owner side, or from a directly paid wallet. Payouts of a linked router and transfers to a wallet that was a registered
            miner at that block are left out by the detector. A receiver that is itself paid directly keeps the transfers from other paid
            wallets in its evidence: they use up the payer's cap. Several rows per wallet are fine (the evidence is joined).
  wallets   the exact holding of every owner-side wallet and of every wallet near the 10% line; missing["holders"] when that list has a gap.
  moves     a key for every member (an empty list = read, no move); GAMMA_KEY ("") = the subnet's gamma moves.
            A PAID row with sign 'owner_tao_payment' was paid in TAO alone: it counts nothing (its evidence is a TAO transfer).
  missing   "locks_on_owner", "holders", "moves", "gamma", "pool", "pool_start:<days>", or "moves:<coldkey>" / "wallet:<coldkey>".
Cut (cut.py) comes as a CheckValue; parts["nothing_kept"] = 1 means the owner kept under 1% (RULES 10.14)."""
from __future__ import annotations

import itertools
import math
import sys
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NamedTuple

from scalecodec.utils.ss58 import ss58_decode

from .contracts import flows, payout_contracts
from .events import GAMMA_KEY
from .model import BLOCKS_PER_DAY, LENT_CASH, LENT_UNKNOWN, RAO, Bundle, CheckValue, Cls, Kind, Member, Move, Result, SubnetId, View, WalletPoint

_RULES_DIR = str(Path(__file__).resolve().parents[2] / "rules")
if _RULES_DIR not in sys.path:
    sys.path.append(_RULES_DIR)
import dc_rules as RULES  # noqa: E402  (it reads rules/blocks.py; nothing else)

LINE_NUM, LINE_DEN = 10, 100           # RULES 2 / 10.1: a large holder has MORE than 10% of circulating alpha
NEW_DAYS = 60                          # under 60 days since the start of trading (not of the registration) = "new", values but no grade
MAX_PENDING = 4                        # up to this many unsettled links every combination is tried
TAO_ONLY = "owner_tao_payment"         # sign of a wallet paid in TAO alone: cap 0, it counts nothing (RULES 10.12)
LINKED = frozenset({Cls.PAID, Cls.PASSED_ON})
NOT_SUPPLIED = "not supplied"
DEPOSIT_UNREAD = "miner deposit of"    # beginning of the reason when a wallet's deposit was not read
MONTH = 30                             # trading days: from so many on, the 180-day view is judged on its average month


class Missing(Exception):
    """an input a check needs is not there; the text is the reason shown"""


@dataclass(slots=True)
class Sets:
    """who is who at the block"""
    keys: frozenset[str]                          # K
    controlled: frozenset[str]                    # C
    evidence: dict[str, set[tuple[int, int]]]     # paid / passed-on wallet -> its payment acts
    direct: frozenset[str]                        # wallets with a PAID row
    pending: frozenset[str]
    tao_only: frozenset[str] = frozenset()        # paid in TAO alone: counts nothing
    routers: frozenset[str] = frozenset()         # payment routers, controlled wallets too
    contracts: frozenset[str] = frozenset()       # payout contracts (contracts.py), controlled wallets too

    @property
    def side(self) -> frozenset[str]:
        return self.keys | self.controlled


@dataclass(slots=True)
class Paid:
    """owner alpha one wallet received, over its whole life on the subnet"""
    cls: Cls
    receipts: list[tuple[int, float]] = field(default_factory=list)       # (block, alpha), capped for passed-on wallets
    returned: float = 0.0
    payers: set[str] = field(default_factory=set)

    @property
    def received(self) -> float:
        return sum(a for _, a in self.receipts)

    @property
    def paid(self) -> bool:
        """in whole rao: 0.1 + 0.2 received and 0.3 returned is a full return"""
        received, returned = sum(round(a * RAO) for _, a in self.receipts), round(self.returned * RAO)
        return received > 0 and not RULES.not_paid_after_returns(received, returned)


def _alive(m: Member, block: int) -> bool:
    return m.from_block <= block and (m.to_block is None or m.to_block > block)


def sets_of(bundle: Bundle) -> Sets:
    by: dict[Cls, set[str]] = {c: set() for c in Cls}
    evidence: dict[str, set[tuple[int, int]]] = {}
    tao_only = set()
    for m in bundle.members:
        if m.sid == bundle.sid and _alive(m, bundle.block):
            if m.cls is Cls.PAID and m.sign == TAO_ONLY:
                tao_only.add(m.coldkey)
                continue
            by[m.cls].add(m.coldkey)
            if m.cls in LINKED:
                evidence.setdefault(m.coldkey, set()).update(m.evidence)
    keys = frozenset(by[Cls.OWNER_KEY])
    controlled = frozenset(by[Cls.CONTROLLED] | by[Cls.ROUTER]) - keys          # a linked router is owner side (RULES 10.8)
    side = keys | controlled
    return Sets(keys, controlled, {k: v for k, v in evidence.items() if k not in side}, frozenset(by[Cls.PAID]) - side,
                frozenset(by[Cls.PENDING]) - side, frozenset(tao_only) - side - evidence.keys(), frozenset(by[Cls.ROUTER]),
                payout_contracts(m for m in bundle.members if m.sid == bundle.sid and _alive(m, bundle.block)))


def group_of(ck: str, s: Sets, tracing: bool) -> str | None:
    if ck in s.keys:
        return "owner_key"
    if not tracing:
        return None
    if ck in s.controlled:
        return "controlled"
    return "paid" if ck in s.direct else "passed_on" if ck in s.evidence else None


# ---------------------------------------------------------------- owner alpha lock
def _circulating(bundle: Bundle) -> int:
    if bundle.pool is None:
        raise Missing(bundle.missing.get("pool", "pool not read at the block"))
    if (x := bundle.pool.circulating) is None:
        raise Missing(LENT_CASH if bundle.missing.get("lent") == LENT_CASH else LENT_UNKNOWN)
    if x <= 0:
        raise Missing("no circulating supply")
    return x


def _point(bundle: Bundle, ck: str) -> WalletPoint:
    p = bundle.wallets.get(ck)
    if p is None:
        raise Missing(bundle.missing.get(f"wallet:{ck}", f"holding of {ck} not read"))
    return p


def _graded(key: str, value: float, rows: list[dict], parts: dict[str, float | None]) -> CheckValue:
    return CheckValue(value, RULES.check_grade(key, value), rows=rows, parts=parts)


def _null(why: Exception | str) -> CheckValue:
    return CheckValue(None, None, why_null=str(why))


def owner_known(bundle: Bundle, s: Sets) -> None:
    """The subnet's owner at the block must be an open owner_key row, or the rows are older than the block: then nothing can be scored.
    missing["owner"] = the same for the coldkey behind the owner hotkey (bundles.py)."""
    if "owner" in bundle.missing:
        raise Missing(bundle.missing["owner"])
    if not s.keys:
        raise Missing("no owner key")
    if bundle.owner_coldkey not in s.keys:
        raise Missing(f"the owner at the block, {bundle.owner_coldkey}, is not an owner key in the member rows")


def lock_check(bundle: Bundle, tracing: bool, s: Sets | None = None) -> CheckValue:
    """Owner alpha lock = (every lock of the owner side, on any hotkey + every other wallet's lock on the owner hotkey) / circulating. A lock
    pledged in a buy-long is still a lock (RULES 10.21); it has left the stake, so a lock is never compared with the stake here."""
    s = s or sets_of(bundle)
    try:
        owner_known(bundle, s)
        circ = _circulating(bundle)
        if "locks_on_owner" in bundle.missing:
            raise Missing(bundle.missing["locks_on_owner"])
        side = s.side if tracing else s.keys
        rows: list[dict] = []
        pledged = sum(x.pledged for x in bundle.locks_on_owner if x.coldkey not in side)
        for ck in sorted(side):
            held = _point(bundle, ck).locks
            pledged += sum(x.pledged for x in held)
            _lock_row(rows, ck, group_of(ck, s, tracing), sum(x.locked for x in held), sum(x.releasing for x in held))
        own = sum(r["locked"] for r in rows)
        backers: dict[str, list[int]] = {}
        for x in bundle.locks_on_owner:
            if x.coldkey not in side:
                b = backers.setdefault(x.coldkey, [0, 0])
                b[0] += x.locked
                b[1] += x.releasing
        for ck, (locked, releasing) in sorted(backers.items(), key=lambda kv: (-kv[1][0], kv[0])):
            _lock_row(rows, ck, "backer", locked, releasing)
    except Missing as why:
        return _null(why)
    total = sum(r["locked"] for r in rows)
    return _graded("size", 100 * total / circ, rows, {
        "locked": total, "owner_side": own, "backers": total - own, "releasing": sum(r["releasing"] for r in rows), "circulating": circ,
        "pledged": pledged})


def _lock_row(rows: list[dict], ck: str, group: str | None, locked: int, releasing: int) -> None:
    if locked > 0:
        rows.append({"coldkey": ck, "group": group, "locked": locked, "releasing": releasing})


# ---------------------------------------------------------------- rug risk
def closing(alpha_in: float, tao_in: float, unlocked: float, borrowed: float) -> float:
    """alpha the wallets must sell to pay back the TAO their longs borrowed; the TAO goes straight back into the pool. Never more than they can sell"""
    return min(alpha_in * borrowed / (tao_in - borrowed), unlocked) if tao_in > borrowed else unlocked


def rug_pct(alpha_in: float, unlocked: float, tao_in: float = 0.0, borrowed: float = 0.0, lent: float = 0.0) -> float:
    """RULES 4.2: price fall when `unlocked` alpha is sold into a pool of `alpha_in`. With open longs these are closed first: a part of the alpha pays back
    the borrowed TAO, and the lent alpha goes back into the pool"""
    if not borrowed and not lent:
        return 100 * (1 - (alpha_in / (alpha_in + unlocked)) ** 2)
    a = closing(alpha_in, tao_in, unlocked, borrowed)
    return 100 * (1 - alpha_in * (alpha_in + a + lent) / (alpha_in + unlocked + lent) ** 2)


def rug_parts(alpha_in: float, tao_in: float, unlocked: float, borrowed: float, lent: float) -> dict[str, float | None]:
    """for the page: the TAO the sale brings, and what closing the longs alone does to the price (%)"""
    a = closing(alpha_in, tao_in, unlocked, borrowed) if borrowed or lent else 0.0
    return {"tao_in": tao_in, "tao": tao_in * (unlocked - a) / (alpha_in + unlocked + lent), "borrowed_tao": borrowed, "lent_alpha": lent, "closing_alpha": a,
            "closing_pct": 100 * (1 - alpha_in / (alpha_in + a + lent))}


def no_key(ck: str) -> str | None:
    return RULES.no_key_address(bytes.fromhex(ss58_decode(ck)))


def _rug_row(bundle: Bundle, ck: str, group: str | None) -> dict:
    """`unlocked` (alpha) = what the wallet can sell now; `alpha` = its whole holding (stake + collateral) and `locked` = all its locks on the
    subnet, pledged ones included, both in rao: alpha - locked - miner_deposit = unlocked, not below 0. miner_deposit (rao, only where there is one) = what the wallet put
    down to register miners: part of its stake, and the chain does not let it go (sellable = stake - lock - deposit).
    RULES 10.21: collateral counts as unlocked, except the lock pledged in it. The chain keeps the pledged lock inside the position's
    collateral and outside the stake, so both leave the sum here: the free collateral is unlocked, the other lock bears on the stake."""
    p = _point(bundle, ck)
    key, locked, pledged = (bundle.sid.netuid, ck), sum(x.locked for x in p.locks), sum(x.pledged for x in p.locks)
    if any(not 0 <= x.pledged <= x.locked for x in p.locks) or (pledged - p.collateral) / RAO > RULES.FLOAT_EPS_ALPHA:
        raise Missing(f"pledged lock of {ck} does not fit its lock or its collateral")
    if p.miner_deposit is None:
        raise Missing(f"{DEPOSIT_UNREAD} {ck} not read")
    free = max(p.collateral - pledged, 0)
    h = RULES.holding_at({key: free / RAO} if free else {}, *key, p.alpha / RAO, (locked - pledged) / RAO)
    if h["over"]:
        raise Missing(f"collateral of {ck} is more than its unlocked stake")
    longs = {"borrowed_tao": p.borrowed_tao, "lent_alpha": p.lent_alpha} if p.borrowed_tao or p.lent_alpha else {}
    if p.collateral:                                                             # for the page: the part of `unlocked` that is in its open longs, the holding of the 10% line, and what must be sold to pay back
        longs |= {} if bundle.pool is None else {"line_alpha": p.holding(bundle.pool)} | ({"repay_alpha": p.repay(bundle.pool)} if longs else {})
        longs |= {"long_alpha": free / RAO}
    if p.miner_deposit:
        longs |= {"miner_deposit": p.miner_deposit}
        h["unlocked"] = p.sellable / RAO
    return {"coldkey": ck, "group": group, "unlocked": h["unlocked"], "alpha": p.alpha + p.collateral, "locked": locked} | longs


def large_holders(bundle: Bundle, side: frozenset[str], circ: int) -> list[str]:
    """wallets outside the owner side with more than 10% of circulating, addresses without a private key left out. Only spot alpha counts here (WalletPoint.holding):
    locked or pledged, but not what a buy-long bought on loan. In Rug risk such a wallet counts with all it can sell, as before"""
    pool = bundle.pool
    assert pool is not None
    return sorted(ck for ck, p in bundle.wallets.items() if ck not in side and p.holding(pool) * LINE_DEN > LINE_NUM * circ and not no_key(ck))


def rug_check(bundle: Bundle, tracing: bool, s: Sets | None = None) -> CheckValue:
    s = s or sets_of(bundle)
    try:
        owner_known(bundle, s)
        circ = _circulating(bundle)
        assert bundle.pool is not None
        if bundle.pool.alpha_in <= 0:
            raise Missing("no alpha in the pool")
        if tracing and "holders" in bundle.missing:
            raise Missing(bundle.missing["holders"])
        sellers = [(ck, group_of(ck, s, tracing)) for ck in sorted(s.side if tracing else s.keys)]
        if tracing:
            sellers += [(ck, "large_holder") for ck in large_holders(bundle, s.side, circ)]
        rows = [_rug_row(bundle, ck, g) for ck, g in sellers]
    except Missing as why:
        return _null(why)
    total = sum(r["unlocked"] for r in rows)
    parts: dict[str, float | None] = {"unlocked": total, "alpha_in": bundle.pool.alpha_in / RAO}
    for g in ("owner_key", "controlled", "large_holder"):
        parts[g] = sum(r["unlocked"] for r in rows if r["group"] == g)
    for name, large in (("owner_long_alpha", False), ("large_long_alpha", True)):          # of the unlocked alpha of the owner side, and of the large holders
        parts[name] = math.fsum(r.get("long_alpha", 0.0) for r in rows if (r["group"] == "large_holder") is large)
    owed = [sum(r.get(k, 0) for r in rows) / RAO for k in ("borrowed_tao", "lent_alpha")]
    parts |= rug_parts(bundle.pool.alpha_in / RAO, bundle.pool.tao_in / RAO, total, *owed)
    return _graded("rug", rug_pct(bundle.pool.alpha_in / RAO, total, bundle.pool.tao_in / RAO, *owed), rows, parts)


# ---------------------------------------------------------------- owner flow
def _moves(bundle: Bundle, ck: str) -> list[Move]:
    if "moves" in bundle.missing:
        raise Missing(bundle.missing["moves"])
    if f"moves:{ck}" in bundle.missing:
        raise Missing(bundle.missing[f"moves:{ck}"])
    if ck not in bundle.moves:
        raise Missing(f"moves of {ck} not read")
    return bundle.moves[ck]


def _transfers(bundle: Bundle, ck: str, kind: Kind) -> list[Move]:
    return [m for m in _moves(bundle, ck) if m.kind is kind and m.block <= bundle.block]


def _amount(m: Move) -> float:
    if m.alpha is None:
        raise Missing(f"transfer without an amount at block {m.block}")
    return m.alpha / RAO


def _returned(bundle: Bundle, ck: str, back_to: Iterable[str], start: int) -> float:
    to = set(back_to)
    return sum(_amount(m) for m in _transfers(bundle, ck, Kind.XFER_OUT) if m.peer in to and m.block >= start)


def _direct(bundle: Bundle, ck: str, s: Sets) -> Paid:
    """receipts of a directly paid wallet; its returns count from its first owner alpha of any kind (dc_rules.returns_start)"""
    got = [m for m in _transfers(bundle, ck, Kind.XFER_IN) if m.peer in s.side]
    acts = [m for m in got if (m.block, m.event_idx) in s.evidence[ck]]
    if not acts:
        raise Missing(f"no payment act of {ck} found in its moves")
    return Paid(Cls.PAID, [(m.block, _amount(m)) for m in acts], _returned(bundle, ck, s.side, min(m.block for m in got)),
                {m.peer for m in acts if m.peer})


def _pass_on(bundle: Bundle, payer: str, basis: Paid, s: Sets) -> list[tuple[int, str, float]]:
    """(block, receiver, counted alpha) of what a paid wallet passed on, first in first out up to what it kept (RULES 10.8 b)"""
    outs = [(m.block, m.peer, _amount(m), m.event_idx) for m in _transfers(bundle, payer, Kind.XFER_OUT)
            if m.peer and (m.block, m.event_idx) in s.evidence.get(m.peer, ())]
    return [(x["block"], x["to"], x["counted"]) for x in RULES.passon_alloc(basis.receipts, [(0, basis.returned)], outs)]


def _evidence_found(bundle: Bundle, s: Sets) -> None:
    """Every payment a member row names must be a receipt in the wallet's moves, from the owner side or a directly paid wallet.
    Index convention: (block, event_idx) is the number events.py gave the move (the event's place in the stored list, or the chain's own
    index when the event carries `eventIndex`). Members and moves must come from the same store; a mix ends here."""
    senders = s.side | s.direct
    for ck, acts in sorted(s.evidence.items()):
        got = {(m.block, m.event_idx) for m in _transfers(bundle, ck, Kind.XFER_IN) if m.peer in senders}
        if lost := sorted(acts - got):
            raise Missing(f"no payment act of {ck} at {', '.join(f'block {b} event {i}' for b, i in lost[:3])} found in its moves ({len(lost)} of {len(acts)})")


def paid_ledger(bundle: Bundle, s: Sets) -> dict[str, Paid]:
    """every paid and passed-on wallet with the owner alpha that reached it. One step only: a passed-on wallet passes nothing on."""
    _evidence_found(bundle, s)
    out = {ck: _direct(bundle, ck, s) for ck in sorted(s.direct)}
    paid = {ck for ck, p in out.items() if p.paid}
    hop: dict[str, Paid] = {}
    for payer in sorted(paid):
        for block, to, alpha in _pass_on(bundle, payer, out[payer], s):
            if to not in paid:                      # paid directly: its own row counts, the transfer only used up the cap
                p = hop.setdefault(to, Paid(Cls.PASSED_ON))
                p.receipts.append((block, alpha))
                p.payers.add(payer)
    for ck, p in hop.items():
        p.receipts.sort()
        p.returned = _returned(bundle, ck, s.side | p.payers, p.receipts[0][0])
        out[ck] = p
    return out


class Step(NamedTuple):
    """one trade that counts in Owner flow"""
    block: int
    idx: int
    tao: float                      # TAO into the pool: a purchase +, a sale -
    row: str                        # the row of the card, one of ROWS


ROWS = ("own_bought", "own_sold", "paid_sold", "gamma_in", "gamma_out")


def contract_steps(bundle: Bundle, s: Sets, wallets: Collection[str], start: int) -> dict[str, list[tuple[Step, float]]]:
    """owner-side wallet -> (step, alpha) of what it put into a payout contract in the window: a sale at the moment it went in, at the TAO value the chain wrote for the transfer; and
    of what came back in the window: the same value, the other way round, at the moment it came back (RULES 10.8)"""
    out: dict[str, list[tuple[Step, float]]] = {}
    owner = {bundle.last_key.get(ck, ck): ck for ck in sorted(wallets)} | {ck: ck for ck in wallets}

    def add(put: Move, at: Move, tao: Callable[[int], int], alpha: int) -> None:
        ck = owner.get(put.peer or "") or owner.get(bundle.last_key.get(put.peer or "", ""))
        if ck is None or not RULES.in_window(at.block, start, bundle.block):
            return
        if (worth := bundle.transfer_tao.get((put.block, put.event_idx))) is None:
            raise Missing(f"TAO value of the transfer of {put.peer} into the contract at block {put.block} not known")
        out.setdefault(ck, []).append((Step(at.block, at.event_idx, tao(worth) / RAO, "own_sold"), alpha / RAO))
    for c in sorted(s.contracts):
        f = flows([m for m in _moves(bundle, c) if m.block <= bundle.block], s.side, s.routers, s.contracts, bundle.last_key)
        for p in f.puts:
            add(p.move, p.move, lambda worth: -worth, p.move.alpha or 0)
        for x in f.undone:
            add(x.put, x.move, x.value, -x.alpha)
    return out


def _own_steps(bundle: Bundle, ck: str, start: int, put: Sequence[Step] = ()) -> tuple[float, list[Step]]:
    """all pool trades of an owner-side wallet in the window: buys + , sells - ; put = its contract_steps"""
    buy = sell = 0
    steps = []
    for m in _moves(bundle, ck):
        if not RULES.in_window(m.block, start, bundle.block):
            continue
        if m.kind is Kind.UNRESOLVED or (m.kind in (Kind.BUY, Kind.SELL) and m.tao is None):
            raise Missing(f"trade of {ck} without an amount at block {m.block}")
        if m.kind is Kind.BUY:
            buy += m.tao or 0
            steps.append(Step(m.block, m.event_idx, (m.tao or 0) / RAO, "own_bought"))
        elif m.kind is Kind.SELL:
            sell += m.tao or 0
            steps.append(Step(m.block, m.event_idx, -(m.tao or 0) / RAO, "own_sold"))
    return RULES.owner_side_flow(buy / RAO, sell / RAO) + math.fsum(x.tao for x in put), [*steps, *put]


SCALE = 2.0 ** -20        # a power of two: scaling changes no digit of a float, so the rule gives bit-equal results


def paid_sales(receipts: list[tuple[int, float]], returned: float, sales: list[tuple[int, float, float]], start: int) -> dict[str, float]:
    """RULES.paid_sales_counted for amounts of any size. Its self-check allows 1e-9 alpha, less than the float noise of sums of a million
    alpha; fed with alpha x 2^-20 the same check allows 0.001 alpha (RULES 10.14 allows 0.011 for float noise)."""
    r = RULES.paid_sales_counted([(b, a * SCALE) for b, a in receipts], returned * SCALE, [(b, t, a * SCALE) for b, t, a in sales], start)
    return {k: v if k in ("counted_tau", "window_sales_tau") else v / SCALE for k, v in r.items()}


def _paid_steps(receipts: Iterable[tuple[int, float]], returned: float, sales: Iterable[tuple[int, int, float, float]], start: int) -> list[Step]:
    """RULES.paid_sales_counted sale by sale: (block, idx, TAO, alpha) in chain order take the owner alpha that has arrived by their block"""
    left, bucket, out, todo = max(returned, 0.0), 0.0, list[Step](), list[tuple[int, float]]()
    for b, a in sorted(receipts):
        gone = min(a, left)
        left -= gone
        todo.append((b, a - gone))
    todo.reverse()
    for block, idx, tao, alpha in sorted(sales):
        while todo and todo[-1][0] <= block:
            bucket += todo.pop()[1]
        if alpha <= 0:
            continue
        counts = min(alpha, bucket)
        bucket -= counts
        if block > start and counts > 0:
            out.append(Step(block, idx, -tao * counts / alpha, "paid_sold"))
    return out


def _paid_sales(bundle: Bundle, ck: str, p: Paid, start: int) -> tuple[dict[str, float], list[Step]]:
    """the wallet's sales that count: only sales, up to the owner alpha it received (RULES 10.3; its buys never offset them)"""
    sales = []
    for m in _moves(bundle, ck):
        if m.block > bundle.block or m.block < p.receipts[0][0]:
            continue
        if m.kind is Kind.UNRESOLVED or (m.kind is Kind.SELL and (m.tao is None or m.alpha is None)):
            raise Missing(f"sale of {ck} without an amount at block {m.block}")
        if m.kind is Kind.SELL:
            sales.append((m.block, m.event_idx, (m.tao or 0) / RAO, (m.alpha or 0) / RAO))
    return paid_sales(p.receipts, p.returned, [(b, t, a) for b, _i, t, a in sales], start), _paid_steps(p.receipts, p.returned, sales, start)


GAMMA_LEGS = ("gamma_in_mint", "gamma_in_routed", "gamma_out")


def gamma_leg(m: Move) -> str:
    return "gamma_out" if m.kind is Kind.GAMMA_OUT else "gamma_in_mint" if m.source == "GammaMinted" else "gamma_in_routed"


def _gamma(bundle: Bundle, start: int) -> tuple[dict[str, float], list[Step]]:
    if "gamma" in bundle.missing:
        raise Missing(bundle.missing["gamma"])
    g, steps = dict.fromkeys(GAMMA_LEGS, 0), []
    for m in _moves(bundle, GAMMA_KEY):
        if RULES.in_window(m.block, start, bundle.block):
            if m.tao is None:
                raise Missing(f"gamma move without an amount at block {m.block}")
            leg = gamma_leg(m)
            g[leg] += m.tao
            steps.append(Step(m.block, m.event_idx, -m.tao / RAO, "gamma_out") if leg == "gamma_out" else Step(m.block, m.event_idx, m.tao / RAO, "gamma_in"))
    return {k: v / RAO for k, v in g.items()}, steps


def _flow_rows(bundle: Bundle, tracing: bool, start: int, s: Sets, ledger: Mapping[str, Paid]) -> tuple[list[dict], list[Step]]:
    rows, steps, wallets = list[dict](), list[Step](), s.side if tracing else s.keys
    put = contract_steps(bundle, s, wallets, start) if s.contracts else {}
    for ck in sorted(wallets):
        tao, own = _own_steps(bundle, ck, start, [x for x, _a in put.get(ck, ())])
        gone = math.fsum(a for _x, a in put.get(ck, ()))
        rows.append({"coldkey": ck, "group": group_of(ck, s, tracing), "tao": tao} | ({"contract_alpha": gone} if gone else {}))          # part of `tao`: alpha that went into a payout contract in the window, less what came back
        steps += own
    if tracing:
        for ck, p in sorted(ledger.items()):
            if p.paid:
                c, sold = _paid_sales(bundle, ck, p, start)
                steps += sold
                rows.append({"coldkey": ck, "group": p.cls.value, "tao": -c["counted_tau"], "counted_alpha": c["counted_alpha"],
                             "cap_alpha": c["cap"], "received": p.received, "returned": p.returned, "payers": sorted(p.payers)})
    return rows, steps


def net_pct(net: float, pool: float) -> float:
    """what ONE trade of the net TAO does to the price, in the pool as it is now (it holds `pool` TAO), by the chain's own swap; the same as Rug risk. Bought (+): that much TAO
    goes in. Sold (-): alpha worth that much at the price of now goes in, x = net / pool, so the price falls to 1 / (1 + x)² of what it was: never by 100%, however big the
    sale. A purchase and a sale of the same size cancel"""
    factor = (1 + abs(net) / pool) ** 2
    return 100 * (factor - 1) if net > 0 else 100 * (1 / factor - 1)


def flow_figures(net: float, days: float, monthly: bool, pool: float | None, why: str = NOT_SUPPLIED) -> dict[str, float | None]:
    """value: the figure that is graded, for the net TAO of the window; monthly (180-day view) for that of an average month, from 30 trading days on. window_pct: the net
    TAO of the whole window at once. pool: TAO in the pool at the score block. Nothing traded = 0%, whatever the pool holds"""
    if not net:
        return {"value": 0.0, "window_pct": 0.0, "days": days, "pool_now": pool}
    if not pool or pool <= 0:
        raise Missing(f"TAO in the pool at the score block: {why}")
    n = net * MONTH / days if monthly and days >= MONTH else net
    return {"value": net_pct(n, pool), "window_pct": net_pct(net, pool), "days": days, "pool_now": pool}


def _row_tao(steps: Iterable[Step]) -> dict[str, float | None]:
    """tao_<row> of the card: they add up to the net TAO"""
    tao: dict[str, float | None] = {f"tao_{k}": 0.0 for k in ROWS}
    for x in steps:
        tao[f"tao_{x.row}"] = (tao[f"tao_{x.row}"] or 0.0) + x.tao
    return tao


def trades_from(bundle: Bundle, start: int) -> int:
    """the last block before the trades that count. The chain opens trading in the block of the owner's start call and names the next one as the first with emission; a window that begins
    with trading begins there, so the trades of the call's own block would be lost, often the owner's first purchase. The days of the window stay as they are"""
    return bundle.opened - 1 if bundle.opened is not None and start == bundle.opened + 1 else start


def flow_check(bundle: Bundle, view: View, s: Sets | None = None, ledger: Mapping[str, Paid] | None = None) -> CheckValue:
    """Owner flow: the net TAO of the owner side in the window, as one trade on the pool of the score block. `value` is the figure that is graded, see flow_figures.
    The rows of the card have TAO alone: tao_<row>, see ROWS."""
    s = s or sets_of(bundle)
    try:
        owner_known(bundle, s)
        start, pool = bundle.window_start.get(view.days), bundle.pool_start.get(view.days)
        if start is None:
            raise Missing(bundle.missing.get(f"pool_start:{view.days}", f"start of the {view.days}-day window not read"))
        if start >= bundle.block:
            raise Missing("window has no blocks yet")
        if view.tracing and ledger is None:
            ledger = paid_ledger(bundle, s)
        first = trades_from(bundle, start)
        rows, steps = _flow_rows(bundle, view.tracing, first, s, ledger or {})
        gamma, minted = _gamma(bundle, first)
        own = sum(r["tao"] for r in rows if r["group"] in SIDE_GROUPS)
        paid = sum(r["tao"] for r in rows if r["group"] not in SIDE_GROUPS)
        total = own + paid + gamma["gamma_in_mint"] + gamma["gamma_in_routed"] - gamma["gamma_out"]
        parts = flow_figures(total, (bundle.block - start) / BLOCKS_PER_DAY, view.days == 180, bundle.pool.tao_in / RAO if bundle.pool else None, bundle.missing.get("pool", NOT_SUPPLIED))
    except (Missing, RULES.MissingInput) as why:
        return _null(why)
    value = parts.pop("value") or 0.0
    rows += [{"coldkey": None, "group": k, "tao": -v if k == "gamma_out" else v} for k, v in gamma.items() if v]
    return _graded("imp", value, rows, parts | {"tao": total, "own": own, "paid": paid, **gamma,
                                                "pool_start": pool.tao_in / RAO if pool is not None and pool.tao_in > 0 else None, **_row_tao([*steps, *minted])})


SIDE_GROUPS = frozenset({"owner_key", "controlled"})


# ---------------------------------------------------------------- the four views
def final_grade(lock: CheckValue, rug: CheckValue, cut: CheckValue, flow: CheckValue) -> int | None:
    """the weakest check; a missing check gives no score unless another check is already at 0 (RULES 10.4 / 10.15 T3)"""
    return RULES.grade({"size": lock.value, "rug": rug.value, "nc": cut.value, "imp": flow.value,
                        "nothing_kept": bool(cut.parts.get("nothing_kept"))})


def _why_unrated(bundle: Bundle, grade: int | None, checks: Mapping[str, CheckValue]) -> str | None:
    if bundle.block - (bundle.window_start[180] or 0) < NEW_DAYS * BLOCKS_PER_DAY:              # the start of trading when that is inside the window; before it: since the registration
        return RULES.NEW_VIEW_REASON
    if grade is not None:
        return None
    return "; ".join(f"{k}: {c.why_null or 'no value'}" for k, c in checks.items() if c.grade is None) or "no value"


def _view(bundle: Bundle, view: View, s: Sets, ledger: Mapping[str, Paid] | None, cut: CheckValue, core: CheckValue) -> Result:
    lock, rug = lock_check(bundle, view.tracing, s), rug_check(bundle, view.tracing, s)
    flow = flow_check(bundle, view, s, ledger)
    grade = final_grade(lock, rug, cut, flow)
    why = _why_unrated(bundle, grade, {"lock": lock, "rug": rug, "cut": cut, "flow": flow})
    price = bundle.pool.price_rao if bundle.pool else None
    mcap = bundle.pool.mcap if bundle.pool else None
    return Result(bundle.sid, view, bundle.block, None if why else grade, why, lock, rug, cut, flow, core, price, mcap)


def _settled(bundle: Bundle, choice: Mapping[str, Cls | None]) -> Bundle:
    """the bundle with every pending link taken as the class given (None = not linked)"""
    out = []
    for m in bundle.members:
        cls = choice.get(m.coldkey) if m.cls is Cls.PENDING else m.cls
        if cls is not None:
            out.append(m if cls is m.cls else replace(m, cls=cls))
    return replace(bundle, members=out)


def _options(m: Member) -> tuple[Cls | None, ...]:
    """what a pending row can turn out to be; its sign says which question is open (detect.py)"""
    if m.sign == "unsettled_owner_change":
        return None, Cls.OWNER_KEY
    if m.sign == "unsettled_pass_on":
        return None, Cls.PASSED_ON
    if m.sign in ("unsettled_miner_read", "unsettled_leg"):
        return None, Cls.PAID
    return (None, Cls.CONTROLLED, Cls.PAID) if m.evidence else (None, Cls.CONTROLLED)


CutOf = Callable[[Bundle, View], CheckValue]


def pending_matters(bundle: Bundle, view: View, cut: CheckValue, core: CheckValue, pending: frozenset[str], cut_of: CutOf | None = None) -> bool:
    """Can an unsettled link change the grade of the view? Every combination of what the links can be is scored (a wallet with several
    pending rows: the options of all of them). The Owner cut lock depends on the links too: `cut_of` computes it again per combination;
    without it only a check at 0 in every combination settles the grade. Too many pending links = yes. Tracing off: only a possible owner
    key matters."""
    options: dict[str, tuple[Cls | None, ...]] = {}
    for m in bundle.members:
        if m.cls is Cls.PENDING and m.coldkey in pending and (view.tracing or Cls.OWNER_KEY in _options(m)):
            options[m.coldkey] = tuple(dict.fromkeys([*options.get(m.coldkey, ()), *_options(m)]))
    if not options:
        return False
    if len(options) > MAX_PENDING:
        return True
    grades, zero = set(), True
    for combo in itertools.product(*options.values()):
        b = _settled(bundle, dict(zip(options, combo, strict=True)))
        r = _view(b, view, sets_of(b), None, cut_of(b, view) if cut_of else cut, core)
        grades.add(r.grade)
        zero = zero and 0 in (r.lock.grade, r.rug.grade, r.flow.grade)
    return len(grades) > 1 or not (zero or cut_of)


def score(bundle: Bundle, cut: Mapping[View, CheckValue] | None = None, core: Mapping[View, CheckValue] | None = None,
          cut_of: CutOf | None = None) -> dict[View, Result]:
    """the four views. `cut` = Owner cut lock and `core` = Core flow per view (cut.py). A view without a cut value has no score unless
    another check is already at 0. Core flow is shown, it does not enter the grade (RULES 10.4 names four checks). `cut_of` =
    cut.owner_cut_lock: used only to see whether a pending link changes the grade."""
    s = sets_of(bundle)
    try:
        owner_known(bundle, s)
    except Missing as why:                  # the rows do not belong to this owner: the values of cut.py rest on the same rows
        cut = core = dict.fromkeys(View, _null(why))
    try:
        ledger: Mapping[str, Paid] | None = paid_ledger(bundle, s)
    except (Missing, RULES.MissingInput):
        ledger = None                       # flow_check meets the same gap and reports it
    out = {}
    for view in View:
        c = (cut or {}).get(view) or _null(NOT_SUPPLIED)
        k = (core or {}).get(view) or _null(NOT_SUPPLIED)
        r = _view(bundle, view, s, ledger, c, k)
        if s.pending and r.why_unrated is None and pending_matters(bundle, view, c, k, s.pending, cut_of):
            r = replace(r, grade=None, why_unrated="a possible link is not settled: " + ", ".join(sorted(s.pending)))
        out[view] = r
    return out


def null_results(sid: SubnetId, block: int, why: str) -> dict[View, Result]:
    """no value anywhere, with the reason: a subnet that could not be scored is shown as such, never left out"""
    return {v: Result(sid, v, block, None, why, *(_null(why) for _ in range(5))) for v in View}


GROUP_ORDER = ("owner_key", "controlled", "paid", "passed_on", "large_holder", "backer")


def wallet_rows(result: Result) -> list[dict]:
    """every wallet once, with each amount of it that counts in the view: locked, unlocked (alpha) and traded TAO. The columns add up to
    the numerators of the three checks. A paid wallet that adds nothing is left out (RULES 10.12)."""
    rows: dict[str, dict] = {}
    for check, column, unit in ((result.lock, "locked", RAO), (result.rug, "unlocked", 1), (result.flow, "tao", 1)):
        for r in check.rows:
            if r["coldkey"] is None:
                continue
            w = rows.setdefault(r["coldkey"], {"coldkey": r["coldkey"], "group": r["group"], "locked_alpha": 0.0, "unlocked_alpha": 0.0,
                                               "traded_tau": 0.0, "is_backer": False})
            w["group"] = min(w["group"], r["group"], key=GROUP_ORDER.index)
            w["is_backer"] |= r["group"] == "backer"
            w[{"locked": "locked_alpha", "unlocked": "unlocked_alpha", "tao": "traded_tau"}[column]] += r[column] / unit
            w.update({k: r[k] for k in ("received", "returned", "counted_alpha", "payers", "contract_alpha") if k in r})
    keep = [w for w in rows.values() if w["group"] not in ("paid", "passed_on") or RULES.row_adds(w)]
    return sorted(keep, key=lambda w: (GROUP_ORDER.index(w["group"]), -w["locked_alpha"] - w["unlocked_alpha"], w["coldkey"]))
