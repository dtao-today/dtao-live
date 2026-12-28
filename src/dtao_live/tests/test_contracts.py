"""Contracts a payment router pays into (RULES 10.8 "Contracts"): who is one, and what goes in and comes back. The numbers of the tests are those of the frozen rule, section 5."""
from __future__ import annotations

import random
from collections import Counter
from dataclasses import replace

import pytest

from dtao_live import contracts as CT
from dtao_live import cut_days as CD
from dtao_live import detect_signs as DS
from dtao_live.contracts import CONTRACT, PAYOUT
from dtao_live.cut import core_flow
from dtao_live.detect import Swap, apply, detect_live, is_open
from dtao_live.detect_signs import LATER, detect_deep
from dtao_live.model import RAO, CheckValue, Cls, Kind, Member, Move, View
from dtao_live.owner_links import Owners, Seen
from dtao_live.score import flow_check, large_holders, rug_check, score, sets_of
from dtao_live import payout_status as PS
from dtao_live.payout_status import Judged, Status
from dtao_live.tests import test_cut as TC
from dtao_live.tests import test_cut_days as TD
from dtao_live.tests import test_score as TS
from dtao_live.tests.test_cut_days import A as FROM
from dtao_live.tests.test_cut_days import B as TO
from dtao_live.tests.test_cut_days import OWNER as OWN, ROUTER, Whole, no_prices, whole
from dtao_live.tests.test_detect import DAY, HI, OTHER, OWNER, SID, A, B, C, D, classes, deep, key, owner, owners_of, seed
from dtao_live.tests.test_rule_set import CON as LIST, ROWS, S2, T1, T2, WITH_B, big, router, side, through


# ================================================================ who is one
def find(c, rows=(), *wallets, **kw):
    return deep(c, rows or seed(), big(*(wallets or (A,)), **(LIST | kw)))


def the_row(d, rows=(), ck=B):
    return [(m.cls, m.sign, m.from_block, tuple(b for b, _i in m.evidence)) for m in apply(rows or seed(), d) if m.coldkey == ck and is_open(m)]


def test_1_and_2_the_tenth_wallet_makes_a_payout_contract():
    few, many = find(through(9)), find(through(10))
    assert side(few) == side(many) == WITH_B
    assert the_row(few) == [(Cls.CONTROLLED, CONTRACT, T2 + 10, (T2 + 10,))]
    assert the_row(many) == [(Cls.CONTROLLED, PAYOUT, T2 + 10, (T2 + 10, T2 + 29))]
    rows = apply(seed(), few)
    d = find(through(10), rows)
    assert the_row(d, rows) == the_row(many)
    assert d.side_changed, "whom it paid is looked at again"
    rows = apply(rows, d)
    again = find(through(10), rows)
    assert again.new == again.closed == []


def payees(c, rows):
    """who is paid by the owner, by the search of the hour with these links"""
    d = detect_live(SID, 0, HI, rows, owner(), c.moves, miner_reads=dict.fromkeys((f"7|{key(100 + i)}|{T2 + 20 + i}" for i in range(12)), False), rebuild=True)
    return {m.coldkey for m in apply(rows, d) if is_open(m) and m.cls is Cls.PAID}


def test_1_and_2_the_payees_are_paid_by_the_owner_until_the_tenth():
    for n in (9, 10):
        c = through(n)
        rows = apply(seed(), find(c))
        assert payees(c, rows) == ({key(100 + i) for i in range(9)} if n == 9 else set())
    linked = apply(rows, detect_live(SID, 0, HI, rows, owner(), c.moves, miner_reads={}, rebuild=True))
    assert not any(m.cls is Cls.PENDING for m in linked), "the payouts of a payout contract ask for no read"


def test_9_ten_different_wallets_outside_and_for_good():
    c = through(9)
    for i in range(5):
        c.send(T2 + 40 + i, B, key(100), 1)                                  # the same wallet again
    c.send(T2 + 50, B, OWNER, 1).send(T2 + 51, B, A, 1)                       # back to the owner side
    assert the_row(find(c))[0][1] == CONTRACT
    c.send(T2 + 60, B, key(150), 1)
    assert the_row(find(c))[0][1:] == (PAYOUT, T2 + 10, (T2 + 10, T2 + 60))
    rows = apply(seed(), find(c))
    c.send(T2 + 70, OWNER, key(101), 50).send(T2 + 70 + 30 * DAY, OWNER, key(101), 50)         # one of the ten is a controlled wallet from later on
    for have in (rows, seed()):                                                                # the host, and a new installation
        d = find(c, have)
        assert key(101) in side(d, have) and the_row(d, have)[0][1:] == (PAYOUT, T2 + 10, (T2 + 10, T2 + 60))


def test_9_a_payee_that_is_found_controlled_in_the_same_search_is_none_of_the_ten():
    c = through(10).send(T1, OWNER, key(101), 50).send(T2 + 2, OWNER, key(101), 50)
    assert the_row(find(c))[0][1] == CONTRACT and key(101) in side(find(c))
    c.send(T2 + 60, B, key(150), 1)
    assert the_row(find(c))[0][1:] == (PAYOUT, T2 + 10, (T2 + 10, T2 + 60))


def linked_by_its_alpha(n):
    """the payee key(101) got its first TAO from the owner, and alpha from the contract alone"""
    return through(n).tao(T2 + 15, OWNER, key(101), 1)


