"""One subnet, one block -> the four views. Pure: no file, network, clock or environment is read by any function here.

The rule arithmetic comes from rules/dc_rules.py (imported). One formula stands here, from RULES 4.2: `rug_pct`. Owner flow and Core flow are the same simulated trade for the net TAO, on the same pool of now.

What a Bundle must carry for this file (a missing one gives None with a reason, never 0):
  members   the wallets of the owner side and the links that are not settled yet. PAID and PASSED_ON rows are detect.py's list of candidates: no check reads them.
  ledgers   the trail of the owner's alpha in each view (ledger.py): other wallets' sales, deposits at exchanges. Not given: missing["ledger"] says why.
  wallets   the exact holding of every owner-side wallet and of every wallet near the 10% line; missing["holders"] when that list has a gap.
  moves     a key for every member (an empty list = read, no move); GAMMA_KEY ("") = the subnet's gamma moves.
  missing   "locks_on_owner", "holders", "moves", "gamma", "pool", "pool_start:<days>", or "moves:<coldkey>" / "wallet:<coldkey>".
Cut (cut.py) comes as a CheckValue; parts["nothing_kept"] = 1 means the owner kept under 1% (RULES 10.14)."""
from __future__ import annotations

import contextlib
import itertools
import math
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from scalecodec.utils.ss58 import ss58_decode

from .contracts import payout_contracts
from .events import GAMMA_KEY
from .ledger import MINER, REWARDS_FROM, Account, Hop, Ledger, Line, Sold, way_to
from .model import BLOCKS_PER_DAY, LENT_CASH, LENT_UNKNOWN, RAO, Bundle, CheckValue, Cls, Kind, LockPoint, Member, Move, Result, SubnetId, View, WalletPoint
from .one_wallet import joined_points
from .regrade import again, not_judged
from .rule_code import RULES

LINE_NUM, LINE_DEN = 10, 100           # RULES 2 / 10.1: a large holder has MORE than 10% of circulating alpha
NO_NUMBER = "the value came out as no number"        # never seen: nothing that is stored can hold one, and a division by 0 stops. The rules would give it the lowest grade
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
    pending: frozenset[str]
    routers: frozenset[str] = frozenset()         # payment routers, controlled wallets too
    contracts: frozenset[str] = frozenset()       # payout contracts (contracts.py), controlled wallets too
    judged: dict[bool, Any] = field(default_factory=dict, compare=False)          # Tracing on or off -> what cut.judged found: one matching serves both windows

    @property
    def side(self) -> frozenset[str]:
        return self.keys | self.controlled


def _alive(m: Member, block: int) -> bool:
    return m.from_block <= block and (m.to_block is None or m.to_block > block)


def sets_of(bundle: Bundle) -> Sets:
    by: dict[Cls, set[str]] = {c: set() for c in Cls}
    for m in bundle.members:
        if m.sid == bundle.sid and _alive(m, bundle.block):
            by[m.cls].add(m.coldkey)
    keys = frozenset(by[Cls.OWNER_KEY])
    controlled = frozenset(by[Cls.CONTROLLED] | by[Cls.ROUTER]) - keys          # a linked router is owner side (RULES 10.8)
    side = keys | controlled
    return Sets(keys, controlled, frozenset(by[Cls.PENDING]) - side, frozenset(by[Cls.ROUTER]),
                payout_contracts(m for m in bundle.members if m.sid == bundle.sid and _alive(m, bundle.block)))


def group_of(ck: str, s: Sets, tracing: bool) -> str | None:
    if ck in s.keys:
        return "owner_key"
    if not tracing:
        return None
    if ck in s.controlled:
        return "controlled"
    return None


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
        for ck, x in _backers(bundle, side):
            b = backers.setdefault(ck, [0, 0])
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


def _rug_row(bundle: Bundle, ck: str, group: str | None, p: WalletPoint | None = None) -> dict:
    """`unlocked` (alpha) = what the wallet can sell now; `alpha` = its whole holding (stake + collateral) and `locked` = all its locks on the
    subnet, pledged ones included, both in rao: alpha - locked - miner_deposit = unlocked, not below 0. miner_deposit (rao, only where there is one) = what the wallet put
    down to register miners: part of its stake, and the chain does not let it go (sellable = stake - lock - deposit).
    RULES 10.21: collateral counts as unlocked, except the lock pledged in it. The chain keeps the pledged lock inside the position's
    collateral and outside the stake, so both leave the sum here: the free collateral is unlocked, the other lock bears on the stake."""
    p = p or _point(bundle, ck)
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


