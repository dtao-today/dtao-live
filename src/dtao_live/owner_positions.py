"""The open longs and shorts of the owner side for the card "Owner longs and shorts" (settings.owner_positions). Beside the scores, never in them: one read of its own at the
score block, a few seconds at most. When it fails the subnet files have no such field and the status page says why; every score and price goes on.

The field "positions" of each view of a subnet file, beside "flow" (amounts in TAO and alpha, effects in percent; Tracing off = the owner's keys, on = also the wallets he controls):
  longs_tao, shorts_tao, net_tao   long: the TAO borrowed; short: the TAO its sale paid when it was opened; net = longs - shorts
  rows   coldkey, group (owner_key | controlled), kind (long | short), tao, alpha (of a long: taken out of the pool with the TAO; of a short: what it borrowed and sold), opened (block),
         id (names the position within the subnet), time, tx (block-extrinsic of the opening, null = from before our event index), open_pct = what the opening did to the price,
         about = open_pct is worked out from our pool of the block before and not from the amounts of the opening event, close_pct = what closing this position alone would do now
Nothing open = zeros and no rows. Not read = the values of the last read, with "as_of" = the block of it; without one since the start the three numbers are null, no rows, and "why"
says it. No field = switched off."""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, NamedTuple

from . import positions as X
from .held import stamp
from .model import RAO, Cls, Member, PoolPoint, SubnetId, View
from .nodes import Nodes, within
from .pool_grid import PoolGrid
from .reads import Pin, PinnedReader
from .redact import clean

if TYPE_CHECKING:
    from .cycle import Outcome
    from .db.codec import Row
    from .pgsource import PgSource

log = logging.getLogger("dtao.positions")
WAIT_S = 5.0                          # seconds for the read, over all nodes
AGAIN = 7200                          # blocks: all events of the positions are taken from the database anew once a day (a repair can have replaced some)
SIDE = {Cls.OWNER_KEY: "owner_key", Cls.CONTROLLED: "controlled", Cls.ROUTER: "controlled"}
Rows = Mapping[int, list[dict[str, Any]]]                            # netuid -> the rows of its card
Key = tuple[int, str, int]            # netuid, kind, opening block: with the wallet it is one position; a coldkey swap changes the wallet alone
Field = dict[str, Any]
NOT_READ: Field = {"longs_tao": None, "shorts_tao": None, "net_tao": None, "rows": [], "why": "not available at this block"}


class Opening(NamedTuple):
    effect: float | None = None
    about: bool = False
    tx: str | None = None


def roles(members: Iterable[Member], block: int) -> dict[str, str]:
    """wallet -> its role on the subnet at the block: the owner's own key first"""
    out: dict[str, str] = {}
    for m in members:
        if (role := SIDE.get(m.cls)) and m.from_block <= block and (m.to_block is None or m.to_block > block) and out.get(m.coldkey) != "owner_key":
            out[m.coldkey] = role
    return out


def tao_of(p: X.Position) -> float:
    return (p.proceeds if p.kind == X.SHORT else p.borrowed_tao) / RAO


def rows_of(mine: Iterable[tuple[X.Position, str, Opening]], pool: PoolPoint | None, time: Callable[[int], str]) -> list[dict[str, Any]]:
    """mine: (position, group, its opening) of one subnet; the largest first"""
    rows = []
    for p, group, o in mine:
        try:
            close = X.price_if_closed(pool, [p]) if pool is not None and pool.tao_in > 0 and pool.alpha_in > 0 else None
        except ValueError:                                                  # more was borrowed than the pool holds now
            close = None
        kind = "short" if p.kind == X.SHORT else "long"
        rows.append({"coldkey": p.coldkey, "group": group, "kind": kind, "tao": tao_of(p), "alpha": p.lent_alpha / RAO, "opened": p.opened, "id": f"{p.opened}-{p.kind}-{p.coldkey[:8]}",
                     "time": time(p.opened or 0), "tx": o.tx, "open_pct": o.effect, "about": o.about, "close_pct": close})
    return sorted(rows, key=lambda r: (-r["tao"], r["coldkey"], r["kind"]))


def field(rows: list[dict[str, Any]], tracing: bool) -> Field:
    rows = [r for r in rows if tracing or r["group"] == "owner_key"]
    longs, shorts = (round(sum(r["tao"] for r in rows if r["kind"] == k), 9) for k in ("long", "short"))
    return {"longs_tao": longs, "shorts_tao": shorts, "net_tao": round(longs - shorts, 9), "rows": rows}