def test_13_and_17_a_wallet_linked_by_the_contracts_alpha_alone_is_one_of_the_ten_whatever_was_stored():
    few, ten = linked_by_its_alpha(5), linked_by_its_alpha(10)
    rows = apply(seed(), find(few))
    assert the_row(find(few))[0][1] == CONTRACT and key(101) in side(find(few)), "until then it is linked like the payee of any owner-side wallet"
    d = find(ten, rows)
    assert side(d, rows) == side(find(ten)) == WITH_B and the_row(d, rows) == the_row(find(ten)) and the_row(d, rows)[0][1] == PAYOUT
    rows = apply(rows, d)
    again = find(ten, rows)
    assert again.new == again.closed == []


def test_13_a_link_that_stands_without_the_contract_stays_at_the_tenth():
    few, ten = (linked_by_its_alpha(n).send(T2 + 16, OWNER, key(101), 5) for n in (5, 11))
    rows = apply(seed(), find(few))
    d = find(ten, rows)
    assert side(d, rows) == side(find(ten)) == WITH_B | {key(101): {Cls.CONTROLLED}} and the_row(d, rows)[0][1:] == (PAYOUT, T2 + 10, (T2 + 10, T2 + 30))


def test_15_and_17_two_contracts_are_no_payees_of_each_other_and_each_has_its_own_ten():
    two = {"contracts": frozenset({B, D})}
    c = through(9).send(T2 + 11, A, D, 5).send(T2 + 40, B, D, 1)
    assert [the_row(find(c, **two), ck=ck)[0][1] for ck in (B, D)] == [CONTRACT, CONTRACT]
    c.send(T2 + 41, B, key(150), 1)
    for i in range(3):
        c.send(T2 + 50 + i, D, key(160 + i), 1)
    d = find(c, **two)
    assert [the_row(d, ck=ck)[0][1] for ck in (B, D)] == [PAYOUT, CONTRACT]
    c.send(T2 + 60, D, key(150), 1).tao(T2 + 59, OWNER, key(150), 1)                # linked by the alpha of D, an ordinary wallet: it stands without that of B, but began later
    assert [the_row(find(c, **two), ck=ck)[0][1] for ck in (B, D)] == [PAYOUT, CONTRACT]


def test_16_a_payee_with_a_swapped_key_is_one_wallet():
    swap = (Swap(T2 + 50, 3, key(100), key(150)),)
    c = through(9).send(T2 + 60, B, key(150), 1)
    assert the_row(deep(c, seed(), big(A, **LIST), swaps=swap))[0][1] == CONTRACT and the_row(find(c))[0][1] == PAYOUT
    c.send(T2 + 61, B, key(151), 1)
    assert the_row(deep(c, seed(), big(A, **LIST), swaps=swap))[0][3] == (T2 + 10, T2 + 61)


# ---------------------------------------------------------------- judged at the 10th payout: what comes later doesn't undo it
def stays(before, after, then=None, **kw):
    """a payout contract on the host and on a new installation, before and after"""
    was = the_row(find(before, **kw))[0]
    rows = apply(seed(), find(before, **kw))
    d, new = find(after, rows, *(then or ()), **kw), find(after, (), *(then or ()), **kw)
    assert was[1:] == (PAYOUT, T2 + 10, (T2 + 10, T2 + 29)) and the_row(d, rows) == the_row(new) == [was]
    return d, rows


def test_one_of_the_ten_becomes_a_payment_router_later():
    m = key(105)
    late = through(10).tao(1500, OTHER, m, 1).send(T2 + 100, OWNER, m, 50).tao(T2 + 100 + 30 * DAY, OWNER, m, 5)
    d, rows = stays(through(10), late, (A, m))
    assert side(d, rows) == WITH_B | {m: {*ROWS}}


def test_one_of_the_ten_is_a_contract_the_router_pays_into_later():
    def life():
        return through(9).send(T2 + 29, B, D, 1)
    d, rows = stays(life(), life().send(T2 + 90, A, D, 5), contracts=frozenset({B, D}))
    assert the_row(d, rows, D)[0][1] == CONTRACT


def test_one_of_the_ten_becomes_an_owner_key_later():
    """the owner names a hotkey of that wallet as the subnet's owner hotkey: one cheap transaction"""
    m, c = key(105), through(10)
    rows = apply(seed(), find(c))
    now = [*rows, Member(SID, m, Cls.OWNER_KEY, HI - 5, None, "owner_key_read", (), "live")]
    new = [*seed(), Member(SID, m, Cls.OWNER_KEY, 100, None, "owner_key_read", (), "live")]                      # a new installation does not know since when
    for have in (now, new):
        assert the_row(find(c, have, key_spans={m: [(HI - 5, None)]}), have)[0][1:] == (PAYOUT, T2 + 10, (T2 + 10, T2 + 29))
    assert the_row(find(c, new, key_spans={m: [(T2, None)]}), new)[0][1] == CONTRACT, "a key at the payout is none of the ten"
    assert the_row(find(c, new), new)[0][1] == PAYOUT, "nobody says since when: it counts as outside"


def test_a_wallet_that_was_on_the_owner_side_at_its_payout_does_not_count_when_its_link_ends():
    w = key(101)
    c = through(8).send(T1, OWNER, w, 50).send(T2 + 2, OWNER, w, 50).send(T2 + 40, B, key(150), 1)               # w and nine others are paid while w is linked
    assert the_row(find(c))[0][1] == CONTRACT and w in side(find(c))
    two = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, HI, D)], (), (), HI)
    c.send(T2 + 50, D, w, 5000, sid=S2).send(T2 + 60, B, key(151), 1)                                            # another owner pays it more: the link ends
    assert w not in side(find(c, owners=two)) and the_row(find(c, owners=two))[0][1] == CONTRACT, "nine outside wallets"
    c.send(T2 + 70, B, w, 1)
    assert the_row(find(c, owners=two))[0][3] == (T2 + 10, T2 + 70), "paid again when it is outside"