def _outside(bundle: Bundle, side: Collection[str]) -> dict[str, WalletPoint]:
    """what each wallet outside the owner side holds, under all its addresses together (RULES 10.3.2)"""
    return {ck: p for ck, p in joined_points(bundle.wallets, bundle.last_key, side).items() if ck not in side}


def _backers(bundle: Bundle, side: Collection[str]) -> Iterator[tuple[str, LockPoint]]:
    """(wallet, lock) of the locks others have on the owner hotkey"""
    for x in bundle.locks_on_owner:
        if x.coldkey not in side:
            yield name if (name := bundle.last_key.get(x.coldkey, x.coldkey)) not in side else x.coldkey, x


def large_holders(bundle: Bundle, side: frozenset[str], circ: int) -> list[str]:
    """wallets outside the owner side with more than 10% of circulating, addresses without a private key left out. Only spot alpha counts here (WalletPoint.holding):
    locked or pledged, but not what a buy-long bought on loan. In Rug risk such a wallet counts with all it can sell, as before"""
    pool = bundle.pool
    assert pool is not None
    return sorted(ck for ck, p in _outside(bundle, side).items() if p.holding(pool) * LINE_DEN > LINE_NUM * circ and not no_key(ck))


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
        got: Collection[str] = bundle.ledgers[True].accounts if tracing and True in bundle.ledgers else ()              # wallets that ever got alpha from the owner
        outside = _outside(bundle, s.side)
        rows = [_rug_row(bundle, ck, g, outside[ck] if g == "large_holder" else None) | ({"has_account": True} if g == "large_holder" and ck in got else {}) for ck, g in sellers]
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


class Step(NamedTuple):
    """one trade that counts in Owner flow"""
    block: int
    idx: int
    tao: float                      # TAO into the pool: a purchase +, a sale -
    row: str                        # the row of the card, one of ROWS


OTHERS = tuple(x.value for x in Line)                                             # the lines of the sales of the owner's alpha outside the owner side's own trades
ROWS = ("own_bought", "own_sold", *OTHERS, "gamma_in", "gamma_out")
SMALL = 0.01                        # a wallet under this share of all counted TAO stands in the one row of the small ones (RULES 10.18 T-c)


def _own_steps(bundle: Bundle, ck: str, start: int) -> tuple[float, list[Step]]:
    """all pool trades of an owner-side wallet in the window: buys + , sells -"""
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
    return RULES.owner_side_flow(buy / RAO, sell / RAO), steps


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


PATH = 12                           # transfers of a way that a row names


def _trail(bundle: Bundle, ledger: Ledger, ck: str, group: Callable[[str], str]) -> dict[str, Any]:
    """what the page says about how a wallet got alpha from the owner: the way step by step with its sums, and its largest transfers, at least one of each step"""
    into, way = [h for h in ledger.trail if bundle.last_key.get(h.dst, h.dst) == ck], way_to(ledger, ck, bundle.last_key)

    def size(h: Hop) -> tuple[int, int, int]:
        return -h.free - h.locked, h.block, h.idx
    largest = [min(step, key=size) for step in way]
    rest = sorted((h for step in way for h in step if h not in largest), key=size)
    named = sorted(largest + rest[:max(PATH - len(largest), 0)], key=lambda h: (h.block, h.idx))
    out: dict[str, Any] = {
        "transfers": len(into), "path_steps": [{"from": x[0].src, "to": x[0].dst, "alpha": sum(h.free + h.locked for h in x) / RAO, "transfers": len(x)} for x in way],
        "path": [{"block": h.block, "event": h.idx, "extrinsic_index": bundle.extrinsics.get((h.block, h.idx)), "from": h.src, "to": h.dst, "alpha": (h.free + h.locked) / RAO} for h in named],
        "path_more": sum(map(len, way)) - len(named)}
    if into:
        first = into[0]
        out |= {"from": first.src, "from_owner": first.step == 1, "from_group": group(first.src), "first_block": first.block, "last_block": into[-1].block}
    return out


def _also_shown(bundle: Bundle, ledger: Ledger, s: Sets, tracing: bool) -> set[str]:
    """large holders and backers of the view that got alpha from the owner: they have a row whether they sold or not, with 0 TAO, so that nobody takes them for strangers to the owner"""
    out = {ck for ck, x in _backers(bundle, s.side if tracing else s.keys) if x.locked > 0}
    if tracing and bundle.pool is not None and "holders" not in bundle.missing:
        with contextlib.suppress(Missing):
            out |= {*large_holders(bundle, s.side, _circulating(bundle))}
    return {ck for ck in out & ledger.accounts.keys() if group_of(ck, s, tracing) is None}


