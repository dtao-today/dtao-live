"""ledger_feed._walk: a trail to which nothing happened is not walked again. It must never be kept when a walk made anew would say something else"""
from __future__ import annotations

import random
from collections import Counter, defaultdict
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from dtao_live import ledger as L
from dtao_live import ledger_feed as LF
from dtao_live.ledger import Term
from dtao_live.model import RAO, Act, Kind, Move
from dtao_live.tests.test_ledger import World
from dtao_live.tests.test_ledger_feed import SID, answers, trail
from dtao_live.tests.test_ledger_random import Ref, feed, gen


def fresh() -> LF.LedgerFeed:
    return LF.LedgerFeed(NS(), (), (), trail(), lambda _a: None)  # type: ignore[arg-type]


def said(x: L.Ledger) -> tuple:
    return x.accounts, x.sales, x.trail, x.totals, x.locks


@pytest.mark.parametrize("seed", range(4))
def test_in_random_worlds_the_kept_trail_is_the_one_made_anew_at_every_block(seed):
    rng, kept, walks = random.Random(seed), 0, 0
    for n in range(40):
        cfg, ev, end = gen(rng)
        for view in (1, 2):
            f, stakes = fresh(), Ref(view, cfg).run(ev, end).stakes
            blocks = sorted({e["block"] for e in ev})
            for b in sorted({*rng.sample(blocks, min(8, len(blocks))), *(x + rng.randint(1, 400) for x in rng.sample(blocks, min(8, len(blocks)))), end, end + 5, end + 9_000}):
                x = feed(view, cfg, [e for e in ev if e["block"] <= b], stakes, b)
                try:
                    want = said(L.walk(x))
                except L.Unknown:
                    with pytest.raises(L.Unknown):
                        f._walk(SID, x, answers())
                    continue
                had = [k.ledger for k in f._kept.get(SID, ())]
                got = f._walk(SID, x, answers())
                walks, kept = walks + 1, kept + any(got is k for k in had)
                assert said(got) == want, (seed, n, view, b)
    assert kept > walks // 20, f"{kept} of {walks} were kept: the test says nothing"


def world() -> tuple[World, LF.LedgerFeed]:
    w = World(own=[Term(0)])
    w.stakes = {"own": 1_000 * RAO}
    w.send(100, "own", "a", 50)
    w.sell(200, "a", 10)
    return w, fresh()


def at(w: World, block: int, **more) -> L.Feed:
    """the feed World.walk makes, at this block"""
    got: list[L.Feed] = []
    was = L.walk
    L.walk = lambda x: got.append(x) or was(x)  # type: ignore[assignment]
    try:
        w.walk()
    finally:
        L.walk = was  # type: ignore[assignment]
    return replace(got[0], block=block, **more)


def test_nothing_happened_and_every_kind_of_event_that_must_be_seen():
    w, f = world()
    first = f._walk(SID, at(w, 300), answers())
    assert f._walk(SID, at(w, 400), answers()) is first
    assert f._walk(SID, at(w, 250), answers()) is not first, "an earlier block"
    f = fresh()
    first = f._walk(SID, at(w, 300), answers())
    changes = {"a new link": {"terms": {"own": [Term(0)], "a": [Term(150)]}}, "a link that ended": {"terms": {"own": [Term(0, 250, True)]}}, "another owner": {"terms": {"own": [Term(0, 250, True)], "new": [Term(250)]}},
               "a router": {"routers": {"a": 0}}, "burned": {"gone": [L.Gone(260, 1, "a", 5)]}, "a swap": {"rekeyed": [L.Rekeyed(260, 1, "a", "b")]}}
    for what, more in changes.items():
        assert f._walk(SID, at(w, 400, **more), answers()) is not first, what
        assert said(f._walk(SID, at(w, 400, **more), answers())) == said(L.walk(at(w, 400, **more))), what
    w.sell(350, "a", 5)
    assert len(f._walk(SID, at(w, 400), answers()).sales) == 2, "a trade of a wallet that is not the owner's"
    f.forget()
    assert f._kept == {}, "a repaired event"


def test_a_lock_of_the_owner_at_another_wallet_releases_and_is_walked_every_time():
    w = World(own=[Term(0)])
    w.lock(50, "own", 100)
    w.lock(51, "own", 0, "mode")
    w.send(100, "own", "a", 80, locked=80)
    f = fresh()
    a, b = (f._walk(SID, at(w, x), answers()) for x in (7_300, 100_000))
    assert a.locks["a"] > b.locks["a"] > 0 and said(b) == said(L.walk(at(w, 100_000)))
    assert f._kept[SID] == [], "it changes by itself"


def test_while_an_answer_is_open_nothing_is_kept():
    w, f = world()
    a = answers()
    a.asks.add(LF.Ask("own", 7, "a", 100))
    f._walk(SID, at(w, 300), a)
    assert f._kept[SID] == []