def test_the_first_answer_is_worked_out_once():
    known = Judged()
    find(through(10), judged=known)
    assert [(c, act[0], x.outside) for (c, act), x in known.counts.items()] == [(B, T2 + 29, 10)]
    calls = []
    c = through(10)
    c.moves = (lambda real: lambda sid, cks, lo, hi: calls.append(hi) or real(sid, cks, lo, hi))(c.moves)
    find(c, judged=known)
    assert set(calls) == {HI}, "no search as of an earlier block"


def test_a_status_in_our_rows_stays_whatever_the_chain_and_the_lists_say_later():
    m = key(105)
    c = through(10).tao(1500, OTHER, m, 1).send(T1, OWNER, m, 50).tao(T2 + 1, OWNER, m, 5)
    rows = apply(seed(), find(c))
    assert the_row(find(c, rows, A, m), rows)[0][1] == PAYOUT, "the next release names one of the ten as a large miner"
    assert the_row(find(c, (), A, m))[0][1] == CONTRACT, "a new installation has only that list"
    have = [*rows, Member(SID, m, Cls.OWNER_KEY, 100, None, "owner_key_read", (), "live")]
    looks = []
    d = detect_deep(SID, HI, have, (), lambda sid, cks, lo, hi: looks.append(hi) or c.moves(sid, cks, lo, hi), c.tao_of, miner_reads=c.reads,
                    inputs=replace(big(A, **LIST), owners=owners_of(have, (), HI), alpha_from=c.alpha_from, acts_on=c.acts_on, key_spans={m: [(100, None)]}))
    assert the_row(d, have)[0][3] == (T2 + 10, T2 + 29) and set(looks) == {HI}, "and the chain is not asked again, after a restart either"


def counted(monkeypatch):
    n, real = Counter(), Status.__init__

    def init(self, hi, side_at, *a):
        real(self, hi, lambda block, silent: n.update([block]) or side_at(block, silent), *a)
    monkeypatch.setattr(Status, "__init__", init)
    return n


def test_payouts_to_the_owner_side_again_and_again_ask_for_no_look_back(monkeypatch):
    looks, c, asked, known = counted(monkeypatch), through(9), [], Judged()
    real = DS._ends_after
    monkeypatch.setattr(DS, "_ends_after", lambda *a: (lambda f: lambda *b: asked.append(b[2]) or f(*b))(real(*a)))
    for i in range(400):
        c.send(T2 + 60 + i, B, OWNER, 1)
    assert the_row(find(c, judged=known))[0][1] == CONTRACT and len(looks) == 1, "its link cannot have ended"
    find(c, judged=known)
    assert asked == [T2 + 60], "asked once, and never again for the same blocks"
    c.send(T2 + 600, B, key(150), 1)
    assert the_row(find(c))[0][3] == (T2 + 10, T2 + 600)


def test_there_is_a_limit_to_the_looks_back_and_the_next_search_goes_on(monkeypatch):
    monkeypatch.setattr(PS, "SEARCHES", 5)                                                                       # the tests of the installation leave theirs
    looks, w = counted(monkeypatch), key(101)
    c = through(9).send(T1, OWNER, w, 50).send(T2 + 2, OWNER, w, 50).send(T2 + 40, B, key(150), 1)
    two = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, HI, D)], (), (), HI)
    for i in range(20):
        c.send(T2 + 50 + 10 * i, D, w, .001, sid=S2).send(T2 + 55 + 10 * i, B, w, 1)                                 # each time its link can have ended, and has not
    known, n = Judged(), 0
    while True:
        looks.clear()
        d, n = find(c, owners=two, judged=known), n + 1
        assert sum(looks.values()) <= PS.SEARCHES * 2 ** (n - 1) and the_row(d)[0][1] == CONTRACT
        if LATER not in d.not_evaluated.values():
            break
    assert n == 3 and len(known.sides) == 21 and known.looks == 0, "twice as many each time, so it comes to an end"
    c.send(T2 + 900, B, key(151), 1)
    assert the_row(find(c, owners=two, judged=known))[0][3] == (T2 + 10, T2 + 900)


def test_a_contract_that_is_new_in_the_list_makes_the_answers_again():
    c, known = through(9).send(T2 + 11, A, D, 5).send(T2 + 40, B, D, 1), Judged()
    rows = apply(seed(), find(c, contracts=frozenset({B}), judged=known))
    d = find(through(9).send(T2 + 11, A, D, 5).send(T2 + 40, B, D, 1), seed(), contracts=frozenset({B, D}), judged=known)
    assert the_row(rows=(), d=find(c, contracts=frozenset({B})))[0][1] == PAYOUT and the_row(d)[0][1] == CONTRACT
    assert the_row(find(c, rows, contracts=frozenset({B, D}), judged=known), rows)[0][1] == PAYOUT, "what our rows hold stays"