def _went(a: Account, pay: int, paid: int) -> dict[str, float]:
    """where the owner's alpha of an account went over its whole life. pay = the miner pay it got, which never was in the account; paid = what it sent on as miner pay. Both are parts of
    `ended`; the rest of that was burned. got_alpha = held_alpha + owner_lock_alpha + the first five"""
    return {"sold": a.sold / RAO, "sent": (a.passed_on - a.home - a.to_exchange) / RAO, "to_exchange": a.to_exchange / RAO, "ended": (a.ended + pay) / RAO, "home": a.home / RAO, "pay": pay / RAO, "paid": paid / RAO}


def _other_rows(bundle: Bundle, ledger: Ledger, s: Sets, tracing: bool, start: int, shown: Collection[str]) -> tuple[list[dict], dict[str, list[dict]], list[Step]]:
    """what the owner's alpha sold for outside the owner side's own trades -> a row for each wallet that sold, holds a lock of the owner or is one of `shown`, the deposits at exchanges of the
    owner side, and every sale as a step"""
    sales = [x for x in ledger.sales if RULES.in_window(x.block, start, bundle.block)]
    by: dict[str, list[Sold]] = {ck: [] for ck in {*ledger.locks, *shown}}
    for x in sales:
        by.setdefault(x.coldkey, []).append(x)
    rows, own, pay, paid = list[dict](), dict[str, list[dict]](), Counter[str](), Counter[str]()
    miners: dict[str, bool] = {}                             # who got miner pay as a miner, not of a payment router alone -> was one of them judged by a UID, from before the reward events?
    for h in ledger.trail:
        if h.pay == MINER:
            to = bundle.last_key.get(h.dst, h.dst)
            miners[to] = miners.get(to, False) or h.block < REWARDS_FROM
    for h in ledger.trail:
        if h.src != h.dst:                                                                  # else what lay in a contract at its 10th payout: that was in its account
            pay[bundle.last_key.get(h.dst, h.dst)] += h.ended
        if h.pay:
            paid[bundle.last_key.get(h.src, h.src)] += h.ended

    def group(ck: str) -> str:
        return group_of(ck, s, tracing) or "from_owner"
    for ck, mine in sorted(by.items()):
        a, pool = ledger.accounts.get(ck), [x for x in mine if x.exchange is None]
        sent = [{"exchange": x.exchange, "block": x.block, "alpha": x.alpha / RAO, "tao": -x.tao / RAO} for x in mine if x.exchange is not None]
        former = a is not None and a.former is not None or any(x.line is Line.FORMER for x in pool)
        if group_of(ck, s, tracing) is not None and not former and ck not in ledger.locks:          # an owner-side wallet has its own row
            own[ck] = sent
            continue
        rows.append({"coldkey": ck, "group": "former_owner" if former else "from_owner", "tao": -sum(x.tao for x in pool) / RAO, "sold_alpha": sum(x.alpha for x in pool) / RAO, "to_exchange": sent,
                     "line": pool[0].line.value if pool else None, "owner_lock_alpha": ledger.locks.get(ck, 0) / RAO,
                     **({"got_alpha": (a.got + pay[ck]) / RAO, "held_alpha": a.held / RAO, "step": a.step, "owner_lock_released": a.released / RAO, "owner_until": a.former, "went": _went(a, pay[ck], paid[ck])} if a is not None else {}), **({"miner": True, "miner_by_uid": miners[ck]} if ck in miners else {})})
    return rows, own, [Step(x.block, x.idx, -x.tao / RAO, x.line.value) for x in sales]


def _fold(rows: list[dict], total: float, shown: Collection[str]) -> tuple[list[dict], dict[str, Any] | None]:
    """wallets under 1% of the counted TAO that hold no lock of the owner and are none of `shown` stand together in one row: how many, and their TAO on each line"""
    keep, small, n = list[dict](), dict.fromkeys(OTHERS, 0.0), 0
    for r in rows:
        sent = sum(x["tao"] for x in r["to_exchange"])
        if r["owner_lock_alpha"] or r["coldkey"] in shown or abs(r["tao"] + sent) >= SMALL * total:
            keep.append(r)
            continue
        n += 1
        small[Line.EXCHANGE.value] += sent
        if r["line"]:
            small[r["line"]] += r["tao"]
    return keep, {"coldkey": None, "group": "omitted_wallets", "count": n, "tao": sum(small.values())} | small if n else None


