"""The whole trail of the owner's alpha of one subnet as one file (data/trail/<netuid>.json): every wallet that ever got alpha from the owner with its account, every transfer that carried it,
every counted sale. So a reader can follow all of it since the registration and add up every number of Owner flow. Pure: no file, network, clock or environment.

The numbers are those of ledger.py: `walk` here is its walk with a pencil in the hand, the same ledger comes out. All amounts are whole rao.

  time       of `block`, UTC. rules = the version of the rules. names = place in `accounts` -> name, of the listed exchanges
  accounts   addresses; everywhere else a wallet is its place in this list. In `transfers` and `trades` the address that stands on chain: that can be an earlier key of a wallet, also behind its swap
  transfers  the alpha transfers of the trail, in columns: block, event, extrinsic, from, to, alpha (all alpha of the transfer)
  trades     the counted trades, in columns: block, event, extrinsic, wallet, buy (1/0), alpha, tao (whole trade, as the chain wrote it)
  views      off, on (Tracing), each with
    wallets  (a role holds for the earlier keys of the wallet too)
             one row for a wallet that has or had alpha from the owner, see WALLET. got + start + bought = sold + sent + to_exchange + ended + home + held + locked.
             sold_as_owner: what it sold while it was on the owner side, beside its account; a wallet can be here for that alone
    owners   the owner side: wallet, role, from block, to block (null: still)
    edges    transfer (its place in `transfers`), free, locked (the owner's part), ended (of it: miner pay or burned, all or nothing), mined and used (always null since miner pay is in full), kind
             (KINDS), own (1: the sender was on the owner side, all of it is the owner's; 0: it came out of the sender's account), pay (PAYS: why it is miner pay)
    entries  what changed an account without a transfer: block, event, what (ENTRIES), wallet, other wallet, rao. start: what it held when it stopped being an owner's wallet. joined: it became
             one (with another wallet: by a swap to that key), its alpha is home. swapped: the account goes on under the other key. paid_in: a contract paid its 10th wallet, what
             of the owner's alpha still lay in it is miner pay. let_go: a payout contract sent on (to the other wallet) alpha of the owner's that somebody else had put in: it is not followed any more, and in `sent` of the
             contract's row
    sales    trade (its place in `trades`) or null for a deposit at an exchange, transfer (of the deposit), wallet, alpha (the owner's part), tao, line, account (rao of it that came out of
             the wallet's account; 0: sold while the wallet was itself on the owner side, as a former owner before he left; null: a deposit). `account` adds up to sums.sold.
             block: null, but for what an owner's lock released at an exchange (no trade and no transfer)
    sums     left = sold + to_exchange + ended + home + let_go + held + locked, over the whole life
    lines    30 and 180: the block after which the window starts, and the TAO of each line of the Owner flow card (null: the window has no value)"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from typing import Any

from .ledger import CONTRACT, MINER, ROUTER, ZERO, Account, Feed, Gone, Hop, Ledger, Rekeyed, Term, _Ledger, _Went
from .limits import RULES_VERSION
from .model import Bundle, Cls, Kind, Member, Move
from .score import Sets, sets_of, trades_from

SCHEMA = 1
WINDOWS = (30, 180)
KINDS = ("transfer", "home", "exchange", "burn", "miner", "router", "protocol")
PAYS = ("", MINER, ROUTER, CONTRACT)                              # to a miner, paid out by a payment router, into a payout contract
ENTRIES = ("start", "bought", "joined", "swapped", "burned", "taken", "paid_in", "let_go")
At = tuple[int, int]


@dataclass(slots=True)
class Row:
    """a wallet's account over its whole life, in rao. In: got (with what ended as its pay), start (what it held when it stopped being an owner's wallet, or became a payout contract), bought
    (what a wallet that joined the owner side later had bought before). Out: the others; `held` and `locked` are what is there now"""
    wallet: str
    got: int = 0
    start: int = 0
    bought: int = 0
    sold: int = 0
    sent: int = 0
    to_exchange: int = 0
    ended: int = 0
    home: int = 0
    held: int = 0
    locked: int = 0
    first: int = 0
    last: int = 0
    steps: int | None = None                                     # transfers from the owner side, the shortest way, as far as they came by one
    keys: list[str] = field(default_factory=list)                # its earlier keys

    def rest(self) -> int:
        return self.got + self.start + self.bought - sum(getattr(self, k) for k in OUT)

    def join(self, b: Row) -> None:
        for k in ("got", "start", "bought", *OUT):
            setattr(self, k, getattr(self, k) + getattr(b, k))
        self.first, self.last, self.keys = min(self.first, b.first), max(self.last, b.last), [*self.keys, *b.keys]
        self.steps = min((x for x in (self.steps, b.steps) if x is not None), default=None)


OUT = ("sold", "sent", "to_exchange", "ended", "home", "held", "locked")


@dataclass(frozen=True, slots=True)
class Edge:
    hop: Hop
    kind: str
    own: bool                                                    # the sender was on the owner side: all of it is the owner's, and it comes from no account


@dataclass(frozen=True, slots=True)
class Entry:
    block: int
    idx: int
    what: str
    wallet: str
    other: str | None
    alpha: int


@dataclass(slots=True)
class Book:
    rows: list[Row] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    entries: list[Entry] = field(default_factory=list)
    trades: dict[At, tuple[Move, int]] = field(default_factory=dict)              # the sales the ledger looked at, with the rao that came out of the account
    exchanges: frozenset[str] = frozenset()
    routers: frozenset[str] = frozenset()                        # payment routers
    contracts: frozenset[str] = frozenset()                      # payout contracts
    protocol: set[str] = field(default_factory=set)              # accounts without a key that hold a lock of the owner
    aliases: Mapping[tuple[int, int, str], str] = field(default_factory=dict)     # Feed.aliases

    def on_chain(self, block: int, idx: int, wallet: str) -> str:
        """the address that stands in this event: an old key that is used again counts with its wallet, and the file shows what the chain has"""
        return self.aliases.get((block, idx, wallet), wallet)


@dataclass(slots=True)
class Recorded(Ledger):
    book: Book = field(default_factory=Book)
    terms: Mapping[str, Sequence[Term]] = field(default_factory=dict)


class _Recorder(_Ledger):
    """ledger.py decides everything; each step here looks at the sums before and after it"""

    def __init__(self, f: Feed):
        super().__init__(f)
        self.book, self.row_of = Book(exchanges=self.exchanges, routers=frozenset(f.routers), contracts=frozenset(f.contracts), aliases=f.aliases), dict[str, Row]()

    def row(self, ck: str, block: int) -> Row:
        r = self.row_of.get(ck)
        if r is None:
            r = self.row_of[ck] = Row(ck, first=block)
            self.book.rows.append(r)
        r.last = max(r.last, block)
        return r

    def note(self, block: int, idx: int, what: str, ck: str, alpha: int, other: str | None = None) -> None:
        self.book.entries.append(Entry(block, idx, what, ck, other, alpha))

    # ---- what comes in without a transfer
    def _bought(self, m: Move) -> None:
        was = self.out.totals.left
        super()._bought(m)
        if new := self.out.totals.left - was:
            self.row(m.coldkey, m.block).bought += new
            self.note(m.block, m.event_idx, "bought", m.coldkey, new)

    def _start(self, ck: str, block: int, alpha: int, idx: int = -1) -> None:
        if alpha:
            self.row(ck, block).start += alpha
            self.note(block, idx, "start", ck, alpha)

    def _leaves(self, ck: str, t: Term) -> None:
        was = self.out.totals.left
        super()._leaves(ck, t)
        self._start(self.f.whose(ck, t.until or 0), t.until or 0, self.out.totals.left - was)

    def _pays_out(self, ck: str, at: At) -> None:
        was, done = self.out.totals.left, self.out.totals.ended
        super()._pays_out(ck, at)
        self._start(ck, at[0], self.out.totals.left - was, at[1])
        self._end(ck, *at, "paid_in", self.out.totals.ended - done)

    # ---- what goes out without one
    def _joins(self, ck: str, t: Term) -> None:
        was = self.out.totals.home
        super()._joins(ck, t)
        if new := self.out.totals.home - was:
            self.row(ck, t.since).home += new
            self.note(t.since, -1, "joined", ck, new)

    def _rekey(self, x: Rekeyed) -> None:
        was, went = self.out.totals.home, (a.held if (a := self.out.accounts.get(x.old)) is not None else 0) + round(self.locks.lying(x.old))
        super()._rekey(x)
        if new := self.out.totals.home - was:
            self.row(x.old, x.block).home += new
            self.note(x.block, x.idx, "joined", x.old, new, x.new)
        if (r := self.row_of.pop(x.old, None)) is None or self.side(x.new, x.block):            # its account ended with the swap: the row stays under the old key
            return
        self.note(x.block, x.idx, "swapped", x.old, went, x.new)
        if (b := self.row_of.get(x.new)) is not None:
            r.join(b)
            self.book.rows.remove(b)
        r.wallet, r.keys = x.new, [*r.keys, x.old]
        self.row_of[x.new] = r

    def _burn(self, g: Gone) -> None:
        was = self.out.totals.ended
        super()._burn(g)
        self._end(g.coldkey, g.block, g.idx, "burned", self.out.totals.ended - was)

    def _taken(self, ck: str, amount: float) -> None:
        super()._taken(ck, amount)
        self._end(ck, self.locks.now, -1, "taken", round(amount))

    def _end(self, ck: str, block: int, idx: int, what: str, alpha: int) -> None:
        if alpha:
            self.row(ck, block).ended += alpha
            self.note(block, idx, what, ck, alpha)

    # ---- transfers
    def _leave(self, m: Move) -> None:
        q = self.along.get((m.block, m.coldkey, m.peer or ""))
        went, side, gone = q[0] if q else _Went(0, ()), self.side(m.coldkey, m.block), self.out.totals.let_go
        super()._leave(m)
        if gone := self.out.totals.let_go - gone:
            self.row(m.coldkey, m.block).sent += gone
            self.note(m.block, m.event_idx, "let_go", m.coldkey, gone, m.peer)
        if m.kind is not Kind.XFER_OUT or m.peer is None or m.peer == m.coldkey or self.contract(m.coldkey, (m.block, m.event_idx)):
            return
        if m.peer != ZERO and self.f.keyless(m.peer) and (ours := min(round(went.amount), m.alpha or 0)):
            if not side:
                self.row(m.coldkey, m.block).sent += ours
            self.row(m.peer, m.block).got += ours
            self.book.protocol.add(m.peer)
            self.book.edges.append(Edge(Hop(m.block, m.event_idx, m.coldkey, m.peer, 0, ours, 0, m.alpha or 0), "protocol", side))

    def _arrive(self, m: Move, free: int, locked: int, step: int, sender: Account | None, parts: Sequence[Any]) -> None:
        n = len(self.out.trail)
        super()._arrive(m, free, locked, step, sender, parts)
        if len(self.out.trail) == n:
            return
        hop, whole, dst = self.out.trail[-1], free + locked, m.peer or ""
        src = None if self.side(m.coldkey, m.block) else self.row(m.coldkey, m.block)
        if hop.pay:                                              # first: a payout contract is on the owner side
            kind, out = "miner", {"sent": whole}
            r = self.row(dst, m.block)
            r.got += whole
            r.ended += whole
        elif self.side(dst, m.block):
            kind, out = "home", {"home": whole}
        elif self.router(dst, m.block) and dst not in self.exchanges:
            kind, out = "router", {"sent": whole}
            self.row(dst, m.block).got += whole
        elif dst == ZERO:
            kind, out = "burn", {"ended": whole}
        elif dst in self.exchanges:
            kind, out = "exchange", {"to_exchange": free, "sent": locked}
            r = self.row(dst, m.block)
            r.got += whole
            r.to_exchange += free                                # counted when it arrives; the sender's row has it too
        else:
            kind, out = "transfer", {"sent": whole}
            self.row(dst, m.block).got += whole
        for k, v in out.items() if src is not None else ():
            setattr(src, k, getattr(src, k) + v)
        if kind not in ("home", "burn"):
            r = self.row(dst, m.block)
            r.steps = step if r.steps is None else min(r.steps, step)
        self.book.edges.append(Edge(hop, kind, src is None))

    def _deposit(self, block: int, idx: int, src: str, exchange: str, alpha: int) -> None:
        super()._deposit(block, idx, src, exchange, alpha)
        if src == exchange:                                      # what an owner's lock released there
            self.row(src, block).to_exchange += alpha

    def _sale(self, m: Move, alpha: int, tao: int, a: Account | None) -> None:
        was = a.sold if a is not None else 0
        super()._sale(m, alpha, tao, a)
        part = a.sold - was if a is not None else 0
        if part:
            self.row(m.coldkey, m.block).sold += part
        self.book.trades[m.block, m.event_idx] = m, part

    def _close(self) -> Ledger:
        out = super()._close()
        old = {(name, k) for (_b, _i, name), k in self.f.aliases.items()}
        for r in self.book.rows:
            if self.row_of.get(r.wallet) is r:
                r.keys += sorted(k for name, k in old if name in (r.wallet, *r.keys) and k not in (r.wallet, *r.keys))
                r.held = a.held if (a := out.accounts.get(r.wallet)) is not None else 0
                r.locked = out.locks.get(r.wallet, 0)
        return Recorded(**{f.name: getattr(out, f.name) for f in fields(Ledger)}, book=self.book, terms=self.terms)


def walk(feed: Feed) -> Ledger:
    """ledger.walk, which also writes down its steps"""
    return _Recorder(feed).run()


# ---------------------------------------------------------------- the file
class _Table:
    """rows in columns, each row once"""

    def __init__(self, *names: str):
        self.names, self.rows, self.place = names, list[Sequence[Any]](), dict[Any, int]()

    def at(self, key: Any, row: Sequence[Any]) -> int:
        if key not in self.place:
            self.place[key] = len(self.rows)
            self.rows.append(row)
        return self.place[key]

    def columns(self) -> dict[str, list[Any]]:
        return {k: [r[i] for r in self.rows] for i, k in enumerate(self.names)}


WALLET = ("wallet", "role", "keys", "got", "start", "bought", *OUT, "first", "last", "steps", "tao_30", "tao_180", "alpha_30", "alpha_180", "sold_as_owner")


def build(b: Bundle, extrinsic: Callable[[At], int | None], ledgers: Mapping[bool, Ledger] | None = None, time: str = "", exchanges: Mapping[str, str] | None = None) -> dict[str, Any]:
    """the file of a subnet. ledgers = what `walk` made of it (b.record(walk)), else those of the bundle. time = of the block; exchanges = wallet -> name"""
    names, moved, traded = _Table("wallet"), _Table("block", "event", "extrinsic", "from", "to", "alpha"), _Table("block", "event", "extrinsic", "wallet", "buy", "alpha", "tao")

    def who(ck: str) -> int:
        return names.at(ck, (ck,))
    s = sets_of(b)
    given = b.ledgers if ledgers is None else ledgers
    views = {name: _view(b, given.get(on), s, on, who, moved, traded, extrinsic) for name, on in (("off", False), ("on", True))}
    return {"schema": SCHEMA, "netuid": b.sid.netuid, "registered": b.sid.reg_block, "block": b.block, "time": time, "rules": RULES_VERSION,
            "names": {str(i): x for i, r in enumerate(names.rows) if (x := (exchanges or {}).get(r[0]))}, "accounts": [r[0] for r in names.rows], "transfers": moved.columns(),
            "trades": traded.columns(), "views": views}


def _view(b: Bundle, ledger: Ledger | None, s: Sets, on: bool, who: Callable[[str], int], moved: _Table, traded: _Table, extrinsic: Callable[[At], int | None]) -> dict[str, Any]:
    if not isinstance(ledger, Recorded):
        return {"why_null": b.missing.get("ledger", "the trail of the owner's alpha is not worked out")}
    starts = {d: None if (x := b.window_start.get(d)) is None else trades_from(b, x) for d in WINDOWS}
    place: dict[At, int] = {}
    edges = _Table("transfer", "free", "locked", "ended", "mined", "used", "kind", "own", "pay")
    for i, e in enumerate(ledger.book.edges):
        h = e.hop
        place[h.block, h.idx] = t = moved.at((h.block, h.idx, h.src, h.dst), (h.block, h.idx, extrinsic((h.block, h.idx)), *(who(ledger.book.on_chain(h.block, h.idx, x)) for x in (h.src, h.dst)), h.whole))
        edges.at(i, (t, h.free, h.locked, h.ended or (h.free + h.locked if e.kind == "burn" else 0), None, None, KINDS.index(e.kind), int(e.own), PAYS.index(h.pay)))
    sales = _Table("trade", "transfer", "wallet", "alpha", "tao", "line", "account", "block")
    counted: dict[tuple[str, int], list[int]] = {}
    sellers: dict[str, list[tuple[int, int]]] = {}                # wallet -> (block of a counted sale, what of it was sold while it was on the owner side)
    lines: dict[int, dict[str, int]] = {d: dict.fromkeys(LINES, 0) for d in starts}

    def sold(trade: int | None, transfer: int | None, ck: str, alpha: int, tao: int, line: str, block: int, account: int | None) -> None:
        sales.at(len(sales.rows), (trade, transfer, who(ck), alpha, tao, LINES.index(line), account, block if trade is None and transfer is None else None))
        if line not in OWN:
            sellers.setdefault(ck, []).append((block, alpha if account == 0 else 0))
        for d, start in starts.items():
            if start is not None and start < block <= b.block:
                lines[d][line] += tao
                x = counted.setdefault((ck, d), [0, 0])
                x[0] += tao
                x[1] += alpha

    def trade(m: Move) -> int:
        return traded.at((m.block, m.event_idx, m.coldkey), (m.block, m.event_idx, extrinsic((m.block, m.event_idx)), who(ledger.book.on_chain(m.block, m.event_idx, m.coldkey)), int(m.kind is Kind.BUY), m.alpha, m.tao))
    for x in ledger.sales:
        m, part = ledger.book.trades[x.block, x.idx] if x.exchange is None else (None, None)
        sold(None if m is None else trade(m), place.get((x.block, x.idx)) if x.exchange else None, x.coldkey, x.alpha, -x.tao, x.line.value, x.block, part)
    for ck in sorted(s.side if on else s.keys):
        for m in b.moves.get(ck, ()):
            if m.kind in (Kind.BUY, Kind.SELL) and m.tao is not None:
                then, part = ledger.book.trades.get((m.block, m.event_idx), (m, 0))                  # `then` has the key the wallet had
                buy = m.kind is Kind.BUY
                sold(trade(then), None, ck, m.alpha or 0, m.tao if buy else -m.tao, OWN[0] if buy else OWN[1], m.block, part)
    rows = {r.wallet: r for r in ledger.book.rows}
    more = [Row(ck, first=min(x)[0], last=max(x)[0]) for ck, x in sorted(sellers.items()) if ck not in rows]
    miners = {e.hop.dst for e in ledger.book.edges if e.hop.pay == MINER}
    wallets = [[who(r.wallet), _role(r.wallet, ledger, b, not miners.isdisjoint((r.wallet, *r.keys))), [who(k) for k in r.keys], r.got, r.start, r.bought, *(getattr(r, k) for k in OUT), r.first, r.last,
                a.step if (a := ledger.accounts.get(r.wallet)) is not None else r.steps, *(counted.get((r.wallet, d), (0, 0))[i] for i in (0, 1) for d in WINDOWS), sum(x for _b, x in sellers.get(r.wallet, ()))]
               for r in sorted([*ledger.book.rows, *more], key=lambda r: (-(r.got + r.start + r.bought), r.wallet))]
    owners = [[who(ck), _side_role(ck, b.members), t.since, t.until] for ck, terms in sorted(ledger.terms.items()) for t in terms]
    return {"wallets": {"fields": WALLET, "rows": wallets}, "owners": owners, "edges": edges.columns(),
            "entries": [[e.block, e.idx, ENTRIES.index(e.what), who(e.wallet), None if e.other is None else who(e.other), e.alpha] for e in ledger.book.entries], "sales": sales.columns(),
            "sums": {("locked" if f.name == "in_locks" else f.name): getattr(ledger.totals, f.name) for f in fields(ledger.totals)},
            "lines": {str(d): None if starts[d] is None else {"after": starts[d], **x} for d, x in lines.items()}}


OWN = ("own_bought", "own_sold")
# the page reads a line by its place, so a place is never given to another line: 3 stays with the miners also when no sale stands on it any more
LINES = (*OWN, "sold_by_others", "miner_pay_above_earnings_sold", "sold_by_former_owner", "sent_to_exchanges")


def _side_role(ck: str, members: Iterable[Member]) -> str:
    cls = {m.cls for m in members if m.coldkey == ck}
    return "router" if Cls.ROUTER in cls else "controlled" if Cls.CONTROLLED in cls and Cls.OWNER_KEY not in cls else "owner_key"


def _role(ck: str, ledger: Recorded, b: Bundle, miner: bool) -> str:
    """what the wallet is to the owner now. miner: the owner side paid it as one"""
    a, book = ledger.accounts.get(ck), ledger.book
    if ck in book.exchanges:
        return "exchange"
    if ck in book.routers:
        return "router"
    if ck in book.contracts:
        return "contract"
    if any(t.holds(b.block) for t in ledger.terms.get(ck, ())):
        return _side_role(ck, b.members)
    if ck in book.protocol:
        return "protocol"
    return "former_owner" if a is not None and a.former is not None else "miner" if miner else "other"