def releasing(r: random.Random):
    """a subnet with releasing and permanent locks, two routers, an exchange, a miner, swaps, wallets that join and leave: (its feed at a block, the blocks to look at). From the second third of
    the blocks on one in ten of the moved locks has another amount than before: a row that was corrected"""
    names = ["O", "P", "A", "B", "M", "R", "K", "EX", "S", L.ZERO]
    moves, acts, gone, swaps, seen = defaultdict(list), [], [], [], []
    terms = {"O": [Term(0)]} | ({"P": [Term(r.randrange(20_000, 200_000))]} if r.random() < .5 else {}) | ({"S": [Term(0, r.randrange(30_000, 220_000), r.random() < .5)]} if r.random() < .4 else {})
    routers = {"R": 0} if r.random() < .7 else {}
    if routers and r.random() < .5:
        terms["R"] = [Term(0)]
    if routers and r.random() < .4:
        routers["K"] = r.randrange(1, 150_000)
    has, lock, alive, b, i = Counter({"O": 100_000, "S": 5_000}), Counter[str](), set(names), 0, 0
    for n, w in enumerate(names):
        acts.append(Act(0, n - 100, "mode", w, float(r.random() < .5)))
    for _ in range(r.randrange(8, 40)):
        b, i, k = b + r.choice([1, 300, 3000, 7200, 20000]), i + 1, r.random()
        w = r.choice([n for n in names if n in alive and n != L.ZERO])
        free = has[w] - lock[w]
        a = r.randrange(1, max(free, 1) + 1)
        seen.append(b)
        if k < .12:
            moves[w].append((b, i, Kind.BUY, a, None))
            has[w] += a
        elif k < .28 and free > 0 and w != "EX":
            acts.append(Act(b, i, "add", w, a * 1e9))
            lock[w] += a
        elif k < .34:
            acts.append(Act(b, i, "mode", w, float(r.random() < .5)))
        elif k < .5 and free > 0:
            moves[w].append((b, i, Kind.SELL, a, None))
            has[w] -= a
        elif k < .54 and free > 0:
            gone.append(L.Gone(b, i, w, a * RAO))
            has[w] -= a
        elif k < .58 and w in ("A", "B") and lock[w] == 0:
            names.append(new := w + "x")
            alive.add(new)
            alive.discard(w)
            swaps.append(L.Rekeyed(b, i, w, new))
            acts.append(Act(b, i, "swap", w, 0.0, new))
            has[new], has[w] = has[w], 0
        elif has[w] > 0:
            a, to = r.randrange(1, has[w] + 1), r.choice([n for n in names if n != w and n in alive])
            moves[w].append((b, i, Kind.XFER_OUT, a, to))
            moves[to].append((b, i, Kind.XFER_IN, a, w))
            has[w], has[to] = has[w] - a, has[to] + a
            if part := min(max(a - free, 0), lock[w]):
                acts.append(Act(b, i, "move", w, part * .6e9, to, r.random() < .5))
                lock[w], lock[to] = lock[w] - part, lock[to] + part
    late = [x for x in acts if x.kind == "move" and r.random() < .1]
    at = sorted({*seen, *(x + r.choice([1, 50, 8000]) for x in seen), b + 20_000, b + 27_200, b + 70_000})

    def told(ck: str, x: tuple) -> Move:
        return Move(SID, x[0], x[1], ck, None, x[2], x[3] * RAO, x[3] * 10**7 if x[2] in (Kind.BUY, Kind.SELL) else None, x[4])

    def feed_at(block: int) -> L.Feed:
        corrected = block >= at[len(at) * 2 // 3]
        now = {w: [Term(t.since, t.until if t.until and t.until <= block else None, t.former and bool(t.until) and t.until <= block) for t in ts if t.since <= block] for w, ts in terms.items()}
        side = {w: ts for w, ts in now.items() if ts}
        return L.Feed(block, lambda ck: [told(ck, x) for x in moves[ck] if x[0] <= block], side, {}, {w: x for w, x in routers.items() if x <= block}, {}, side, frozenset({"EX"}),
                      tuple(replace(x, amount=x.amount * (.9 if x in late and not corrected else 1)) for x in sorted(acts, key=lambda x: (x.block, x.idx)) if x.block <= block),
                      [x for x in gone if x.block <= block], [x for x in swaps if x.block <= block], lambda _ck: False, lambda ck, _b: ck == "M", lambda ck, _b: 50 * RAO if ck == "M" else 0,
                      lambda _b: (10_000 * RAO, 1_000_000 * RAO), lambda _ck, _b: 50 * RAO)
    return feed_at, at


def test_with_releasing_locks_too_at_a_wallet_a_router_and_an_exchange():
    kept = walks = changing = 0
    for seed in range(150):
        feed_at, at = releasing(random.Random(seed))
        f = fresh()
        for b in at:
            x = feed_at(b)
            try:
                want = L.walk(x)
            except L.Unknown:
                continue
            had = [k.ledger for k in f._kept.get(SID, ())]
            got = f._walk(SID, x, answers())
            walks, kept, changing = walks + 1, kept + any(got is k for k in had), changing + bool(want.locks)
            assert said(got) == said(want), (seed, b)
    assert kept > walks // 20 and changing > walks // 20, (walks, kept, changing)


def test_a_date_after_the_block_is_never_kept():
    """no input has one; should one ever come, the trail is walked again when its block is reached"""
    w, f = world()
    for more in ({"terms": {"own": [Term(0)], "a": [Term(900)]}}, {"terms": {"own": [Term(0, 900)]}}, {"routers": {"a": 900}}):
        f._walk(SID, at(w, 300, **more), answers())
        assert f._kept[SID] == [], more