def _flow_rows(bundle: Bundle, tracing: bool, start: int, s: Sets, ledger: Ledger) -> tuple[list[dict], list[Step]]:
    shown = _also_shown(bundle, ledger, s, tracing)
    others, sent, steps = _other_rows(bundle, ledger, s, tracing, start, shown)
    rows = []
    for ck in sorted(s.side if tracing else s.keys):
        tao, own = _own_steps(bundle, ck, start)
        rows.append({"coldkey": ck, "group": group_of(ck, s, tracing), "tao": tao} | ({"to_exchange": x} if (x := sent.get(ck)) else {}))
        steps += own
    keep, small = _fold(others, math.fsum(abs(x.tao) for x in steps), shown)
    rows += [r | _trail(bundle, ledger, r["coldkey"], lambda ck: group_of(ck, s, tracing) or "from_owner") for r in keep]
    return [*rows, small] if small else rows, steps


def net_pct(net: float, pool: float) -> float:
    """what ONE trade of the net TAO does to the price, in the pool as it is now (it holds `pool` TAO), by the chain's own swap; the same as Rug risk. Bought (+): that much TAO
    goes in. Sold (-): alpha worth that much at the price of now goes in, x = net / pool, so the price falls to 1 / (1 + x)² of what it was: never by 100%, however big the
    sale. A purchase and a sale of the same size cancel"""
    factor = (1 + abs(net) / pool) ** 2
    return 100 * (factor - 1) if net > 0 else 100 * (1 / factor - 1)


def flow_figures(net: float, days: float, monthly: bool, pool: float | None, why: str = NOT_SUPPLIED) -> dict[str, float | None]:
    """value: the figure that is graded, for the net TAO of the window; monthly (180-day view) for that of an average month, from 30 trading days on. window_pct: the net
    TAO of the whole window at once. pool: TAO in the pool at the score block. Nothing traded = 0%, whatever the pool holds, and so is what is left of a sum of floats that is 0: its sign is chance,
    and 0 is a limit of the grades"""
    if not net:
        return {"value": 0.0, "window_pct": 0.0, "days": days, "pool_now": pool}
    if not pool or pool <= 0:
        raise Missing(f"TAO in the pool at the score block: {why}")
    n = net * MONTH / days if monthly and days >= MONTH else net
    value, whole = (0.0 if abs(x) < RULES.DUST else x for x in (net_pct(n, pool), net_pct(net, pool)))
    return {"value": value, "window_pct": whole, "days": days, "pool_now": pool}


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


def flow_check(bundle: Bundle, view: View, s: Sets | None = None) -> CheckValue:
    """Owner flow: the net TAO of the owner side's own trades and of all sales of alpha from the owner in the window, whoever sold it (RULES 10.3), as one trade on the pool of the score
    block. `value` is the figure that is graded, see flow_figures.
    The rows of the card have TAO alone: tao_<row>, see ROWS."""
    s = s or sets_of(bundle)
    try:
        owner_known(bundle, s)
        start, pool = bundle.window_start.get(view.days), bundle.pool_start.get(view.days)
        if start is None:
            raise Missing(bundle.missing.get(f"pool_start:{view.days}", f"start of the {view.days}-day window not read"))
        if start >= bundle.block:
            raise Missing("window has no blocks yet")
        if (ledger := bundle.ledgers.get(view.tracing)) is None or "ledger" in bundle.missing:
            raise Missing(bundle.missing.get("ledger", "the trail of the owner's alpha is not worked out"))
        first = trades_from(bundle, start)
        rows, steps = _flow_rows(bundle, view.tracing, first, s, ledger)
        gamma, minted = _gamma(bundle, first)
        lines = _row_tao(steps)
        own = sum(r["tao"] for r in rows if r["group"] in SIDE_GROUPS)
        paid = sum(lines[f"tao_{k}"] or 0.0 for k in OTHERS)
        total = own + paid + gamma["gamma_in_mint"] + gamma["gamma_in_routed"] - gamma["gamma_out"]
        parts = flow_figures(total, (bundle.block - start) / BLOCKS_PER_DAY, view.days == 180, bundle.pool.tao_in / RAO if bundle.pool else None, bundle.missing.get("pool", NOT_SUPPLIED))
    except (Missing, RULES.MissingInput) as why:
        return _null(why)
    value = parts.pop("value") or 0.0
    rows += [{"coldkey": None, "group": k, "tao": -v if k == "gamma_out" else v} for k, v in gamma.items() if v]
    return _graded("imp", value, rows, parts | {"tao": total, "own": own, "paid": paid, **gamma,
                                                "pool_start": pool.tao_in / RAO if pool is not None and pool.tao_in > 0 else None, **lines, **{k: v for k, v in _row_tao(minted).items() if "gamma" in k}})