class OwnerPositions:
    def __init__(self, source: PgSource, nodes: Nodes):
        self.source, self.nodes = source, nodes
        self.grid = PoolGrid(source.points, source.pool_trades)             # its own: the one of the scores keeps the trades of the window starts
        self.note = "nothing read yet"
        self._events: list[Row] = []
        self._upto, self._since = 0, 0                                      # events up to this block; the last time they were all taken anew
        self._last: tuple[int, dict[int, tuple[SubnetId, list[dict[str, Any]]]]] | None = None       # (block, netuid -> the subnet, its rows) of the last read that went well
        self._opening: dict[tuple[str, Key], Opening] = {}                  # (wallet, position): it never changes

    def step(self, out: Outcome, at: datetime) -> tuple[Rows | None, int | None]:
        """(netuid -> the rows of every subnet, None): of the score block. It cannot be read: (those of the last read, its block), or (None, None) without one"""
        try:
            with within(WAIT_S):
                state = self.nodes.aside(out.block, "positions", lambda node: X.read(PinnedReader(node.link(), Pin(out.block, out.state.block_hash))))
            got = self._fields(out, at, state)
        except Exception as e:  # noqa: BLE001 - a card is no reason to stop a score
            why = clean(f"{type(e).__name__}: {e}")
            log.warning("block %s: positions: %s", out.block, why[:300])
            self.note = f"block {out.block}: not known: {why[:200]}" + (f". The cards show block {self._last[0]}" if self._last else "")
            if self._last is None:
                return None, None
            block, had = self._last                                         # a number that was given to a new subnet since has none
            return {n: rows for n, (sid, rows) in had.items() if n in out.state.subnets and out.state.subnets[n].sid == sid}, block
        self._last = out.block, {n: (out.state.subnets[n].sid, rows) for n, rows in got.items()}
        self.note = f"block {out.block}: {len(state)} open positions, {sum(map(len, got.values()))} of them of an owner side"
        return got, None

    def _fields(self, out: Outcome, at: datetime, state: list[X.Position]) -> dict[int, list[dict[str, Any]]]:
        sids = {n: s.sid for n, s in out.state.subnets.items() if n}
        who = {n: roles(self.source.members(sids[n], out.block), out.block) for n in {p.netuid for p in state} if n in sids}
        mine = self._opened([p for p in state if p.coldkey in who.get(p.netuid, {})], out)

        def time(block: int) -> str:
            return stamp(self.source.points.block_time(block) or at - timedelta(seconds=12 * (out.block - block)))
        return {n: rows_of([(p, who[n][p.coldkey], o) for p, o in mine if p.netuid == n], out.state.pools.get(n), time) for n in sids}

    def _opened(self, mine: list[X.Position], out: Outcome) -> list[tuple[X.Position, Opening]]:
        """with what their openings did to the price"""
        def key(p: X.Position) -> tuple[str, Key]:
            return p.coldkey, (p.netuid, p.kind, p.opened or 0)
        if new := [p for p in mine if key(p) not in self._opening]:
            events = self._rows(out.block)
            _open, _ended, bought = X.of_events(events)
            pools, why = self.grid.at(X.needed(new, bought, {n: s.sid for n, s in out.state.subnets.items()}))
            if why:
                log.info("the pool before an opening is not known: %s", "; ".join(sorted(why.values())[:3]))
            tx = {(r.netuid, X.OPENED[r.name], r.block, X.wallet_of(r)): f"{r.block}-{r.xt}" for r in events if r.name in X.OPENED and r.xt is not None}
            for p in X.with_openings(new, bought, pools):
                if p.effect_open is not None:
                    about = (p.netuid, (p.opened or 0) - 1) in pools and (p.netuid, p.coldkey, p.kind, p.opened or 0) not in bought
                    same = [x for (n, kind, b, who), x in tx.items() if (n, kind, b) == key(p)[1] and who in self._names(events, p)]
                    self._opening[key(p)] = Opening(p.effect_open, about, same[0] if same else None)
        self._opening = {key(p): self._opening[key(p)] for p in mine if key(p) in self._opening}
        return [(p, self._opening.get(key(p), Opening())) for p in mine]

    @staticmethod
    def _names(events: Iterable[Row], p: X.Position) -> set[str | None]:
        """the wallet of the position and those it was swapped from: the opening event names the first one"""
        names: set[str | None] = {p.coldkey}
        for r in sorted((r for r in events if r.name == X.REKEYED and r.netuid == p.netuid), key=lambda r: -r.block):
            if X.wallet_of(r, "new") in names:
                names.add(X.wallet_of(r, "old"))
        return names

    def _rows(self, block: int) -> list[Row]:
        if block - self._since >= AGAIN or block < self._upto:
            self._events, self._upto, self._since = [], 0, block
        self._events += self.source.store.named_rows(X.NAMES, self._upto, block)
        self._upto = block
        return self._events


def add(docs: Mapping[int, dict[str, Any]], rows: Rows | None, as_of: int | None = None) -> None:
    """into the views of the subnet files; rows None = not read at this block, nor before; as_of: the earlier block they are of"""
    for n, doc in docs.items():
        for v, view in doc["views"].items():
            view["positions"] = NOT_READ if rows is None or n not in rows else field(rows[n], View(v).tracing) | ({} if as_of is None else {"as_of": as_of})


def copy(docs: Mapping[int, dict[str, Any]], results: Mapping[str, dict[str, Any]]) -> None:
    """the same into results.json of the page builder, beside "flow"; nothing when the part is off"""
    for n, doc in docs.items():
        for v, view in doc["views"].items():
            if "positions" in view and v in results.get(str(n), {}):
                results[str(n)][v]["positions"] = view["positions"]
