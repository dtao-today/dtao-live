"""The old days of a new owner-side wallet, the cheap way (new_links.py) against the full way (cut_days.extend_day): the same numbers, or the full way is used."""
from __future__ import annotations

import json
import random
from dataclasses import replace

import pytest

from dtao_live import cut as C
from dtao_live import cut_days as CD
from dtao_live import new_links as NL
from dtao_live.cut_live import differences
from dtao_live.cut_reads import LOCKS, Values, grid
from dtao_live.model import RAO, DayPart
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect, near
from dtao_live.tests.test_cut_days import SID, A, B, Whole, pool
from dtao_live.tests.test_cut_hourly import HourWorld
from dtao_live.tests.test_cut_live import ACTIVE, D, W, link
from dtao_live.tests.test_cut_live import SID as SN1

OWNER, NEW, HK, HK2, PARENT = TR.ck(500), TR.ck(501), TR.ck(601), TR.ck(602), TR.ck(603)
DAY_X = SID, A, B


def num(x, size=8):
    return int(x).to_bytes(size, "little")


def share(x):
    return num(x, 16) + bytes(8)


def accounts(*cks):
    return bytes([len(cks) << 2]) + b"".join(TR.raw(int(c)) for c in cks)


class Chain:
    """SN8 between A and B: the owner's hotkey HK earns in every epoch, with a childkey parent; NEW has stake on it"""

    def __init__(self, stakes=((0, 700),), seed=1, days=1, every=360):
        rnd = random.Random(seed)
        self.stakes, self.asked = sorted(stakes), []
        self.pay = {b: rnd.randrange(10**9, 10**12) for b in range(A - 720, B + 720, every)}
        self.pool = {b: rnd.randrange(10**4, 10**6) for b in range(A - 1000, B + 1)}
        self.extra = {}                                            # (block, label) -> value, for what a test changes

    def stake(self, block):
        return next((x for b, x in reversed(self.stakes) if b <= block), 0)

    def get(self, block, label):
        if (block, label) in self.extra:
            return self.extra[block, label]
        epoch = max(b for b in self.pay if b <= block)
        plain = {"CKB": num(2**60), "E|8": num(epoch), f"AD|8|{HK}": num(self.pay[epoch]), f"CK|8|{HK}": num(9000, 2), f"DT|{HK}": num(5000, 2), f"TS|8|{HK}": share(self.pool[block]),
                 f"PK|8|{HK}": bytes([1 << 2]) + num(1) + TR.raw(603), f"AD|8|{PARENT}": num(self.pay[epoch] // 3), f"RAD|8|{PARENT}": num(5), f"DT|{PARENT}": num(1000, 2),
                 f"PCH|8|{PARENT}": bytes([1 << 2]) + num(1) + TR.raw(601), f"POW|{PARENT}": TR.raw(777), f"POW|{HK}": TR.raw(500), f"OH|{OWNER}": accounts(601), f"OH|{NEW}": None,
                 f"STH|{NEW}": accounts(601), f"SH|8|{HK}|{NEW}": share(self.stake(block)) if self.stake(block) else None, f"SH|8|{HK}|{OWNER}": share(5000 + block - A + 1000)}
        if label in plain:
            return plain[label]
        got = pool(block)
        if label in got:
            return got[label]
        if label.startswith(("UID|", "SH|", "AD|", "POW|", "STH|", "OH|")):
            return None
        raise AssertionError(label)

    def read(self, plans, values):
        for plan in plans:
            for b, labels in values.missing(plan).items():
                for lb in labels:
                    values.by.setdefault(b, {})[lb] = self.get(b, lb)
                    self.asked.append((b, lb))


class Ev(Whole):
    def __init__(self, acts=(), hotkeys=(HK,), swap=False, **k):
        super().__init__(emitted=[(A + 100, 40 * RAO)], **k)
        self.named = [(b, set(hotkeys), swap) for b in acts]

    def acts_of(self, _sid, ck):
        return self.named if ck == NEW else []


def world(chain, ev, cheap=True, side=(OWNER, NEW)):
    v = Values({x: {LOCKS: json.dumps({"locks": {}, "modes": {}}).encode()} for x in (A, B)})
    return CD.World(v, ev, {8: CD.Who(frozenset({OWNER}), frozenset(side), frozenset(), frozenset(side))}, {}, keep_rates=cheap)


def everything(chain, w):
    """all a whole day needs, for every wallet of the side"""
    for b in {A, B, *range(A - (A - 8_420_609) % 1800 + 1800, B, 1800)}:
        w.values.by.setdefault(b, {}).update({lb: chain.get(b, lb) for lb in [*pool(b), f"OH|{OWNER}", f"OH|{NEW}", f"AD|8|{HK}", f"UID|8|{HK}", f"SH|8|{HK}|{NEW}"] if not lb.startswith("OH|") or lb[3:] in (OWNER, NEW)})
    for b in w.points(8, A, B):
        w.values.by.setdefault(b, {}).update({lb: chain.get(b, lb) for lb in [*NL.take_labels(8, [HK], w.who[8].read), *NL.parent_labels(8, [PARENT])]})


def before(chain, ev, rates=False):
    """the day as it was made before NEW was linked"""
    w = world(chain, ev, rates, (OWNER,))
    everything(chain, w)
    part = CD.make_day(w, *DAY_X)
    assert w.gaps == {} and part.parts[f"take:{OWNER}"] > 0 and part.parts[f"take:{OWNER}:{OWNER}"]
    return part


def full(chain, ev, part):
    w = world(chain, ev, False)
    everything(chain, w)
    return CD.extend_day(w, part)


def cheap(chain, ev, part):
    """(the day, was the wallet plain, the labels that were read)"""
    w, x = world(chain, ev), DAY_X
    chain.asked = []
    chain.read(NL.plans(w, [x], {(SID, A): part}, {x: frozenset({NEW})}), w.values)
    if not NL.is_plain(w, x, {NEW}):
        return None, False, chain.asked
    got = CD.extend_day(w, part)
    assert w.gaps == {}
    return got, True, chain.asked


def same(a, b):
    drop = lambda p: replace(p, parts={k: v for k, v in p.parts.items() if not k.startswith("rate")})  # noqa: E731
    assert a.parts.keys() - b.parts.keys() == {k for k in a.parts if k.startswith("rate")} - b.parts.keys() and differences(drop(a), drop(b)) == []
    for k, v in b.parts.items():
        assert near(a.parts[k], v), k


# ---------------------------------------------------------------- equal to the full way
@pytest.mark.parametrize("seed", range(5))
@pytest.mark.parametrize("stakes", [((0, 700),), ((A + 3000, 700),), ((0, 700), (A + 1500, 0)), ((0, 700), (A + 359, 900), (A + 360, 50), (A + 5000, 4000))])
def test_a_plain_wallet_gets_the_same_day_for_a_few_reads(stakes, seed):
    acts = [b for b, _x in stakes if b]
    ev = Ev(acts)
    chain = Chain(stakes, seed)
    old = before(chain, ev)
    want = full(chain, ev, old)
    got, plain, asked = cheap(chain, ev, old)
    assert plain
    same(got, want)
    assert want.parts[f"take:{OWNER}:{NEW}"] and got.parts[f"covers:{NEW}"] == 1
    kept, _, few = cheap(chain, ev, before(chain, ev, rates=True))               # a day made since 0.2.9
    same(kept, want)
    assert len({b for b, _lb in few}) <= 2 + 2 * len(stakes) + 1 < len({b for b, _lb in asked})


@pytest.mark.parametrize("every", [99, 360, 1440])
def test_both_ways_see_the_same_epochs_also_when_they_are_short(every):
    """SN1 has an epoch every 99 blocks, and the grid alone would see one of three"""
    acts = (A + 3000,)
    chain = Chain(((0, 700), (A + 3000, 900)), every=every)
    ev = Ev(acts)
    ev._emitted = [(b, 10**9) for b in chain.pay]
    want = full(chain, ev, before(chain, ev))
    got, plain, _asked = cheap(chain, ev, before(chain, ev))
    kept, _, few = cheap(chain, ev, before(chain, ev, rates=True))
    assert plain
    same(got, want)
    same(kept, want)
    rates = [k for k in kept.parts if k.startswith(f"rate:{OWNER}:{HK}@")]
    assert len(rates) == len([b for b in chain.pay if A < b <= B]) and len({b for b, _lb in few}) <= 6


def test_a_wallet_without_stake_on_the_owners_hotkeys_costs_two_blocks():
    ev, chain = Ev(hotkeys=(HK2,)), Chain(((0, 0),))
    chain.extra = {(b, k): v for b in (grid(A, B)[0], B) for k, v in ((f"STH|{NEW}", accounts(602)), (f"POW|{HK2}", TR.raw(888)))}
    old = before(chain, ev)
    got, plain, asked = cheap(chain, ev, old)
    assert plain and {b for b, _lb in asked} == {grid(A, B)[0], B} and f"take:{OWNER}:{NEW}" not in got.parts
    same(got, full(chain, ev, old))


def test_the_rates_of_a_day_that_was_read_once_are_kept_for_the_next_link():
    ev, chain = Ev(), Chain()
    got, _, first = cheap(chain, ev, before(chain, ev))
    again = replace(got, parts={k: v for k, v in got.parts.items() if k not in (f"covers:{NEW}", f"take:{OWNER}:{NEW}")})
    third, plain, asked = cheap(chain, ev, again)
    assert plain and len(asked) < 12 < len(first)
    same(third, got)


# ---------------------------------------------------------------- not plain: the full way
CASES = {
    "it owns a hotkey": dict(extra={(B, f"OH|{NEW}"): accounts(602)}),
    "it owned one at the beginning": dict(extra={(grid(A, B)[0], f"OH|{NEW}"): accounts(602)}),
    "a hotkey it had stake on was given up": dict(extra={(b, f"POW|{HK2}"): v for b, v in ((grid(A, B)[0], TR.raw(501)), (B, None))}, hotkeys=(HK, HK2), acts=(A - 5000,)),
    "a hotkey it had stake on was its own": dict(extra={(b, f"POW|{HK2}"): TR.raw(501) for b in (grid(A, B)[0], B)}, hotkeys=(HK, HK2), acts=(A - 5000,)),
    "the owner side's hotkey changed hands": dict(extra={(B, f"POW|{HK}"): TR.raw(888)}),
    "a key swap": dict(swap=True, acts=(A + 50,)),
    "stake without an act: miner income or auto-stake": dict(stakes=((0, 700), (A + 2000, 701))),
    "an act, and stake moved between it and the next": dict(stakes=((0, 700), (A + 900, 800), (A + 950, 801), (A + 4000, 900)), acts=(A + 900, A + 4000)),
}


@pytest.mark.parametrize("case", CASES)
def test_everybody_else_goes_the_full_way(case):
    c = CASES[case]
    ev, chain = Ev(c.get("acts", ()), c.get("hotkeys", (HK,)), c.get("swap", False)), Chain(c.get("stakes", ((0, 700),)))
    old = before(chain, ev)
    chain.extra = c.get("extra", {})
    _, plain, asked = cheap(chain, ev, old)
    assert not plain and len({b for b, _lb in asked}) <= 6


def test_a_coldkey_swap_of_the_wallet_is_never_plain():
    chain, ev = Chain(), Ev(swaps=[(A - 9000, TR.ck(9), NEW)])
    assert cheap(chain, ev, before(chain, Ev()))[1] is False


def test_a_very_busy_wallet_is_read_the_full_way():
    chain, ev = Chain(), Ev(range(A + 1, A + 2 * NL.MOST_ACTS))
    assert cheap(chain, ev, before(chain, Ev()))[1] is False


def test_one_wallet_that_is_not_plain_sends_the_day_the_full_way():
    w = world(Chain(), Ev())
    w.plain = {8: {NEW: NL.Plain({})}}
    assert NL.is_plain(w, DAY_X, {NEW}) and not NL.is_plain(w, DAY_X, {NEW, OWNER}) and not NL.is_plain(w, DAY_X, set())


def renamed(part, name="5HdThE9WvusfeFpk7R3Lnc9wfP4zsDje3GeRew6mrQHNNFiY"):
    return replace(part, parts={k.replace(f"take:{OWNER}", f"take:{name}", 1).replace(f"rate:{OWNER}:", f"rate:{name}:"): v for k, v in part.parts.items()})


@pytest.mark.parametrize("rates", [False, True])
def test_a_day_that_has_the_take_under_another_key_of_the_owner_goes_the_full_way(rates):
    chain, ev = Chain(((0, 700),)), Ev()
    part = before(chain, ev, rates)
    assert cheap(chain, ev, part)[1] is True
    assert cheap(chain, ev, renamed(part))[1] is False                                  # SN117: the wallet's term was left out


def test_a_day_on_which_the_hotkey_earned_nothing_has_no_term_and_stays_cheap():
    chain, ev = Chain(((0, 700),)), Ev()
    part = before(chain, ev)
    chain.pay = dict.fromkeys(chain.pay, 0)
    none = replace(part, parts={k: v for k, v in part.parts.items() if not k.startswith("take:")})
    got, plain, _asked = cheap(chain, ev, none)
    assert plain and not any(k.startswith("take:") for k in got.parts)


def no_take(chain, childkey=0):
    """the owner takes nothing for himself; `childkey` = what he takes from childkey parents, at every block or by block"""
    at = childkey if callable(childkey) else lambda _b: childkey
    plain = chain.get
    chain.get = lambda b, lb: num(0, 2) if lb == f"DT|{HK}" else num(at(b), 2) if lb == f"CK|8|{HK}" else plain(b, lb)
    return chain


def made_without_take(chain, ev, owner_stake=True):
    if not owner_stake:
        chain.extra |= {(b, f"SH|8|{HK}|{OWNER}"): None for b in range(A - 1000, B + 1)}
    w = world(chain, ev, False, (OWNER,))
    everything(chain, w)
    part = CD.make_day(w, *DAY_X)
    assert w.gaps == {} and part.parts[f"take:{OWNER}"] == 0
    return part


def test_a_day_on_which_the_owner_kept_nothing_needs_no_epoch_read():
    ev, chain = Ev(), no_take(Chain())
    old = made_without_take(chain, ev)
    got, plain, asked = cheap(chain, ev, old)
    assert plain and old.parts["take"] == 0 and {lb for _b, lb in asked if lb.startswith(("AD|", "CKB", "TS|", "PK|"))} == set()
    assert len([1 for _b, lb in asked if lb == f"CK|8|{HK}"]) == len(set(world(chain, ev).points(8, A, B)))
    same(got, full(chain, ev, old))


def test_a_day_with_a_take_but_no_childkey_take_gives_the_new_wallet_its_term():
    """SN75: the owner's hotkey took its part, and the new wallet had stake there. The day's "take" is 0.0 whatever was taken, so it must not say that nothing was kept"""
    ev, chain = Ev(), Chain()
    chain.extra |= {(b, f"CK|8|{HK}"): None for b in range(A - 1000, B + 1)}
    old = before(chain, ev)
    got, plain, _asked = cheap(chain, ev, old)
    assert plain and got.parts[f"take:{OWNER}:{NEW}"] < 0
    same(got, full(chain, ev, old))


def test_all_stake_on_the_hotkey_was_the_owners_so_the_new_wallet_had_none():
    """SN23: the owner takes 9% of the dividends of a hotkey on which only he has stake. The new wallet came there later, on a day without an act of its own on it"""
    ev, chain = Ev(), Chain(((0, 0),))
    zero = chain.get
    chain.get = lambda b, lb: num(0, 2) if lb == f"CK|8|{HK}" else share(chain.pool[b]) if lb == f"SH|8|{HK}|{OWNER}" else zero(b, lb)
    w = world(chain, ev, False, (OWNER,))
    everything(chain, w)
    old = CD.make_day(w, *DAY_X)
    assert abs(old.parts["take"]) < 1 < old.parts[f"take:{OWNER}"]
    for y in NL._points(DAY_X):
        w.values.by.setdefault(y, {})[f"CK|8|{HK}"] = num(0, 2)
    assert NL._nothing_kept(w, DAY_X, old, HK)
    got, plain, _asked = cheap(chain, ev, old)
    assert plain
    same(got, full(chain, ev, old))


@pytest.mark.parametrize("from_block", [0, A + 1, A + 3_000, B])
def test_a_childkey_take_is_never_overlooked_when_the_total_of_the_day_is_0(from_block):
    """nobody of the owner side had stake on the hotkey: the total is 0, and the new wallet's own term is not"""
    ev, chain = Ev(), no_take(Chain(), lambda b: 9000 if b >= from_block else 0)
    old = made_without_take(chain, ev, owner_stake=False)
    assert old.parts["take"] == 0
    got, plain, asked = cheap(chain, ev, old)
    want = full(chain, ev, old)
    assert plain and any(lb.startswith("PK|") for _b, lb in asked)
    assert bool(want.parts.get(f"take:{OWNER}:{NEW}")) is (from_block < B)
    same(got, want)


def test_what_the_owner_kept_counts_also_when_there_is_no_childkey_take():
    w = world(Chain(), Ev())
    for y in w.points(8, A, B):
        w.values.by.setdefault(y, {})[f"CK|8|{HK}"] = num(0, 2)
    kept = lambda x, back=0.0: NL._nothing_kept(w, DAY_X, DayPart(SID, A, B, {"take": None if x is None else 0.0, f"take:{OWNER}": x, f"take:{OWNER}:{OWNER}": back}), HK)  # noqa: E731
    assert kept(0.0) and kept(5.0, -5.0) and not kept(1.0) and not kept(None)


# ---------------------------------------------------------------- the day is the reference: only new names come in
def test_a_day_with_rates_has_the_values_of_a_day_without_and_they_can_be_compared():
    ev, chain = Ev(), Chain()
    new, old = before(chain, ev, rates=True), before(chain, ev)
    assert {k: v for k, v in new.parts.items() if not k.startswith("rate")} == dict(old.parts) and {k.split(":")[0] for k in new.parts.keys() - old.parts.keys()} == {"rate", "rates"}
    assert differences(new, old) == differences(old, new) == differences(new, new) == []
    k = next(k for k in new.parts if k.startswith("rate:"))
    assert differences(new, replace(new, parts=dict(new.parts) | {k: new.parts[k] * 2}))                      # two days that have them are compared
    assert len([k for k in new.parts if k.startswith("rate:")]) == 20


def test_the_rate_times_the_share_is_the_term_of_the_take():
    rnd = random.Random(3)
    for _ in range(300):
        e = C.Epoch(HK, OWNER, rnd.randrange(10**12), rnd.randrange(65536), rnd.randrange(12000), rnd.random() / 10, rnd.randrange(1, 10**6), {NEW: rnd.randrange(1, 1000)},
                    (C.Parent(rnd.randrange(10**12), rnd.randrange(12000), (HK,), None),), 77)
        term, rate = C.take_parts([e]).get(f"take:{OWNER}:{NEW}"), C.take_rates([e])
        assert (term is None) == (rate == {}) and (term is None or e.shares[NEW] * rate[f"rate:{OWNER}:{HK}@77"] == pytest.approx(term, rel=1e-12))


# ---------------------------------------------------------------- in the service
def grown(conn, folder, cheap_links, hotkey):
    """the service with a link that comes after a day point; -> its stored days, its cut lock and what the node was asked"""
    w = HourWorld(conn, folder)
    w.svc.hourly.cheap_links = w.svc.checks.cheap_links = cheap_links
    table = w.state.table
    from dtao_live.cut_reads import key
    hot, own = TR.ck(w.state.hot[1]), w.state.owner[1]
    more = {key(f"STH|{W}"): bytes([1 << 2]) + TR.raw(w.state.hot[1]), key(f"POW|{hot}"): TR.raw(own)} | ({} if hotkey else {key(f"OH|{W}"): None})
    w.state.table = lambda b: table(b) | more
    w.begin()
    w.emissions(D + 40)
    w.hour(D + 300)
    link(w)
    w.hour(D + 600)
    return w


def same_digits(a, b):
    """to the last digits: the parts are added in another order"""
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same_digits(a[k], b[k]) for k in a)
    if isinstance(a, tuple):
        return len(a) == len(b) and all(map(same_digits, a, b))
    return a == pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(a, float) and b is not None else a == b


@pytest.mark.parametrize("hotkey", [False, True])
@pytest.mark.parametrize("kind", BOTH)
def test_the_service_gives_the_same_days_with_and_without(kind, hotkey, tmp_path):
    got = []
    for on in (False, True):
        (folder := tmp_path / str(on)).mkdir()
        w = grown(connect(kind), folder, on, hotkey)
        day = w.points.day_parts(SN1, ACTIVE, D)[0].parts
        assert day[f"covers:{W}"] == 1 and any(k.startswith("rate") for k in day) is on
        got.append(({k: v for k, v in day.items() if not k.startswith("rate")}, {v: (x.value, x.grade, x.parts) for v, (_b, x) in w.kept().items()}))
    assert got[0][0].keys() == got[1][0].keys() and all(near(got[1][0][k], v) for k, v in got[0][0].items())
    assert got[0][0][f"take:{TR.ck(1001)}:{W}"] and same_digits(got[0][1], got[1][1])
