"""Miner pay as cut.py has it, the stored days plus the trail, against the words of RULES 10.3.6, 10.8 and 10.25, transfer by transfer, on random subnets: wallets that are linked later, a link
that ended, a payment router whose sign comes late, a contract with its payouts before and behind the 10th wallet, locks that go along, an owner change. The amount of the owner's alpha in a
transfer of a wallet with an account is taken from the ledger, which test_ledger_random.py checks."""
from __future__ import annotations

import random
from types import SimpleNamespace as NS

import pytest

from dtao_live import cut as C, cut_days as CD, ledger as L
from dtao_live.contracts import PAYOUT, ZERO
from dtao_live.events import address
from dtao_live.model import RAO, Act, Bundle, Cls, DayPart, Kind, LockLife, Member, Move, SubnetId

SID = SubnetId(7, 0)
O, N, K, LATE, ENDED, R, CON, M, X, Y, EX = (address("0x" + f"{i:02x}" * 32) for i in range(0x21, 0x2C))
PALLET = address("0x" + (b"modl" + bytes(28)).hex())
TENTH = 2                                                          # wallets until a contract is a payout contract
FROM = L.REWARDS_FROM + 1_000_000


class Subnet:
    def __init__(self, rng: random.Random):
        b, n = FROM, 0
        self.change = FROM + rng.randrange(3, 40) * 5_000 if rng.random() < .4 else None
        late, sign = FROM + rng.randrange(0, 50) * 5_000, FROM + rng.randrange(0, 40) * 5_000
        self.sends: list[tuple[int, int, str, str, int]] = []
        self.locks = [Act(FROM, -9, "mode", ck, 1) for ck in (O, N, K, M, X, Y, LATE, R, CON, EX, PALLET)]
        stake, locked = dict.fromkeys((O, N, K, LATE, ENDED, R, CON, M, X, Y, EX, ZERO, PALLET), 0) | {O: 100_000, N: 50_000, R: 5_000, X: 3_000, K: 2_000}, dict.fromkeys((O, N, K), 0)
        self.stake: dict[tuple[str, int], int] = {}
        self.tenth: tuple[int, int] | None = None
        self.linked_con: int | None = None
        paid: set[str] = set()
        for _ in range(rng.randrange(10, 60)):
            b, n = b + rng.choice((0, 1, 700, 5_000, 5_000)), n + 1
            if self.change is not None and all(k[1] != self.change for k in self.stake) and b >= self.change:
                self.stake |= {(ck, self.change): v for ck, v in stake.items()}
            src = rng.choice((O, O, O, N, K, LATE, ENDED, R, R, R, CON, CON, X, M))
            dst = rng.choice([ck for ck in (O, N, K, LATE, ENDED, R, R, CON, CON, M, M, X, Y, EX, ZERO, PALLET) if ck != src])
            if (free := stake[src] - locked.get(src, 0)) <= 0:
                continue
            if src in locked and rng.random() < .15:
                self.locks.append(Act(b, n, "add", src, (more := rng.randrange(1, free + 1)) * RAO))
                locked[src] += more
                continue
            a, with_lock = rng.randrange(1, min(free, rng.choice((50, 2_000, 10**6))) + 1), 0
            if locked.get(src) and rng.random() < .3 and dst not in (CON, R):
                with_lock = rng.randrange(1, locked[src] + 1)
                a = free + with_lock
                locked[src] -= with_lock
                self.locks.append(Act(b, n, "move", src, with_lock * RAO, dst))
                if dst in locked:
                    locked[dst] += with_lock
            stake[src] -= a
            stake[dst] += a
            self.sends.append((b, n, src, dst, a))
            if src == R and dst == CON and self.linked_con is None and not (self.change and b >= self.change):
                self.linked_con = b
            if src == CON and self.linked_con is not None and self.tenth is None and dst not in (O, N, K, LATE, R, CON) and not (self.change and b >= self.change):
                paid.add(dst)
                if len(paid) == TENTH:
                    self.tenth = b, n
        self.end = b + 100
        self.start = FROM + (40_000 if self.end > FROM + 50_000 and rng.random() < .5 else -1)
        if self.change is not None and self.change > self.end - 1:
            self.change = None
        self.mines = {M: FROM + 150_000, X: -1, K: 1 << 60, Y: FROM - 1}                 # a reward in the blocks before, up to this block
        if sign >= (self.change or self.end + 1):
            self.linked_con = self.tenth = None
        # who is owner side from which block to which: the first owner with K, LATE, the router and the contract; behind a change the second one alone
        c = self.change
        self.rows = [(O, Cls.OWNER_KEY, 0, ""), (K, Cls.CONTROLLED, 0, ""), (LATE, Cls.CONTROLLED, late, ""), (R, Cls.ROUTER, sign, "payout_router")]
        if self.linked_con is not None and sign < (c or self.end + 1):                  # from the router's first transfer into it, before its sign too
            self.rows.append((CON, Cls.CONTROLLED, self.linked_con, PAYOUT if self.tenth else "router_contract"))
        self.rows = [x for x in self.rows if x[2] < (c or self.end + 1)]
        self.on = {ck: [L.Term(a, c, c is not None)] for ck, _cls, a, _s in self.rows} | ({N: [L.Term(c)]} if c else {})
        self.keys = {ck: ts for ck, ts in self.on.items() if ck in (O, N)}

    def holds(self, ck: str, block: int) -> bool:
        return any(t.holds(block) for t in self.on.get(ck, ()))

    def moves(self, ck: str) -> list[Move]:
        return [Move(SID, b, i, ck, None, Kind.XFER_OUT if ck == s else Kind.XFER_IN, a * RAO, None, d if ck == s else s) for b, i, s, d, a in self.sends if ck in (s, d)]

    def ledger(self, tracing: bool) -> L.Ledger:
        contracts = {CON: self.tenth} if self.tenth else {}
        return L.walk(L.Feed(self.end, self.moves, self.on if tracing else self.keys, routers={r: a for r, cls, a, _s in self.rows if cls is Cls.ROUTER}, contracts=contracts, linked=self.on,
                             exchanges={EX}, acts=sorted(self.locks, key=lambda e: (e.block, e.idx)), keyless=lambda ck: ck in (ZERO, PALLET), mined=lambda ck, b: int(b <= self.mines.get(ck, -1)),
                             pool=lambda _b: (10**15, 10**17), stake=lambda ck, b: self.stake.get((ck, b + 1), 0) * RAO))

    def bundle(self) -> Bundle:
        c, end = self.change, self.end
        rows = [Member(SID, ck, cls, a, c, sign, ((a, 1), self.tenth) if sign == PAYOUT else ()) for ck, cls, a, sign in self.rows]
        now, left = ([Member(SID, N, Cls.OWNER_KEY, c)], rows) if c else (rows, [])
        b = Bundle(SID, end, "0x", {30: self.start, 180: self.start}, N if c else O, "h", None, {}, members=now, left=left, changes=[c] if c else [], exchanges=frozenset({EX}),
                   sides={True: self.on, False: self.keys}, lock_life=LockLife())
        b.ledgers = {on: self.ledger(on) for on in (True, False)}
        b.moves = {ck: self.moves(ck) for ck in (*(m.coldkey for m in rows), *(m.coldkey for m in now))}
        b.transfer_tao = {(at, i): a * RAO // 100 for at, i, _s, _d, a in self.sends}
        who = CD.Who.at(now, end)
        events = NS(moves=lambda _sid, cks: [m for ck in sorted(set(cks)) for m in self.moves(ck)], swaps=lambda: (), transfer_tao=lambda m: [a * RAO / 100 for at, _i, x, y, a in self.sends if (at, x, y) == (m.block, m.coldkey, m.peer)])
        w = CD.World(NS(), events, {7: who}, {}, before={7: [(c, CD.Who.at([replace_to(m) for m in rows], end))]} if c else {})  # type: ignore[arg-type]
        cuts = [self.start, *([c - 1] if c and c - 1 > self.start else []), end]
        for a, z in zip(cuts, cuts[1:], strict=False):
            d = CD.Day(w, SID, a, z)
            d.price = lambda _b: None  # type: ignore[method-assign, assignment]
            d._wages = dict  # type: ignore[method-assign, assignment]
            b.day_parts.append(DayPart(SID, a, z, d.payouts()))
        return b


def replace_to(m: Member) -> Member:
    return Member(m.sid, m.coldkey, m.cls, m.from_block, None, m.sign, m.evidence)


def by_the_words(w: Subnet, tracing: bool, part: dict[tuple[int, int], int], core: bool) -> int:
    """miner pay of the window in rao. part = the owner's alpha in a transfer, by the ledger of the view. core: a router's payouts in full, else with Tracing off the owner's part alone"""
    era = [c for c in (w.change,) if c]
    routers = {r for r, cls, _a, _s in w.rows if cls is Cls.ROUTER}
    sign = next((a for _r, cls, a, _s in w.rows if cls is Cls.ROUTER), 0)

    def router(ck: str, b: int) -> bool:                            # its own alpha: by its final class, so for the whole time of its owner
        return ck in routers and not (era and b >= era[0])

    def amount(b: int, i: int, src: str, a: int) -> int:
        return a * RAO if tracing or core and router(src, b) else part.get((b, i), 0)

    def passed(b: int, i: int, src: str, a: int) -> int:            # by a router: what it had of the owner's alpha before its sign is followed, no pay
        return amount(b, i, src, a) if b >= sign else a * RAO - part.get((b, i), 0) if tracing or core else 0
    out = stock = counted = 0
    for b, i, src, dst, a in w.sends:
        inside, got, at = b > w.start, 0, (b, i)
        ours, theirs = w.holds(src, b), w.holds(dst, b)
        contract = w.tenth is not None and at > w.tenth
        if src == CON and contract:
            if theirs:                                              # a return
                back = min(a * RAO, counted)
                counted -= back
                out -= back * inside
            continue
        if src == CON:
            stock = max(stock - a * RAO, 0)
        if dst == CON and not contract:
            stock += amount(b, i, src, a) if ours or router(src, b) else 0
        if at == w.tenth:
            counted += stock
            out += stock * inside
        if dst in (EX, ZERO, PALLET):
            continue
        if dst == CON and contract:
            got = passed(b, i, src, a) if router(src, b) else amount(b, i, src, a) if ours else 0
            counted += got
        elif not theirs and not (dst == CON and w.linked_con is not None and router(src, b)):
            if router(src, b):
                got = passed(b, i, src, a)
            elif ours and b <= w.mines.get(dst, -1):
                got = amount(b, i, src, a)
        out += got * inside
    return out


def compare(w: Subnet) -> list[tuple[str, bool, float, int]]:
    b = w.bundle()
    s, win, bad = C.sets_of(b), C.Window(b, w.start), []
    for tracing in (True, False):
        part = {(h.block, h.idx): h.free + h.locked for h in b.ledgers[tracing].trail if h.src != h.dst}
        for name, fn, core in (("kept", C.miner_pay, False), ("core", C.miner_pay_tao, True)):
            got, want = sum(fn(b, win, tracing, s)) * (100 if core else 1), by_the_words(w, tracing, part, core)
            if abs(got - want) > 1_000:
                bad.append((name, tracing, got / RAO, want // RAO))
    return bad


@pytest.mark.parametrize("seed", range(8))
def test_miner_pay_is_what_the_words_of_the_rule_say(seed: int) -> None:
    rng = random.Random(seed)
    for n in range(100):
        assert not (bad := compare(Subnet(rng))), (seed, n, bad)