SIDE_GROUPS = frozenset({"owner_key", "controlled"})


# ---------------------------------------------------------------- the four views
def final_grade(lock: CheckValue, rug: CheckValue, cut: CheckValue, flow: CheckValue) -> int | None:
    """the weakest check; a missing check gives no score unless another check is already at 0 (RULES 10.4 / 10.15 T3)"""
    return RULES.grade({"size": lock.value, "rug": rug.value, "nc": cut.value, "imp": flow.value,
                        "nothing_kept": not_judged(cut.parts)})


def _why_unrated(bundle: Bundle, grade: int | None, checks: Mapping[str, CheckValue]) -> str | None:
    if bundle.block - (bundle.window_start[180] or 0) < NEW_DAYS * BLOCKS_PER_DAY:              # the start of trading when that is inside the window; before it: since the registration
        return RULES.NEW_VIEW_REASON
    if grade is not None:
        return None
    return "; ".join(f"{k}: {c.why_null or 'no value'}" for k, c in checks.items() if c.grade is None) or "no value"


def _view(bundle: Bundle, view: View, s: Sets, cut: CheckValue, core: CheckValue) -> Result:
    lock, rug = lock_check(bundle, view.tracing, s), rug_check(bundle, view.tracing, s)
    flow = flow_check(bundle, view, s)
    cut = again(cut, "cut")                                             # it can be of an hour before the limits changed
    lock, rug, cut, flow, core = (c if c.value is None or math.isfinite(c.value) else _null(NO_NUMBER) for c in (lock, rug, cut, flow, core))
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
    ledgers = {} if bundle.retrace is None else bundle.retrace(out)                  # who is owner side decides the trail
    return replace(bundle, members=out, ledgers=ledgers)


def _options(m: Member) -> tuple[Cls | None, ...]:
    """what a pending row can turn out to be; its sign says which question is open (detect.py)"""
    if m.sign == "unsettled_owner_change":
        return None, Cls.OWNER_KEY
    if m.sign in ("unsettled_pass_on", "unsettled_miner_read", "unsettled_leg"):          # paid or not: no check asks
        return (None,)
    return None, Cls.CONTROLLED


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
    options = {ck: o for ck, o in options.items() if len(o) > 1}
    if not options:
        return False
    if len(options) > MAX_PENDING:
        return True
    grades, zero = set(), True
    for combo in itertools.product(*options.values()):
        b = _settled(bundle, dict(zip(options, combo, strict=True)))
        r = _view(b, view, sets_of(b), cut_of(b, view) if cut_of else cut, core)
        grades.add(r.grade)
        zero = zero and 0 in (r.lock.grade, r.rug.grade, r.flow.grade)
    return len(grades) > 1 or None in grades or not (zero or cut_of)          # a combination without a value can change it too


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
    out = {}
    for view in View:
        c = (cut or {}).get(view) or _null(NOT_SUPPLIED)
        k = (core or {}).get(view) or _null(NOT_SUPPLIED)
        r = _view(bundle, view, s, c, k)
        if s.pending and r.why_unrated is None and pending_matters(bundle, view, c, k, s.pending, cut_of):
            r = replace(r, grade=None, why_unrated="a possible link is not settled: " + ", ".join(sorted(s.pending)))
        out[view] = r
    return out


def null_results(sid: SubnetId, block: int, why: str) -> dict[View, Result]:
    """no value anywhere, with the reason: a subnet that could not be scored is shown as such, never left out"""
    return {v: Result(sid, v, block, None, why, *(_null(why) for _ in range(5))) for v in View}


TRAIL = ("to_exchange", "sold_alpha", "line", "owner_lock_alpha", "got_alpha", "held_alpha", "step", "owner_lock_released", "owner_until", "transfers", "path", "path_steps", "path_more", "from", "from_owner",
         "from_group", "first_block", "last_block")
GROUP_ORDER = ("owner_key", "controlled", "former_owner", "from_owner", "large_holder", "backer")


def wallet_rows(result: Result) -> list[dict]:
    """every wallet once, with each amount of it that counts in the view: locked, unlocked (alpha) and traded TAO. The columns add up to
    the numerators of the three checks, with the row of the small wallets of Owner flow, which has no wallet of its own."""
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
            w.update({k: v for k, v in r.items() if k in TRAIL})
    return sorted(rows.values(), key=lambda w: (GROUP_ORDER.index(w["group"]), -w["locked_alpha"] - w["unlocked_alpha"], w["coldkey"]))
