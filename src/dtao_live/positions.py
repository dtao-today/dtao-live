"""Open and ended positions of the Lending pallet: longs (the holder gets the borrowed TAO), buy-longs (it buys alpha at once) and shorts. Pure, but for read().

What is open comes from the chain's own maps at the score block: borrowed TAO, lent alpha and the opening block are fields of a position and never change while it is open
(interest is paid out of the collateral). A coldkey swap moves the row to the new wallet and keeps the opening block. The price effect of the opening comes from the amounts
of the opening event, or, for a buy-long from before our own index, from our own pool of the block before (pool_grid.py). What ended comes from the events.
Rules: pallets/lending of the runtime, buy_longs.rs, longs.rs, positions.rs."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from .db.codec import Row
from .model import PoolPoint, SubnetId
from .reads import ReadError, account, integer, prefix, ss58

if TYPE_CHECKING:
    from .reads import PinnedReader

LONG, BUY_LONG, SHORT = "long", "buy-long", "short"
MAPS = {LONG: "LongPositions", BUY_LONG: "BuyLongPositions", SHORT: "Positions"}
FEE = 33 / 65535                       # swap fee: the buy of a buy-long and the sale of a short pay it, trades the chain makes do not
P = "Lending."
OPENED = {P + "LongOpened": LONG, P + "BuyLongOpened": BUY_LONG, P + "PositionOpened": SHORT}
ENDED = {P + "LongClosed": (LONG, "closed"), P + "LongDefaulted": (LONG, "defaulted"), P + "LongExpired": (LONG, "expired"),
         P + "BuyLongClosed": (BUY_LONG, "closed"), P + "BuyLongDefaulted": (BUY_LONG, "defaulted"), P + "BuyLongExpired": (BUY_LONG, "expired"),
         P + "PositionClosed": (SHORT, "closed"), P + "ShortDefaulted": (SHORT, "defaulted"), P + "ShortExpired": (SHORT, "expired"), P + "ShortSettledOnDissolution": (SHORT, "subnet dissolved"),
         P + "LongSettledOnDissolution": (LONG, "subnet dissolved")}
LIFTED, REKEYED = P + "ShortLifted", P + "PositionRekeyed"
NAMES = frozenset({*OPENED, *ENDED, LIFTED, REKEYED})
Reserves = tuple[float, float]         # TAO and alpha in the pool


@dataclass(frozen=True, slots=True)
class Position:
    """amounts in rao. None = not known; effect_open None: `why` says the reason"""
    netuid: int
    coldkey: str
    kind: str
    borrowed_tao: int                      # TAO taken out of the pool. A short: the TAO taken out beside the alpha, which stays the pool's
    lent_alpha: int                        # alpha taken out of the pool with it. A short: the borrowed alpha it sold
    proceeds: int = 0                      # a short: the TAO its sale paid when it was opened
    minted: bool = False                   # a short whose alpha was made, not taken out of the pool
    opened: int | None = None              # block
    effect_open: float | None = None       # percent the price moved by the opening
    why: str = ""
    ended: int | None = None               # block
    how: str = ""                          # closed | defaulted | expired | subnet dissolved


# ---------------------------------------------------------------- what is open
def read(r: PinnedReader) -> list[Position]:
    """every open position at the pinned block; as many as the chain counts"""
    out = of_state({kind: r.map("Lending", item) for kind, item in MAPS.items()})
    key = prefix("Lending", "TotalPositions")
    if len(out) != (count := int.from_bytes(r.storage([key])[key] or b"", "little")):
        raise ReadError(f"lending: {len(out)} positions read, the chain counts {count}")
    return out


def of_state(rows: Mapping[str, Iterable[tuple[Any, Any]]]) -> list[Position]:
    """{kind: rows of its map, (netuid, coldkey) -> value}"""
    out = []
    for kind, item in MAPS.items():
        for k, v in rows.get(kind, ()):
            n, ck, opened = integer(k[0], "netuid"), account(k[1]), integer(v["opened_at"], "opened_at")
            if kind == SHORT:
                out.append(Position(n, ck, kind, integer(v["lifted_tao"], "lifted_tao"), integer(v["q"], "q"), integer(v["proceeds"], "proceeds"), _minted(v["kind"], item), opened))
            else:
                out.append(Position(n, ck, kind, integer(v["lifted_tao"], "lifted_tao"), integer(v["lifted_alpha"], "lifted_alpha"), opened=opened))
    return sorted(out, key=lambda p: (p.netuid, p.opened or 0, p.coldkey))


def _minted(v: Any, item: str) -> bool:
    name = next(iter(v)) if isinstance(v, Mapping) else v
    if name not in ("Mint", "Lift"):
        raise ReadError(f"lending: {item} of a kind we do not know: {str(name)[:40]}")
    return bool(name == "Mint")


# ---------------------------------------------------------------- the price
def opening(p: Position, pool: PoolPoint | None, bought: int | None = None) -> Position:
    """with the price effect of its opening. pool: just before it (a buy-long whose event we do not have, a minted short). bought: what a buy-long bought, from its event"""
    effect: float | None = None
    if p.kind == LONG:
        effect = 0.0                                       # both sides leave the pool in its ratio
    elif p.kind == BUY_LONG and bought:
        effect = (p.lent_alpha * (1 - FEE) / bought) ** 2 - 1
    elif p.kind == BUY_LONG and pool is not None and pool.tao_in > p.borrowed_tao:
        effect = (1 - p.borrowed_tao / pool.tao_in) ** -2 - 1
    elif p.kind == SHORT and not p.minted and p.borrowed_tao:
        effect = min(1.0, p.proceeds / (1 - FEE) / p.borrowed_tao) ** 2 - 1
    elif p.kind == SHORT and p.minted and pool is not None and pool.tao_in:
        effect = (1 - p.proceeds / (1 - FEE) / pool.tao_in) ** 2 - 1
    return replace(p, why="the pool just before the opening is not known") if effect is None else replace(p, effect_open=100 * effect)


def closing(pool: Reserves, p: Position) -> Reserves:
    """the pool after the holder closed it. Not in it: the interest of the last hours, and that the chain refuses a close the collateral cannot pay"""
    tao, alpha = pool
    if p.kind == LONG:
        return tao + p.borrowed_tao, alpha + p.lent_alpha
    if p.kind == BUY_LONG:                                 # sells what the pool pays the borrowed TAO for, pays that back, and the lent alpha goes back
        if p.borrowed_tao >= tao:
            raise ValueError(f"SN{p.netuid}: a buy-long of {p.borrowed_tao} rao in a pool of {tao:.0f}")
        return tao, alpha * tao / (tao - p.borrowed_tao) + p.lent_alpha
    if p.lent_alpha >= alpha:
        raise ValueError(f"SN{p.netuid}: a short of {p.lent_alpha} rao alpha in a pool of {alpha:.0f}")
    paid = min(tao * p.lent_alpha / (alpha - p.lent_alpha), p.proceeds)             # it buys its alpha back; what the pool would gain over the opening is burned
    return tao + paid + p.borrowed_tao, alpha - (p.lent_alpha if p.minted else 0)


def price_if_closed(pool: PoolPoint, positions: Iterable[Position]) -> float:
    """percent the price would move if all of them were closed now, one after the other"""
    tao, alpha = float(pool.tao_in), float(pool.alpha_in)
    for p in positions:
        tao, alpha = closing((tao, alpha), p)
    return 100 * (tao / alpha * pool.alpha_in / pool.tao_in - 1)


# ---------------------------------------------------------------- the events
def wallet_of(r: Row, key: str = "who") -> str | None:
    raw = ((r.extra or {}).get("raw") or {}).get(key)
    return ss58(r.ck) if key == "who" and r.ck else None if raw is None else account(raw)


def _amount(r: Row, name: str) -> int | None:
    """a field of an event, decoded into a column or not"""
    x = r.extra or {}
    v = {"liftedTao": r.amount, "liftedAlpha": r.amount2}.get(name) if "raw" not in x else x["raw"].get(name)
    return v if v is not None else x.get(name)


def of_events(rows: Iterable[Row]) -> tuple[dict[tuple[int, str, str], Position], list[Position], dict[tuple[int, str, str, int], int]]:
    """(open at the end, ended, what each buy-long bought: (netuid, wallet, kind, block) -> alpha) of all rows with one of NAMES since the index began.
    The wallet is the one that holds the position at the end: a coldkey swap carries it on"""
    open_: dict[tuple[int, str, str], Position] = {}
    ended: list[Position] = []
    bought: dict[tuple[int, str, str, int], int] = {}
    lifted: dict[tuple[int, str, int], int] = {}
    for r in sorted(rows, key=lambda r: (r.block, r.idx)):
        n, who = r.netuid, wallet_of(r)
        if n is None:
            continue
        if r.name == REKEYED:
            old, new = wallet_of(r, "old"), wallet_of(r, "new")
            for kind in MAPS:
                if old and new and (p := open_.pop((n, old, kind), None)):
                    open_[n, new, kind] = replace(p, coldkey=new)
                    if p.opened is not None and (b := bought.pop((n, old, kind, p.opened), None)):
                        bought[n, new, kind, p.opened] = b
        elif who is None:
            continue
        elif r.name == LIFTED:
            lifted[n, who, r.block] = _amount(r, "liftedTao") or 0
        elif kind := OPENED.get(r.name):
            if kind == SHORT:
                p = Position(n, who, kind, lifted.get((n, who, r.block), 0), _amount(r, "q") or 0, _amount(r, "proceeds") or 0, (n, who, r.block) not in lifted, r.block)
            else:
                p = Position(n, who, kind, _amount(r, "liftedTao") or 0, _amount(r, "liftedAlpha") or 0, opened=r.block)
            open_[n, who, kind] = p
            if b := _amount(r, "alphaBought"):
                bought[n, who, kind, r.block] = b
        elif r.name in ENDED:
            kind, how = ENDED[r.name]
            if r.name == P + "LongSettledOnDissolution" and (n, who, LONG) not in open_:                     # the same event for both kinds of long
                kind = BUY_LONG
            p = open_.pop((n, who, kind), None) or Position(n, who, kind, (_amount(r, "liftedTao") or 0) if kind != SHORT else 0, _amount(r, "alpha") or 0, why="opened before our event index began")
            ended.append(replace(p, ended=r.block, how=how))
    return open_, ended, bought


def with_openings(state: Sequence[Position], bought: Mapping[tuple[int, str, str, int], int], pools: Mapping[tuple[int, int], PoolPoint]) -> list[Position]:
    """the open positions of a score block with the price effects of their openings. pools: (netuid, block before the opening) -> our own pool (PoolGrid.at(needed()))"""
    return [opening(p, pools.get((p.netuid, (p.opened or 0) - 1)), bought.get((p.netuid, p.coldkey, p.kind, p.opened or 0))) for p in state]


def needed(state: Iterable[Position], bought: Mapping[tuple[int, str, str, int], int], sids: Mapping[int, SubnetId]) -> set[tuple[SubnetId, int]]:
    """the pools with_openings() asks for: only where neither the position nor an event tells the effect"""
    return {(sids[p.netuid], p.opened - 1) for p in state if p.opened and p.netuid in sids
            and ((p.kind == BUY_LONG and (p.netuid, p.coldkey, p.kind, p.opened) not in bought) or p.minted)}