def test_a_wallet_can_be_outside_without_being_paid_again():
    """the payee W is linked by the alpha of D alone; D gets its own ten, and then W is outside for B too"""
    w, two = key(108), {"contracts": frozenset({B, D})}
    c = through(10).send(T2 + 11, A, D, 50).tao(T2 + 12, OWNER, w, 1).send(T2 + 13, D, w, 1)
    assert the_row(find(c, **two))[0][1] == CONTRACT
    for i in range(10):
        c.send(T2 + 40 + i, D, key(120 + i), 1)
    assert the_row(find(c, **two), ck=D)[0][1] == PAYOUT and the_row(find(c, **two))[0][1] == CONTRACT, "judged at a payout"
    c.send(T2 + 60, B, key(100), 1)
    assert the_row(find(c, **two))[0][3] == (T2 + 10, T2 + 60), "to whomever it is"


def test_a_payee_that_was_an_owner_key_at_its_payout_does_not_count_when_it_is_none_later():
    c, m = through(10), key(105)
    rows = [*seed(), Member(SID, m, Cls.OWNER_KEY, T2 + 5)]
    assert the_row(find(c, rows, key_spans={m: [(T2 + 5, None)]}), rows)[0][1] == CONTRACT
    assert the_row(find(c, key_spans={m: [(T2 + 5, HI - 5)]}))[0][1] == CONTRACT, "the events say it"
    late = [*seed(), Member(SID, m, Cls.OWNER_KEY, T2 + 5, HI - 5)]
    assert the_row(find(c, late), late)[0][1] == CONTRACT, "or our rows"
    known = [*seed(), Member(SID, m, Cls.OWNER_KEY, 100, T2 + 28)]                                # the first search of an installation gives every owner key a row from the registration on
    assert the_row(find(c, known, key_spans={m: [(T2 + 26, T2 + 28)]}), known)[0][1] == PAYOUT, "the events say that it was none yet when it was paid"
    c.send(HI - 4, B, m, 1)
    assert the_row(find(c, key_spans={m: [(T2 + 5, HI - 5)]}))[0][3] == (T2 + 10, HI - 4), "paid when it is none"


def at_every_payout(self, contract, before):
    """payout_status.Status._reached without skipping anything"""
    paid = {}
    for m in self.moves_of(contract):
        act = m.block, m.event_idx
        if before is not None and act >= before:
            return None
        if m.kind is Kind.XFER_OUT and m.peer and (m.alpha or 0) > 0:
            paid.setdefault(m.peer, []).append(m.block)
            if len(paid) >= 10 and self._count(contract, act, paid)[0] >= 10:
                return act
    return None


def test_no_payout_that_could_be_the_tenth_is_skipped(monkeypatch):
    """random lives with repeated payouts, and with another owner who pays some of the payees"""
    monkeypatch.setattr(PS, "SEARCHES", 10_000)
    real, end, tens = Status._reached, T2 + 2500 + 30 * DAY, 0
    for i in range(150):
        r, c, swaps, big_ = life(9000 + i, bool(i % 2))
        x = key(250)
        for w in [key(100 + k) for k in range(16)]:
            if i % 3 == 0 and r.random() < .3:
                b = T2 + r.randrange(1500)
                c.send(b, x, w, 5000, sid=S2) if r.random() < .5 else c.tao(b, x, w, 5000)
            if r.random() < .5:
                for _ in range(3):
                    c.send(T2 + 50 + r.randrange(1800), r.choice((B, D)), w, 1)
            if r.random() < .3:
                b = T2 + 3 + r.randrange(300)
                c.tao(b, OWNER, w, 1).send(b + 1, OWNER, w, 1)
        own, got = Owners([Seen(7, 100, 101, OWNER), Seen(8, 100, 101, x)], (), swaps, end), []
        for f in (real, at_every_payout):
            monkeypatch.setattr(Status, "_reached", f)
            d = detect_deep(SID, end, seed(), swaps, c.moves, c.tao_of, miner_reads=c.reads,
                            inputs=replace(big(*big_, **(LIST | {"contracts": frozenset({B, D})})), owners=own, alpha_from=c.alpha_from, acts_on=c.acts_on))
            got.append({m.coldkey: m.evidence for m in d.new if m.sign == PAYOUT})
        assert got[0] == got[1], i
        tens += len(got[0])
    assert tens > 60


def test_an_open_read_of_a_payee_decides_nothing_yet():
    w = key(101)
    c = through(10).tao(T2 + 15, OWNER, w, 1).send(T2 + 16, OWNER, w, 5)                                         # its first TAO; was the account in use before our history?
    d = find(c, accounts={})
    assert the_row(d)[0][1] == CONTRACT and any(n.coldkey == w for n in d.needs) and f"wallet:{B}" in d.not_evaluated
    assert the_row(find(c, accounts={w: True}))[0][1] == PAYOUT and the_row(find(c, accounts={w: False}))[0][1] == CONTRACT
    rows = apply(seed(), find(through(10)))
    assert the_row(find(c, rows, accounts={}), rows)[0][1] == PAYOUT, "and undoes nothing"


def test_a_stored_link_names_no_payout_as_its_reason():
    w = key(101)
    rows = apply(seed(), find(linked_by_its_alpha(5)))
    c = linked_by_its_alpha(10).send(T2 + 100, OWNER, w, 5)
    host, new = apply(rows, find(c, rows)), apply(seed(), find(c))
    assert [m for m in host if m.coldkey == w and is_open(m)] == [m for m in new if m.coldkey == w] != []


def life(n, merge):
    """a random life: two contracts, payees with a TAO or alpha of the owner or of others, swapped keys (merge: also to another payee), a second payment router that comes later"""
    r, wallets, late = random.Random(n), [key(100 + i) for i in range(16)], key(140)
    c = router(A).send(T2 + 10, A, B, 50)
    if r.random() < .8:
        c.send(T2 + 11 + r.randrange(400), A, D, 50)
    todo, swaps = list[tuple](), []
    for i, w in enumerate(wallets):
        at, kind = T2 + 12 + r.randrange(600), r.random()
        if kind < .5:
            todo.append((at, "tao", OWNER if kind < .35 else OTHER, w))
        for con in (B, D):
            if r.random() < .75:
                todo += [(at + 1 + r.randrange(500), "send", con, w) for _ in range(r.choice((1, 1, 2)))]
        if r.random() < .15:
            todo.append((at + r.randrange(900), "send", OWNER, w))
        if r.random() < .2:
            swaps.append(Swap(at + 1 + r.randrange(700), 3, w, r.choice(wallets[i + 1:]) if merge and wallets[i + 1:] and r.random() < .5 else key(200 + i)))
            todo.append((swaps[-1].block + 1 + r.randrange(200), "send", r.choice((B, D)), swaps[-1].new))
    todo += [(T2 + r.randrange(900), "send", x, y) for x, y in ((D, B), (B, D)) if r.random() < .3]
    big_ = (A,)
    if r.random() < .4:
        big_ = (A, late)
        todo += [(1500, "tao", OTHER, late), (T2 + 20 + r.randrange(900), "send", r.choice((B, D)), late), (T2 + 5, "send", OWNER, late), (T2 + 5 + 30 * DAY, "tao", OWNER, late)]
    for b, what, x, y in sorted(todo):
        (c.tao if what == "tao" else c.send)(b, x, y, 1)
    return r, c, tuple(sorted({x.old: x for x in swaps}.values())), big_


def test_17_random_lives_give_the_host_and_a_new_installation_the_same():
    """a wallet that swaps its key to one with a life of its own can lose a sign that was made; the host keeps such a link (10.22), so with these only the contracts are compared"""
    kinds, changes = Counter(), 0
    for n in range(400):
        r, c, swaps, big_ = life(n, merge := bool(n % 2))

        def run(rows, hi, known=None, c=c, swaps=swaps, big_=big_):
            done = tuple(x for x in swaps if x.block <= hi)
            x = big(*big_, **(LIST | {"contracts": frozenset({B, D}), "judged": known}))
            return detect_deep(SID, hi, rows, done, c.moves, c.tao_of, miner_reads=c.reads, inputs=replace(x, owners=owners_of(rows, done, hi), alpha_from=c.alpha_from, acts_on=c.acts_on))

        def contracts(rows):
            return {(m.coldkey, m.sign, m.from_block, m.evidence) for m in rows if is_open(m) and m.sign in (CONTRACT, PAYOUT)}
        end, rows, was, mine, known = T2 + 2500 + 30 * DAY, seed(), set(), Judged(), Judged()
        for hi in [*sorted(r.sample(range(T2 + 20, T2 + 1500), 5)), end, end, end, end]:            # one search does not look back often enough for each of them
            rows = apply(rows, run(rows, hi, mine))
            now = {x for x in contracts(rows) if x[1] == PAYOUT}
            assert was <= now, (n, "for its whole life, with the same 10th payout")
            was, changes = now, changes + len(now - was)
        new = seed()
        for _ in range(4):
            new = apply(new, run(new, end, known))
        assert contracts(rows) == contracts(new) and (merge or classes(rows) == classes(new)), n
        kinds.update(m.sign for m in rows if is_open(m))
    assert kinds[PAYOUT] > 150 and kinds[CONTRACT] > 150 and kinds["coldkey_swap"] > 15 and kinds["payout_router"] > 850 and changes == kinds[PAYOUT], kinds


def test_17_the_same_on_a_chain_that_ends_at_the_tenth_payout():
    n = 0
    for i in range(150):
        _r, c, swaps, big_ = life(5000 + i, bool(i % 2))

        def run(hi, c=c, swaps=swaps, big_=big_):
            done = tuple(x for x in swaps if x.block <= hi)
            x = big(*big_, **(LIST | {"contracts": frozenset({B, D})}))
            d = detect_deep(SID, hi, seed(), done, c.moves, c.tao_of, miner_reads=c.reads, inputs=replace(x, owners=owners_of(seed(), done, hi), alpha_from=c.alpha_from, acts_on=c.acts_on))
            return {m.coldkey: m.evidence for m in apply(seed(), d) if m.sign == PAYOUT}
        for ck, ev in run(T2 + 2500 + 30 * DAY).items():
            n += 1
            assert run(ev[1][0]).get(ck) == ev and ck not in run(ev[1][0] - 1), (i, ck)
    assert n > 100


def test_is_it_a_contract_is_asked_for_the_block_of_the_first_transfer():
    c = through(10)
    d = find(c, contract_reads={})
    assert side(d) == {A: {*ROWS}} and [(n.kind, n.coldkey, n.block) for n in d.needs] == [("contract_read", B, T2 + 10)], "not read: no link"
    assert side(find(c, contract_reads={f"{B}|{T2 + 10}": False})) == {A: {*ROWS}} and side(find(c, contract_reads={f"{B}|{T2 + 10}": True})) == WITH_B
    rows = apply(seed(), find(c))
    d = find(c, rows, contract_reads={})
    assert d.new == d.closed == [] and d.needs, "and no link ends"


def test_10_the_contract_goes_with_its_router_and_the_new_key_of_a_router_pays_in_too():
    c = through(10)
    rows = apply(seed(), find(c))
    d = find(c, rows, exchanges=frozenset({A}))
    assert side(d, rows) == {} and {m.coldkey: m.to_block for m in d.closed}[B] == HI
    swaps = (Swap(T2 + 5, 3, A, C),)
    late = router(A).send(T2 + 10, C, B, 50)
    d = deep(late, seed(), big(A, **LIST), swaps=swaps)
    assert side(d) == WITH_B | {C: {*ROWS}} and the_row(d)[0][2] == T2 + 10


def test_11_a_contract_no_router_pays_into_an_exchange_and_one_other_owners_pay_are_left_alone():
    c = through(10)
    assert side(find(c, (), D)) == {}                                           # A is no large miner: no router, no contract
    assert side(find(c, contracts=frozenset({D}))) == {A: {*ROWS}}              # B is an ordinary wallet, whatever the router sends it
    assert side(find(c, exchanges=frozenset({B}))) == {A: {*ROWS}}
    c.send(T1 + 7, D, B, 5000, sid=S2)
    two = Owners([Seen(7, 100, HI, OWNER), Seen(8, 100, HI, D)], (), (), HI)
    assert B not in side(find(c, owners=two))


def test_without_the_list_of_contracts_nothing_changes():
    c = through(10)
    assert side(find(c, contracts=None)) == {A: {*ROWS}}
    rows = apply(seed(), find(c))
    d = find(c, rows, contracts=None)
    assert side(d, rows) == WITH_B and d.new == d.closed == [] and "input:contracts" in d.not_evaluated


def test_the_old_two_rows_of_the_contract_become_one_and_the_side_stays_the_same():
    old = [*seed(), *(Member(SID, w, cls, 100, None, "payout_router", ((T2 + 10, 2),), "made") for w in (A, B) for cls in ROWS)]
    d = find(through(10), old)
    assert side(d, old) == WITH_B and the_row(d, old)[0][1] == PAYOUT
    d = find(through(10), old, contracts=None)
    assert side(d, old) == WITH_B and the_row(d, old)[0][1] == PAYOUT, "and it does not end because the list could not be read"


# ================================================================ what goes in and what comes back
def mv(block, src, dst, alpha, idx=0):
    return Move(SID, block, idx, "con", None, Kind.XFER_IN if dst == "con" else Kind.XFER_OUT, alpha, None, src if dst == "con" else dst)


OURS = {"own", "ctrl", "key2", "r"}


def test_5_6_7_and_14_what_comes_back_undoes_the_wallets_own_the_latest_first_and_then_the_routers():
    ms = [mv(1, "r", "con", 100), mv(2, "own", "con", 30), mv(3, "ctrl", "con", 20), mv(4, "own", "con", 10), mv(5, "stranger", "con", 500), mv(6, "con", "own", 15), mv(7, "con", "own", 45),
          mv(8, "con", "key2", 10), mv(9, "con", "own", 500)]
    f = CT.flows(ms, OURS, {"r"})
    assert [(p.move.block, p.left) for p in f.puts] == [(2, 0), (3, 20), (4, 0)], "what one wallet gets undoes nothing of another"
    assert [(x.move.block, x.put.block, x.before, x.alpha) for x in f.undone] == [(6, 4, 0, 10), (6, 2, 0, 5), (7, 2, 5, 25)]
    assert [(x.move.block, x.router, x.alpha) for x in f.back] == [(7, "r", 20), (8, "r", 10), (9, "r", 70)], "never more than the router put in"
    assert [x.value(1000) for x in f.undone if x.put.block == 2] == [166, 834], "the parts of one deposit add up to it"
    swapped = CT.flows([ms[1], ms[7]], OURS, {"r"}, (), CT.final_keys([(3, "own", "key2")]))
    assert swapped.puts[0].left == 20 and not swapped.back, "the later key of the wallet that put it in"
    old = CT.flows([mv(1, "before", "con", 30), mv(4, "con", "before", 10)], OURS, {"r"}, (), CT.final_keys([(3, "before", "own")]))
    assert old.puts[0].left == 20, "and an earlier one"


def test_15_between_two_payout_contracts_nothing_counts():
    ms = [mv(1, "r", "con", 100), mv(2, "c2", "con", 30), mv(3, "con", "c2", 60)]
    f = CT.flows(ms, OURS | {"con", "c2"}, {"r"}, {"con", "c2"})
    assert not f.puts and not f.undone and not f.back
    f = CT.flows(ms, OURS | {"con", "c2"}, {"r"}, {"con"})
    assert f.puts[0].move.peer == "c2" and f.undone[0].alpha == 30 and f.back[0].alpha == 30, "one that is an ordinary wallet still: like any other"


def test_a_key_that_was_swapped_again_and_back():
    assert CT.final_keys([(1, "a", "b"), (2, "b", "c"), (3, "x", "c"), (4, "p", "q"), (5, "q", "p")]) == {"a": "c", "b": "c", "c": "c", "x": "c", "p": "p", "q": "p"}


# ---------------------------------------------------------------- days
CON, MINER = "contract", key(30)


def who(payout=True, *more):
    mine = frozenset({OWN, ROUTER, CON, *more})
    return CD.Who(frozenset({OWN}), mine, frozenset({ROUTER}), mine, contracts=frozenset({CON} if payout else ()))


def both(block, src, dst, alpha, idx=0):
    return [Move(TD.SID, block, idx, src, None, Kind.XFER_OUT, alpha * RAO, None, dst), Move(TD.SID, block, idx, dst, None, Kind.XFER_IN, alpha * RAO, None, src)]


FLOW = [*both(FROM + 5, ROUTER, CON, 40), *both(FROM + 6, OWN, CON, 9), *both(FROM + 7, CON, MINER, 25)]


def a_day(moves, w=None, reads=None):
    ev = Whole(moves, emitted=[(FROM + 100, 40 * RAO)], tao={m.block: [m.alpha / 10] for m in moves})
    _d, world = whole(ev, [(FROM, 100), (TO, 100)], w or who())
    world.miner_reads = reads or {}
    for ck in (OWN, ROUTER, CON):
        world.values.by[FROM][f"OH|{ck}"] = world.values.by[TO][f"OH|{ck}"] = None
    return CD.make_day(world, TD.SID, FROM, TO), world


def test_3_the_router_pays_the_miners_when_its_alpha_goes_in_and_nothing_is_counted_again():
    p, _w = a_day(FLOW)
    assert p.parts["router_paid"] == p.parts[f"router_paid:{ROUTER}"] == 40 * RAO and p.parts["router_paid_tao"] == pytest.approx(4 * RAO)
    assert not any(k.startswith("payroll") for k in p.parts if CON in k)
    q, _w = a_day([*FLOW, *both(FROM + 8, ROUTER, MINER, 5)])
    assert q.parts["router_paid"] == 45 * RAO, "what the router pays a miner itself counts as before"


def test_the_kept_wallet_list_of_the_hour_names_a_payout_contract_and_nothing_where_there_is_none():
    """at the 10th wallet nobody need be linked or go, when all it paid were registered miners: the subnet is still worked out at once"""
    from dtao_live.cut_hourly import _as_before
    from dtao_live.cut_live import covers_of
    before, now = who(False), who()
    assert "contracts" not in covers_of(before) and covers_of(now) == covers_of(before) | {"contracts": [CON]}
    assert _as_before(now, covers_of(before)) is None is _as_before(before, covers_of(now)) and _as_before(now, covers_of(now)) == now


def test_5_to_7_what_comes_back_comes_off_the_payouts_of_its_day_and_can_make_them_negative():
    p, _w = a_day([*FLOW, *both(FROM + 9, CON, OWN, 12)])
    assert p.parts["router_paid"] == 37 * RAO and p.parts["router_paid_tao"] == pytest.approx(3.7 * RAO)       # 9 undo the owner's own, 3 come off
    p, _w = a_day([*both(FROM - 50, ROUTER, CON, 40), *both(FROM + 9, CON, OWN, 100)])
    assert p.parts["router_paid"] == -40 * RAO and p.parts["router_paid_tao"] == pytest.approx(-4 * RAO)
    days = [TC.day(TC.B0, TC.B1, router_paid={TC.ROUTER: 100 * RAO}), TC.day(TC.B1, TC.B2, router_paid={TC.ROUTER: -300 * RAO})]
    r = TC.cut(TC.bundle(*days, members=((TC.ROUTER, Cls.ROUTER),)))
    assert r.parts["router_paid"] == -200 and r.parts["net_kept"] == pytest.approx(TC.OWNER_SLOT + 200), "what came back is his again"
    days[1] = TC.day(TC.B1, TC.B2, router_paid={TC.ROUTER: 9_000 * RAO})
    r = TC.cut(TC.bundle(*days, members=((TC.ROUTER, Cls.ROUTER),)))
    assert r.parts["router_paid"] == 9_100 and r.parts["nothing_kept"] and r.value is None, "a net below 0 is nothing kept"


def test_2_a_day_from_before_the_tenth_wallet_is_made_again_once_and_is_then_the_new_one():
    old, w = a_day(FLOW, who(False), {f"8|{MINER}|{FROM + 7}": True})
    assert old.parts["router_paid"] == 0 and old.parts[f"payroll:{CON}"] == 25 * RAO
    now = CD.World(w.values, w.events, {8: who()}, {})
    fresh, _w = a_day(FLOW)
    assert CD.outdated(old, now.who[8]) and not CD.outdated(fresh, now.who[8])
    no_prices(w)
    new = CD.extend_day(now, old)
    assert not CD.unpriced(CD.Day(now, TD.SID, FROM, TO)) and not CD.outdated(new, now.who[8])
    assert dict(new.parts) == dict(fresh.parts)
    back = CD.extend_day(CD.World(w.values, w.events, {8: who(False)}, w.miner_reads), new)
    assert dict(back.parts) == dict(old.parts), "and the other way round"


# ---------------------------------------------------------------- the score
def members(sign=PAYOUT):
    return [TS.key(), Member(TS.SID, TS.CTRL, Cls.CONTROLLED, 0), Member(TS.SID, TS.PAID, Cls.ROUTER, 0), Member(TS.SID, TS.PAID, Cls.CONTROLLED, 0),
            Member(TS.SID, TS.HOP, Cls.CONTROLLED, 0, sign=sign, evidence=((TS.B - 900, 0), (TS.B - 800, 0)))]


def scored(moves, sign=PAYOUT, worth=0.1, wallets=(), **kw):
    ms = members(sign)
    return TS.bundle(ms, [*(TS.wallet(m.coldkey, 0) for m in ms if m.coldkey not in {w.coldkey for w in wallets}), *wallets], moves,
                     transfer_tao={(m.block, m.event_idx): round(m.alpha * worth) for m in moves if m.kind is Kind.XFER_IN and m.peer in (TS.KEY, TS.CTRL)}, **kw)


IN = [*TS.sent(TS.PAID, TS.HOP, 5000, TS.B - 900), *TS.sent(TS.KEY, TS.HOP, 300, TS.B - 500), *TS.sent(TS.CTRL, TS.HOP, 200, TS.B - 400), *TS.sent(TS.BIG, TS.HOP, 700, TS.B - 300)]


def test_4_what_the_owner_side_puts_in_is_sold_at_that_moment():
    b = scored(IN)
    on, off = flow_check(b, View.L30), flow_check(b, View.K30)
    assert on.parts["tao"] == on.parts["tao_own_sold"] == pytest.approx(-50) and off.parts["tao"] == off.parts["tao_own_sold"] == pytest.approx(-30)
    rows = {r["coldkey"]: r for r in on.rows}
    assert rows[TS.KEY]["tao"] == pytest.approx(-30) and rows[TS.KEY]["contract_alpha"] == 300 and rows[TS.PAID]["tao"] == rows[TS.HOP]["tao"] == 0
    assert flow_check(scored(IN, CONTRACT), View.L30).parts["tao"] == 0, "an ordinary owner-side wallet: nothing was sold"
    early = [replace(m, block=TS.START[30]) for m in TS.sent(TS.KEY, TS.HOP, 300, TS.B - 500)]
    assert flow_check(scored(early), View.K30).parts["tao"] == 0 and flow_check(scored(early), View.K180).parts["tao"] == pytest.approx(-30)


def test_5_and_14_what_comes_back_is_entered_when_it_comes_back_at_the_value_it_was_sold_at():
    b = scored([*IN, *TS.sent(TS.HOP, TS.KEY, 100, TS.B - 200)])
    assert flow_check(b, View.K30).parts["tao"] == pytest.approx(-20) and flow_check(b, View.L30).parts["tao"] == pytest.approx(-40)
    b = scored([*IN, *TS.sent(TS.HOP, TS.KEY, 900, TS.B - 200)])
    assert flow_check(b, View.K30).parts["tao"] == 0 and flow_check(b, View.L30).parts["tao"] == pytest.approx(-20)
    first = [*IN[:2], *TS.sent(TS.KEY, TS.HOP, 100, TS.START[30] - 50)]                                       # put in before the 30 days, back inside them
    b = scored([*first, *TS.sent(TS.HOP, TS.KEY, 100, TS.B - 200)])
    b.transfer_tao = {k: 7 * RAO for k in b.transfer_tao}                                                      # its value then; what the return is worth plays no part
    assert (flow_check(scored(first), View.K180).parts["tao"], flow_check(b, View.K180).parts["tao"], flow_check(b, View.K30).parts["tao"]) == (-10, 0, 7)


def test_14_the_latest_deposit_is_undone_first():
    ms = [*IN[:2], *TS.sent(TS.KEY, TS.HOP, 100, TS.START[180] + 5000), *TS.sent(TS.KEY, TS.HOP, 100, TS.B - 500), *TS.sent(TS.HOP, TS.KEY, 100, TS.B - 100)]
    assert flow_check(scored(ms), View.K30).parts["tao"] == 0 and flow_check(scored(ms), View.K180).parts["tao"] == pytest.approx(-10)
    ms = list(IN[:2])
    for i in range(3):                                                                                         # the same alpha in and out again
        ms += [*TS.sent(TS.KEY, TS.HOP, 100, TS.B - 500 + 10 * i), *TS.sent(TS.HOP, TS.KEY, 100, TS.B - 495 + 10 * i)]
    assert flow_check(scored(ms), View.K30).parts["tao"] == 0


def test_the_contracts_own_trades_are_those_of_an_owner_side_wallet():
    assert flow_check(scored([*IN, TS.move(TS.HOP, Kind.SELL, 100, 7)]), View.L30).parts["tao"] == pytest.approx(-57)


def test_a_transfer_without_its_value_is_no_value_and_no_zero():
    c = flow_check(replace(scored(IN), transfer_tao={}), View.L30)
    assert c.value is None and "into the contract" in c.why_null
    early = scored([*IN[:2], *TS.sent(TS.KEY, TS.HOP, 300, TS.START[180] - 5000), *TS.sent(TS.CTRL, TS.HOP, 300, TS.B - 500)])
    early.transfer_tao = {}
    assert flow_check(early, View.K30).value == flow_check(early, View.K180).value == 0, "one before the window, or of a wallet that does not count here, is not asked for"


def test_8_all_it_holds_counts_in_rug_risk_and_it_is_no_large_holder():
    b = scored(IN, wallets=[TS.wallet(TS.HOP, 20_000, 1_000)])
    on, off = rug_check(b, True), rug_check(b, False)
    assert on.parts["unlocked"] == on.parts["controlled"] == pytest.approx(19_000) and on.parts["large_holder"] == 0 == off.parts["unlocked"]
    assert large_holders(b, sets_of(b).side, 100_000) == []


def test_3_core_flow_has_the_routers_transfers_and_not_the_payouts_of_the_contract():
    parts = TC.CORE | {"router_paid_tao": 4 * RAO}
    b = TC.bundle(TC.day(TC.B0, TC.B2, core=parts), members=((TC.ROUTER, Cls.ROUTER),))
    c = core_flow(b, View.L30, CheckValue(0.0, 5, parts={"tao": -3.0}))
    assert c.parts["router_paid"] == -4 and c.parts["owner"] == -3


def test_the_grade_is_that_of_the_weakest_check_with_the_sales_into_the_contract():
    assert score(scored(IN), TS.OPEN)[View.K30].flow.parts["tao_own_sold"] == pytest.approx(-30)
