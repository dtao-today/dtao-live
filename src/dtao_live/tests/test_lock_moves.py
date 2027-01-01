"""Locked alpha that moves with a stake transfer or a key swap: which transfers are asked for, what a failed read does, the rows of the release, a repaired block, and the values of an hour."""
from __future__ import annotations

import itertools
import json
import lzma
import random
from dataclasses import replace

import pytest

from dtao_live import cut_reads as CR
from dtao_live import lock_moves as LM
from dtao_live.lock_moves import FOUND, LESS, MORE, MOVE, SWAP, Sent, shares, split
from dtao_live.lock_walk import walk
from dtao_live.model import DayPart, LockMove, SubnetId
from dtao_live.reads import ReadError
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_cut_hourly import HourWorld
from dtao_live.tests.test_cut_live import SM, D
from dtao_live.tests.test_service import REG, START, World, acc, event, pay

RAO = TR.RAO
SID = SubnetId(1, REG)
A, B, C, X = (TR.ck(i) for i in (1001, 401, 402, 403))


def lock_event(w, block, who, alpha, name="StakeLocked", netuid=1):
    w.chain.events.setdefault(block, []).append({"extrinsic_idx": 1, "event": {"module_id": SM, "event_id": name, "attributes": {
        "coldkey": acc(who), "hotkey": acc(3001), "netuid": netuid, "amount": alpha * RAO}}})


def mode_event(w, block, who, on, netuid=1):
    w.chain.events.setdefault(block, []).append({"extrinsic_idx": 1, "event": {"module_id": SM, "event_id": "PerpetualLockUpdated", "attributes": {
        "coldkey": acc(who), "netuid": netuid, "enabled": on}}})


class Locks:
    """the locks of a chain by block, all permanent: {coldkey: {from block: alpha}}; what it was asked"""

    def __init__(self, monkeypatch, miners=()):
        self.by: dict[str, dict[int, float]] = {}
        self.miners, self.asked, self.down = set(miners), list[tuple[int, str, int]](), False
        monkeypatch.setattr(LM, "read_wallet_locks", self.read)
        monkeypatch.setattr(LM, "was_miner", lambda _link, asks: {x: x[1] in self.miners for x in asks})

    def at(self, ck, block):
        return next((a for b, a in sorted(self.by.get(ck, {}).items(), reverse=True) if b <= block), 0.0) * RAO

    def read(self, _link, asks, _hash_of):
        self.asked += asks
        out: dict[int, dict[str, bytes]] = {}
        for n, ck, b in asks:
            out.setdefault(b, {})[f"LOCKS|{n}|{ck}"] = json.dumps({"at": [self.at(ck, b)] * 2, "permanent": True}).encode()
        return out

    def ask(self, _block, _what, fn):
        if self.down:
            raise ReadError("no node answers")
        return fn(None)

    def doc(self, block):
        return {"locks": {f"1|{ck}": [x, 0, []] for ck in self.by if (x := self.at(ck, block))}}


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    world = World(connect(request.param), tmp_path, netuids=(1, 2))
    world.source.points.set_lock_cursor(START)
    for i in (401, 402, 403):
        world.state.stake[i] = {1: 10_000 * RAO}
    return world


def follow(w, chain):
    return w.source.locks.follow([SID, SubnetId(2, REG)], w.chain.head, chain.ask)


def rows(w):
    return [(m.block - START, m.kind, m.src, m.dst, m.alpha // RAO, m.mode, m.miner) for m in w.source.points.lock_moves()]


def test_only_transfers_of_wallets_that_can_hold_a_lock_are_asked_for(w, monkeypatch):
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 3: 900, START + 5: 100}, C: {START + 5: 800, START + 7: 0}, X: {START + 7: 800}}
    lock_event(w, START + 3, 401, 900)
    pay(w, 1, 403, 401, 50, START + 2)                                      # 403 never locked: not asked
    pay(w, 1, 401, 402, 9_900, START + 5)                                   # 9,100 are free, 800 of the lock go along
    pay(w, 1, 402, 403, 5_000, START + 7)                                   # who got the lock can send it on: found in the same run
    pay(w, 1, 401, 403, 10, START + 9)                                      # free alpha only: read, and nothing went along
    assert w.step(blocks=20, deep=True) and follow(w, chain)
    assert rows(w) == [(5, MOVE, B, C, 800, True, False), (7, MOVE, C, X, 800, True, False), (9, MOVE, B, X, 0, None, None)]
    assert w.source.points.lock_cursor() == w.chain.head and {b - START for _n, _ck, b in chain.asked} == {4, 5, 6, 7, 8, 9}
    chain.asked.clear()
    w.step(blocks=5)
    assert follow(w, chain) and not chain.asked, "each transfer is asked once"
    life = w.source.locks.life(SID, w.chain.head)
    assert [(e.kind, e.who, e.amount // RAO) for e in life.acts] == [("add", B, 900), ("move", B, 800), ("move", C, 800)] and life.bad is None
    assert w.source.locks.lent(SID, w.chain.head) == {X: 800 * RAO}


def test_a_failed_read_is_no_value_and_never_a_zero(w, monkeypatch):
    chain = Locks(monkeypatch)
    chain.by, chain.down = {B: {START + 3: 900, START + 5: 100}, C: {START + 5: 800}}, True
    lock_event(w, START + 3, 401, 900)
    pay(w, 1, 401, 402, 9_900, START + 5)
    w.step(blocks=20, deep=True)
    assert not follow(w, chain) and rows(w) == [] and w.source.points.lock_cursor() == START + 4, "the mark stays before the open transfer"
    why = w.source.locks.life(SID, w.chain.head).bad
    assert why and "not read yet" in why and B in why
    assert w.source.locks.life(SubnetId(2, REG), w.chain.head).bad is None, "the other subnets have nothing to wait for"
    chain.down = False
    monkeypatch.setattr(LM, "read_wallet_locks", lambda *_a: {})             # an answer without the wallet
    assert not follow(w, chain) and rows(w) == []
    monkeypatch.setattr(LM, "read_wallet_locks", chain.read)
    monkeypatch.setattr(LM, "was_miner", lambda _link, _asks: {})             # was the receiver a miner: no answer
    assert not follow(w, chain) and rows(w) == [] and w.source.locks.life(SID, w.chain.head).bad
    monkeypatch.setattr(LM, "was_miner", lambda _link, asks: dict.fromkeys(asks, True))
    assert follow(w, chain) and rows(w)[0][-1] is True and w.source.locks.life(SID, w.chain.head).bad is None


def test_without_a_mark_nothing_is_known(w):
    with w.source.points.conn.transaction():
        w.source.points.conn.execute("UPDATE sync_cursor SET block = %s WHERE name = 'lock_moves'", (LM.FIRST,))
    lock_event(w, START + 3, 401, 900)
    pay(w, 1, 401, 402, 9_900, START + 5)
    w.step(blocks=20, deep=True)
    assert w.source.locks.life(SID, w.chain.head).bad


def test_several_transfers_in_one_block_free_alpha_first():
    sends = [Sent(5, i, 1, MOVE, B, C, a * RAO) for i, a in enumerate((60, 50, 40))]
    assert [x // RAO for x in split(sends, 70 * RAO)] == [0, 30, 40] and split(sends, 0) == [0, 0, 0] and [x // RAO for x in split(sends, 150 * RAO)] == [60, 50, 40]


@pytest.mark.parametrize(("pairs", "gain", "want"), [
    ([("a", "b"), ("a", "c")], {"a": -200, "b": 200, "c": 0}, {("a", "b"): 200, ("a", "c"): 0}),
    ([("a", "b"), ("a", "c"), ("b", "d"), ("x", "b")], {"a": -500, "b": 100, "c": 300, "d": 150, "x": -50}, {("a", "b"): 200, ("a", "c"): 300, ("b", "d"): 150, ("x", "b"): 50}),
    ([("a", "b"), ("b", "a"), ("a", "c")], {"a": -90, "b": 60, "c": 30}, {("a", "b"): 60, ("b", "a"): 0, ("a", "c"): 30}),
    ([("a", "b"), ("b", "a"), ("a", "c")], {"a": 40, "b": -70, "c": 30}, {("a", "b"): 0, ("b", "a"): 70, ("a", "c"): 30}),
])
def test_who_got_the_lock_follows_from_the_locks_of_the_wallets(pairs, gain, want):
    got = shares(pairs, {k: v * RAO for k, v in gain.items()})
    assert {k: v / RAO for k, v in got.items()} == pytest.approx(want)


def test_transfers_that_go_round_in_a_circle_still_give_every_wallet_what_it_has():
    pairs, gain = [("a", "b"), ("b", "c"), ("c", "a"), ("a", "d")], {"a": -100, "b": 30, "c": 50, "d": 20}
    got = shares(pairs, {k: v * RAO for k, v in gain.items()})
    assert all(v >= 0 for v in got.values()) and {ck: round(sum(v for (_p, q), v in got.items() if q == ck) - sum(v for (p, _q), v in got.items() if p == ck)) // RAO for ck in gain} == gain
    assert shares([("a", "b")], {"a": 5 * RAO, "b": -5 * RAO}) == {}, "against the only transfer there was: not known"


def test_a_block_with_free_alpha_in_between_does_not_give_the_lock_to_the_wrong_wallet(w, monkeypatch):
    """500 locked, 100 free: 300 to B (200 of them locked), 300 free alpha come in, 300 free go to C. By the order alone C would have the lock, and the subnet no value from then on"""
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 3: 500, START + 5: 300}, C: {START + 5: 200}, X: {}}
    lock_event(w, START + 3, 401, 500)
    pay(w, 1, 401, 402, 300, START + 5)
    pay(w, 1, 9_001, 401, 300, START + 5)
    pay(w, 1, 401, 403, 300, START + 5)
    w.step(blocks=20, deep=True)
    assert follow(w, chain) and rows(w) == [(5, MOVE, B, C, 200, True, False), (5, MOVE, B, X, 0, None, None)]


def test_one_block_without_an_answer_holds_up_no_other(w, monkeypatch):
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 3: 900, START + 5: 800, START + 7: 700, START + 9: 600}, C: {START + 5: 100, START + 7: 200, START + 9: 300}}
    lock_event(w, START + 3, 401, 900)
    for b in (5, 7, 9):
        pay(w, 1, 401, 402, 1_000 if b > 5 else 9_000, START + b)
    w.step(blocks=20, deep=True)
    read = chain.read

    def lame(link, asks, hash_of):
        if any(b == START + 7 for _n, _ck, b in asks):
            raise ReadError("this block has no answer")
        return read(link, asks, hash_of)
    monkeypatch.setattr(LM, "read_wallet_locks", lame)
    assert not follow(w, chain) and [r[0] for r in rows(w)] == [5, 9] and w.source.points.lock_cursor() == START + 6 and w.source.locks.open == 1
    assert w.source.locks.life(SID, w.chain.head).bad and "all read up to block" in w.source.locks.words()
    monkeypatch.setattr(LM, "read_wallet_locks", read)
    chain.asked.clear()
    assert follow(w, chain) and [r[0] for r in rows(w)] == [5, 7, 9] and {b - START for _n, _ck, b in chain.asked} == {6, 7}
    assert w.source.points.lock_cursor() == w.chain.head and w.source.locks.life(SID, w.chain.head).bad is None


def test_a_lock_made_in_the_block_of_its_transfer_and_one_that_is_passed_through(w, monkeypatch):
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 5: 100}, C: {START + 5: 0}, X: {START + 5: 800}}
    lock_event(w, START + 5, 401, 900)
    pay(w, 1, 401, 402, 9_900, START + 5)
    pay(w, 1, 402, 403, 9_900, START + 5)
    w.step(blocks=20, deep=True)
    assert follow(w, chain) and rows(w) == [(5, MOVE, B, C, 800, True, False), (5, MOVE, C, X, 800, True, False)]


def test_a_key_swap_takes_the_lock_on_every_subnet_where_there_was_one(w, monkeypatch):
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 3: 900, START + 6: 0}, C: {START + 6: 900}}
    lock_event(w, START + 3, 401, 900)
    w.chain.events[START + 6] = [event("ColdkeySwapped") | {"event": {"module_id": SM, "event_id": "ColdkeySwapped", "attributes": {"old_coldkey": acc(401), "new_coldkey": acc(402)}}}]
    pay(w, 1, 402, 403, 10, START + 9)                                      # the new key can hold the lock now: asked for
    w.step(blocks=20, deep=True)
    assert follow(w, chain) and rows(w) == [(6, SWAP, B, C, 900, True, None), (9, MOVE, C, X, 0, None, None)]


def test_a_repaired_block_is_asked_for_again(w, monkeypatch):
    test_only_transfers_of_wallets_that_can_hold_a_lock_are_asked_for(w, monkeypatch)
    s = w.source.store
    with s.conn.transaction():
        s.drop_lock_moves(START + 7, START + 7)
    assert [r[0] for r in rows(w)] == [5, 9] and w.source.points.lock_cursor() == START + 6
    w.source.forget()
    assert w.source.locks.life(SID, w.chain.head).bad, "the block is open again"
    chain = Locks(monkeypatch)
    chain.by = {C: {START + 5: 800, START + 7: 0}, X: {START + 7: 800}}
    assert follow(w, chain) and [r[0] for r in rows(w)] == [5, 7, 9] and {b - START for _n, _ck, b in chain.asked} == {6, 7}, "only that block"


def packed(tmp_path, monkeypatch, to, *rows, reg=REG):
    f = tmp_path / "lock_moves.json.xz"
    f.write_bytes(lzma.compress(json.dumps({"to": to, "regs": {"1": reg}, "rows": rows}).encode()))
    monkeypatch.setattr(LM, "PACKED", f)


def test_the_rows_of_the_release_are_put_on_our_own_events(w, monkeypatch, tmp_path):
    chain = Locks(monkeypatch)
    lock_event(w, START + 3, 401, 900)
    pay(w, 1, 401, 402, 9_900, START + 5)
    pay(w, 1, 401, 403, 10, START + 9)
    w.step(blocks=20, deep=True)
    packed(tmp_path, monkeypatch, START + 8, [START + 5, 1, MOVE, B, C, 800 * RAO, False, False], [START + 6, 1, MOVE, B, X, 5 * RAO, False, False],
           [START + 7, 1, LESS, C, None, 3 * RAO, None, None])
    assert LM.bring(w.source) == 2, "the transfer of block 6 is not here: its row is left out"
    assert rows(w) == [(5, MOVE, B, C, 800, False, False), (7, LESS, C, None, 3, None, None)] and w.source.points.lock_cursor() == START + 8
    own = [m.event_idx for m in w.source.straight(SID, [B], START + 4, START + 5) if m.peer == C]
    assert [m.idx for m in w.source.points.lock_moves()] == [*own, FOUND] and LM.bring(w.source) == 0
    assert follow(w, chain) and {b - START for _n, _ck, b in chain.asked} == {8, 9}, "only what came after the file"


def test_rows_of_an_earlier_registration_are_left_out(w, monkeypatch, tmp_path):
    w.step(blocks=20, deep=True)
    packed(tmp_path, monkeypatch, START + 8, [START + 5, 1, LESS, C, None, 3 * RAO, None, None], reg=REG - 5)
    assert LM.bring(w.source) == 0 and rows(w) == []


def test_the_locks_of_the_chain_against_their_acts(w, monkeypatch):
    test_only_transfers_of_wallets_that_can_hold_a_lock_are_asked_for(w, monkeypatch)
    p, at, locks = w.source.points, w.chain.head, w.source.locks
    doc = {"locks": {f"1|{B}": [100 * RAO, 0, []], f"1|{X}": [800 * RAO, 0, []]}}
    life = locks.life(SID, at)
    assert locks.proven(life, SID, at).bad, "a lock lies with another wallet than its maker, and nobody looked at the chain"
    locks.compare([SID], at, doc)
    assert locks.proven(locks.life(SID, at), SID, at).bad is None and len(rows(w)) == 3
    doc["locks"] |= {f"1|{X}": [790 * RAO, 0, []]}
    for _again in range(2):
        locks.compare([SID], at, doc)
        assert rows(w)[3:] == [(at - START, LESS, X, None, 10, None, None)], "smaller without an event: unlocked there. A second run finds the same"
    assert locks.lent(SID, at) == {X: 790 * RAO} and not locks.life(SID, at).more
    doc["locks"] |= {f"1|{X}": [900 * RAO, 0, []]}
    locks.compare([SID], at, doc)
    assert [r[1] for r in rows(w)[3:]] == [MORE] and locks.life(SID, at).more == {X: 100 * RAO} and at in p.locks_proven()


def key(who, hotkey=2001):
    return CR.key(f"LOCK|{TR.ck(who)}|1|{TR.ck(hotkey)}")


def value(alpha, last):
    return int(alpha * RAO).to_bytes(8, "little") + bytes(16) + last.to_bytes(8, "little")


@pytest.fixture(params=BOTH)
def h(request, tmp_path):
    """an owner with a permanent lock of 50,000 from before the window, and 50,000 locked in it"""
    w = HourWorld(connect(request.param), tmp_path)
    w.source.points.set_lock_cursor(w.chain.head)
    w.state.stake[402], w.state.stake[1001] = {1: 1_000 * RAO}, {1: 200_000 * RAO}
    w.lock(w.chain.head + 2, 50_000, 100_000)
    return w


def goes(w, block, sent, locked, who=1001, to=402):
    """a transfer that takes locked alpha along; the chain has the lock of the receiver from then on, permanent"""
    pay(w, 1, who, to, sent, block)
    i, (_ck, n, hk, mass, last) = next((i, x) for i, x in enumerate(w.state.locks) if x[:2] == (who, 1))
    table = w.state.table
    w.state.table = lambda b: table(b) | ({key(to, hk): value(0, REG + 1)} if b < block else {}) | ({key(who, hk): value(mass // RAO, last)} if last <= b < block else {})
    w.state.locks[i] = (who, n, hk, mass - locked * RAO, block)
    w.state.locks.append((to, n, hk, locked * RAO, block))
    w.state.modes[to, n] = False


def test_a_lock_that_goes_to_a_stranger_stays_the_owners(h):
    h.begin()
    goes(h, D + 40, 80_000, 70_000)                                          # the 50,000 of before the window and 20,000 of the new ones
    h.emissions(D + 100)
    got = h.hour(D + 300)
    assert [(m.block, m.alpha // RAO, m.mode, m.miner) for m in h.points.lock_moves(carried=True) if m.kind == MOVE] == [(D + 40, 70_000, True, False)]
    for view in ("K30", "L30"):
        x = got[view][1]
        assert x.why_null is None and x.parts["new_locks"] == pytest.approx(50_000, abs=1), "locked in the window by the owner, wherever it lies now"
        assert x.parts["lock_release"] == pytest.approx(0, abs=1e-3)
    assert D + 300 in h.points.locks_proven()


def test_an_hour_whose_locks_cannot_be_read_has_no_value(h, monkeypatch):
    h.begin()
    goes(h, D + 40, 80_000, 30_000)
    h.emissions(D + 100)
    h.emissions(D + 400)
    good = LM.read_wallet_locks
    monkeypatch.setattr(LM, "read_wallet_locks", lambda *_a: (_ for _ in ()).throw(ReadError("no answer")))
    got = h.hour(D + 300)
    assert got["K30"][1].value is None and "not read yet" in got["K30"][1].why_null and not [m for m in h.points.lock_moves(carried=True) if m.kind == MOVE]
    monkeypatch.setattr(LM, "read_wallet_locks", good)
    got = h.hour(D + 600)
    assert got["K30"][1].value is not None and len([m for m in h.points.lock_moves(carried=True) if m.kind == MOVE]) == 1, got["K30"][1].why_null


def test_between_the_hours_a_score_asks_only_our_own_nodes_and_never_shows_a_wrong_value(h, monkeypatch):
    h.begin()
    h.emissions(D + 100)
    h.hour(D + 300)
    good = LM.read_wallet_locks
    asked = []
    monkeypatch.setattr(LM, "read_wallet_locks", lambda _l, asks, _h: asked.append(sorted(asks)) or (_ for _ in ()).throw(ReadError("no answer")))
    goes(h, D + 310, 80_000, 30_000)
    h.to(D + 320)
    x = h.cut("K30")
    assert asked and x.value is None and "not read yet" in x.why_null and x.why_null.startswith("a trade or lock changed"), "null with the reason: the last settled value is shown"
    assert "all read up to block" in h.source.locks.words() and "1 transfers behind it" in h.source.locks.words()
    monkeypatch.setattr(LM, "read_wallet_locks", good)
    h.step(blocks=10)
    x = h.cut("K30")
    assert x.why_null is None and x.parts["new_locks"] == pytest.approx(50_000, abs=1) and "no answer" not in h.source.locks.words()
    monkeypatch.setattr("dtao_live.cut_live.gone", lambda _nodes, _block: True)
    asked.clear()
    monkeypatch.setattr(LM, "read_wallet_locks", lambda *_a: asked.append(1) or {})
    h.points.set_lock_cursor(D + 305)
    h.source.locks.forget()
    assert not h.svc.hourly._locks_now(h.chain.head) and not asked, "what only an archive has waits for the hourly run"


def test_a_transfer_of_long_ago_waits_for_an_archive_and_the_other_subnets_do_not(w, monkeypatch):
    chain = Locks(monkeypatch)
    lock_event(w, START + 3, 401, 900)
    lock_event(w, START + 3, 401, 900, netuid=2)
    w.state.stake[401][2] = 10_000 * RAO
    pay(w, 1, 401, 402, 9_900, START + 5)
    w.step(blocks=20, deep=True)
    chain.down = True
    assert not follow(w, chain) and w.source.locks.open == 1
    bad = [w.source.locks.life(SubnetId(n, REG), w.chain.head).bad for n in (1, 2)]
    assert bad[0] and "around its transfer" in bad[0] and bad[1] is None


# ---------------------------------------------------------------- whatever one block does: at worst one wallet on one subnet is not known, and the mark goes on for everybody else
S2 = SubnetId(2, REG)


def swap_event(w, block, old, new):
    attrs = {"old_coldkey": acc(old), "new_coldkey": acc(new)}
    w.chain.events.setdefault(block, []).append(event("ColdkeySwapped") | {"event": {"module_id": SM, "event_id": "ColdkeySwapped", "attributes": attrs}})


def another_subnet(w, block):
    """a wallet with a lock on subnet 2 that sends free alpha at a later block"""
    w.state.stake[404] = {1: 10_000 * RAO, 2: 10_000 * RAO}
    lock_event(w, START + 3, 404, 10, netuid=2)
    pay(w, 2, 404, 403, 5, START + block)


def all_read(w, chain):
    return follow(w, chain) and w.source.points.lock_cursor() == w.chain.head and w.source.locks.life(S2, w.chain.head).bad is None


def test_a_transfer_and_a_key_swap_in_one_block(w, monkeypatch):
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 3: 900, START + 5: 0}, C: {START + 5: 900}}
    lock_event(w, START + 3, 401, 900)
    another_subnet(w, 9)
    pay(w, 1, 401, 403, 5, START + 5)
    swap_event(w, START + 5, 401, 402)
    w.step(blocks=20, deep=True)
    assert all_read(w, chain) and w.source.locks.life(SID, w.chain.head).bad is None
    assert [r[:5] for r in rows(w) if r[4]] == [(5, SWAP, B, C, 900)]


def permanent(w, *who):
    for i in who:
        mode_event(w, START + 3, i, True)


def test_a_lock_that_fell_by_more_than_was_sent_stops_nobody(w, monkeypatch):
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 3: 900, START + 5: 0}, C: {}}
    lock_event(w, START + 3, 401, 900)
    another_subnet(w, 9)
    permanent(w, 401)
    pay(w, 1, 401, 403, 5, START + 5)
    w.step(blocks=20, deep=True)
    at = w.chain.head
    chain.by[X] = {START + 5: 5}
    assert all_read(w, chain) and [r[:5] for r in rows(w) if r[4]] == [(5, MOVE, B, X, 5)]
    w.source.locks.compare([SID], at, chain.doc(at))
    assert [r[:5] for r in rows(w)[2:]] == [(at - START, LESS, B, None, 895)], "the lock map of the hour says what is missing"


def test_two_wallets_that_exchange_their_locks_in_one_block(w, monkeypatch):
    """B sends its lock of 900 to X and gets C's lock of 900: its own lock is as large as before"""
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 3: 900}, C: {START + 3: 900, START + 5: 0}, X: {START + 5: 900}}
    lock_event(w, START + 3, 401, 900)
    lock_event(w, START + 3, 402, 900)
    pay(w, 1, 401, 403, 10_000, START + 5)
    pay(w, 1, 402, 401, 10_000, START + 5)
    permanent(w, 401, 402)
    w.step(blocks=20, deep=True)
    at = w.chain.head
    assert follow(w, chain) and [r[:5] for r in rows(w)] == [(5, MOVE, B, X, 900), (5, MOVE, C, B, 900)]
    w.source.locks.compare([SID], at, chain.doc(at))
    life = w.source.locks.proven(w.source.locks.life(SID, at), SID, at)
    r = walk(life, {B}, START, at)
    assert life.bad is None and not life.more and dict(r.new) == {B: 900 * RAO} and r.release == 0


def test_locks_that_fit_no_answer_leave_one_subnet_without_a_value(w, monkeypatch):
    """C's lock grew although nothing could have brought it: who got B's lock is not known"""
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 3: 900, START + 5: 400}, C: {START + 5: 700}, X: {START + 5: 300}}
    lock_event(w, START + 3, 401, 900)
    another_subnet(w, 9)
    pay(w, 1, 401, 402, 5_000, START + 5)
    pay(w, 1, 401, 403, 5_000, START + 5)
    w.step(blocks=20, deep=True)
    at = w.chain.head
    assert all_read(w, chain)
    assert [(m.alpha // RAO, m.sure) for m in w.source.points.lock_moves(hi=START + 5)] == [(0, True), (500, False)] and [r[5] for r in rows(w)[:2]] == [None, None]
    life = w.source.locks.life(SID, at)
    assert life.bad is None and walk(life, {B}, START, at).doubt == START + 5 and not walk(life, {A}, START, at).doubt, "only a side whose lock it was has no value"


@pytest.mark.parametrize(("wallets", "dense"), [(3, .9), (4, .9), (6, .9), (8, .5), (12, .9)])
def test_who_got_the_lock_is_found_whenever_the_transfers_can_have_done_it(wallets, dense):
    """or anyone could take the value from an owner: strangers who send to each other a lot, and one of them a grain of locked alpha to the owner"""
    r = random.Random(wallets)
    for _ in range(60):
        who = [f"w{i}" for i in range(wallets)]
        pairs = [p for p in itertools.permutations(who, 2) if r.random() < dense]
        gain = dict.fromkeys(who, 0.0)
        for a, b in pairs:
            x = r.choice((0, 0, r.random() * 1000 * RAO))
            gain[a] -= x
            gain[b] += x
        got, end = shares(pairs, gain), dict.fromkeys(who, 0.0)
        for (a, b), x in got.items():
            end[a] -= x
            end[b] += x
        assert (got or not pairs) and got.keys() <= set(pairs) and min(got.values(), default=0) >= 0 and max(abs(end[ck] - gain[ck]) for ck in who) <= LM.OFF


def test_strangers_that_send_to_each_other_do_not_take_the_owners_value(w, monkeypatch):
    chain, ids = Locks(monkeypatch), (401, 402, 403, 404)
    w.state.stake[404] = {1: 10_000 * RAO}
    pairs, r = list(itertools.permutations(ids, 2)), random.Random(4)
    r.shuffle(pairs)
    gain = dict.fromkeys(ids, 0)
    for a, b in pairs:
        x = r.choice((0, 0, r.randrange(1, 90)))
        gain[a] -= x
        gain[b] += x
    gain[401] -= 1
    chain.by = {TR.ck(i): {START + 3: 500, START + 5: 500 + gain[i]} for i in ids} | {A: {START + 5: 1}}
    for i in ids:
        lock_event(w, START + 3, i, 500)
    for a, b in [*pairs, (401, 1001)]:
        pay(w, 1, a, b, 100, START + 5)
    w.step(blocks=20, deep=True)
    assert follow(w, chain) and w.source.locks.unsure == []
    life = w.source.locks.life(SID, w.chain.head)
    assert [(e.amount, e.sure) for e in life.acts if e.to == A] == [(RAO, True)] and not walk(life, {A}, START, w.chain.head).doubt


def test_a_transfer_without_its_stake_legs_is_read_all_the_same(w, monkeypatch):
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 3: 900, START + 5: 100}, C: {START + 5: 800}}
    lock_event(w, START + 3, 401, 900)
    w.chain.events[START + 5] = [event("StakeTransferred", acc(401), acc(402), acc(2001), 1, 1, 5)]
    w.step(blocks=20, deep=True)
    assert follow(w, chain) and rows(w) == [(5, MOVE, B, C, 800, True, False)] and w.source.locks.life(SID, w.chain.head).bad is None


def test_a_lock_event_that_is_stored_undecoded_is_no_missing_holder(w, monkeypatch):
    chain = Locks(monkeypatch)
    lock_event(w, START + 3, 401, 900)
    w.step(blocks=20, deep=True)
    real = w.source.store.named_rows

    def undecoded(names, *a):
        got = real(names, *a)
        return [replace(r, raw="0x00") if r.name.endswith("StakeLocked") else r for r in got]
    monkeypatch.setattr(w.source.store, "named_rows", undecoded)
    w.source.forget()
    assert not follow(w, chain) and w.source.points.lock_cursor() == START and "undecoded" in w.source.locks.life(SID, w.chain.head).bad


def test_the_release_lacks_a_transfer(w, monkeypatch, tmp_path):
    """the mark stays before it, and it is read"""
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 3: 900, START + 5: 100}, C: {START + 5: 800}}
    lock_event(w, START + 3, 401, 900)
    pay(w, 1, 401, 402, 9_900, START + 5)
    w.step(blocks=20, deep=True)
    w.source.points.conn.execute("UPDATE sync_cursor SET block = %s WHERE name = 'lock_moves'", (LM.FIRST,))
    packed(tmp_path, monkeypatch, START + 8)
    assert LM.bring(w.source) == 0 and w.source.points.lock_cursor() == START + 4
    assert w.source.locks.life(SID, w.chain.head).bad and follow(w, chain) and rows(w) == [(5, MOVE, B, C, 800, True, False)]


def test_an_undecoded_lock_event_does_not_stop_the_start_of_the_service(w, monkeypatch, tmp_path):
    lock_event(w, START + 3, 401, 900)
    pay(w, 1, 401, 402, 9_900, START + 5)
    w.step(blocks=20, deep=True)
    w.source.points.conn.execute("UPDATE sync_cursor SET block = %s WHERE name = 'lock_moves'", (LM.FIRST,))
    packed(tmp_path, monkeypatch, START + 8, [START + 5, 1, MOVE, B, C, 800 * RAO, False, False])
    real = w.source.store.named_rows
    monkeypatch.setattr(w.source.store, "named_rows", lambda names, *a: [replace(r, raw="0x00") if r.name.endswith("StakeLocked") else r for r in real(names, *a)])
    w.source.forget()
    assert LM.bring(w.source) == 1 and w.source.points.lock_cursor() == LM.FIRST and w.source.locks.life(SID, w.chain.head).bad


def test_the_release_is_newer_than_our_events(w, monkeypatch, tmp_path):
    w.step(blocks=20, deep=True)
    w.source.points.conn.execute("UPDATE sync_cursor SET block = %s WHERE name = 'lock_moves'", (LM.FIRST,))
    packed(tmp_path, monkeypatch, w.chain.head + 5_000)
    LM.bring(w.source)
    assert w.source.points.lock_cursor() == w.source.store.cursor()[0], "a transfer behind our newest event is still to come"


def test_a_loss_that_a_later_block_found_first_is_counted_once(w, monkeypatch):
    chain = Locks(monkeypatch)
    monkeypatch.setattr(LM, "day_point", lambda b: b)
    lock_event(w, START + 3, 401, 900)
    chain.by = {B: {START + 3: 900, START + 6: 890}}
    pay(w, 1, 402, 403, 1, START + 4)
    w.step(blocks=20, deep=True)
    assert follow(w, chain)
    locks = w.source.locks
    for b, want in ((15, [15]), (10, [10]), (20, [10]), (15, [10])):
        locks.compare([SID], START + b, chain.doc(START + b))
        assert [r[:3] for r in rows(w)] == [(x, LESS, B) for x in want] and not locks.life(SID, START + 20).more, b


@pytest.mark.parametrize("left", [100, 0])                                       # of 900: a part of the lock went along, or all of it
def test_a_transfer_that_turns_up_later_takes_the_loss_back_by_itself(w, monkeypatch, left):
    """a block lacked the transfer, and an hour booked the owner's lock as smaller. When the block is repaired the subnet has its value again, without anybody's help"""
    chain, locks = Locks(monkeypatch), w.source.locks
    chain.by = {B: {START + 3: 900, START + 5: left}, C: {START + 5: 900 - left}}
    lock_event(w, START + 3, 401, 900)
    permanent(w, 401)
    pay(w, 1, 401, 402, 9_900, START + 5)
    w.step(blocks=20, deep=True)
    real = locks.sends
    locks.sends = lambda *_a: []
    assert follow(w, chain)
    for b in (10, 12):
        locks.compare([SID], START + b, chain.doc(START + b))
    assert [r[:5] for r in rows(w)] == [(10, LESS, B, None, 900 - left), (10, MORE, C, None, 900 - left), (12, MORE, C, None, 900 - left)]
    locks.sends = real
    with w.source.store.conn.transaction():
        w.source.store.drop_lock_moves(START + 5, START + 5)                     # as replace_range does it
    w.source.forget()
    assert follow(w, chain) and [r[:5] for r in rows(w)][:2] == [(5, MOVE, B, C, 900 - left), (10, LESS, B, None, 900 - left)]
    locks.compare([SID], START + 15, chain.doc(START + 15))
    life = locks.life(SID, START + 15)
    r = walk(life, {B}, START, START + 15)
    assert [r[:5] for r in rows(w) if r[1] == MOVE] == [(5, MOVE, B, C, 900 - left)] and not life.more and (dict(r.new), r.release, r.lost) == ({B: 900 * RAO}, 0, 0)


def test_one_transfer_that_was_found_as_two_losses_takes_both_back(w, monkeypatch):
    """two hours each booked a part of the owner's lock as lost, one wrong lock map between them. The transfer that turns up explains them together, neither alone"""
    chain, locks = Locks(monkeypatch), w.source.locks
    chain.by = {B: {START + 3: 1000, START + 5: 100}, C: {START + 5: 900}}
    lock_event(w, START + 3, 401, 1000)
    permanent(w, 401)
    pay(w, 1, 401, 402, 9_900, START + 5)
    w.step(blocks=20, deep=True)
    real = locks.sends
    locks.sends = lambda *_a: []
    assert follow(w, chain)
    locks.compare([SID], START + 10, {"locks": {f"1|{B}": [600 * RAO, 0, []], f"1|{C}": [900 * RAO, 0, []]}})
    locks.compare([SID], START + 12, chain.doc(START + 12))
    assert [r[:5] for r in rows(w) if r[1] == LESS] == [(10, LESS, B, None, 400), (12, LESS, B, None, 500)]
    locks.sends = real
    with w.source.store.conn.transaction():
        w.source.store.drop_lock_moves(START + 5, START + 5)
    w.source.forget()
    assert follow(w, chain)
    locks.compare([SID], START + 15, chain.doc(START + 15))
    life = locks.life(SID, START + 15)
    r = walk(life, {B}, START, START + 15)
    assert [r[:5] for r in rows(w) if r[1] in (MOVE, LESS)] == [(5, MOVE, B, C, 900)] and not life.more and (dict(r.new), r.lost) == ({B: 1000 * RAO}, 0)


def test_a_wrong_lock_map_of_one_hour_is_forgotten_in_the_next(w, monkeypatch):
    chain, locks = Locks(monkeypatch), w.source.locks
    chain.by = {B: {START + 3: 900, START + 8: 895}, C: {START + 3: 50}}
    lock_event(w, START + 3, 401, 900)
    lock_event(w, START + 3, 402, 50)
    permanent(w, 401, 402)
    w.step(blocks=20, deep=True)
    assert follow(w, chain)
    locks.compare([SID], START + 10, chain.doc(START + 10))
    locks.compare([SID], START + 12, {"locks": {f"1|{C}": [50 * RAO, 0, []]}})
    assert [r[:5] for r in rows(w)] == [(10, LESS, B, None, 5), (12, LESS, B, None, 895)]
    locks.compare([SID], START + 15, chain.doc(START + 15))
    assert [r[:5] for r in rows(w)] == [(10, LESS, B, None, 5)] and not locks.life(SID, START + 15).more, "the true loss stays"
    locks.compare([SID], START + 18, {"locks": chain.doc(START + 18)["locks"] | {f"1|{C}": [57 * RAO, 0, []]}})
    assert [r[:5] for r in rows(w)] == [(10, LESS, B, None, 5), (18, MORE, C, None, 7)], "a larger lock that no earlier loss explains is still one"


def test_a_line_about_a_lock_nobody_knows_who_got_comes_with_its_row(w, monkeypatch):
    test_locks_that_fit_no_answer_leave_one_subnet_without_a_value(w, monkeypatch)
    assert len(w.source.locks.unsure) == 1
    w.source.locks.unsure.clear()
    with w.source.store.conn.transaction():
        w.source.store.drop_lock_moves(START + 5, START + 9)
    w.source.forget()
    chain = Locks(monkeypatch)
    chain.by = {B: {START + 3: 900, START + 5: 400}, C: {START + 5: 700}, X: {START + 5: 300}, TR.ck(404): {START + 3: 10, START + 9: 5}}
    monkeypatch.setattr(LM, "was_miner", lambda _link, _asks: {})
    assert not follow(w, chain)
    monkeypatch.setattr(LM, "was_miner", lambda _link, asks: dict.fromkeys(asks, False))
    assert follow(w, chain) and len(w.source.locks.unsure) == 1, "a read that failed says nothing"


def test_an_older_day_point_does_not_clear_what_a_later_hour_found(w, monkeypatch):
    chain = Locks(monkeypatch)
    monkeypatch.setattr(LM, "day_point", lambda b: b)
    lock_event(w, START + 3, 401, 900)
    chain.by = {B: {START + 3: 900, START + 4: 800, START + 12: 900}, C: {START + 4: 100}}
    permanent(w, 401)
    pay(w, 1, 401, 402, 9_200, START + 4)
    w.step(blocks=20, deep=True)
    assert follow(w, chain)
    locks, p = w.source.locks, w.source.points
    locks.compare([SID], START + 15, chain.doc(START + 15))
    assert locks.life(SID, START + 18).more == {B: 100 * RAO}
    locks.compare([SID], START + 10, chain.doc(START + 10))
    assert locks.life(SID, START + 18).more == {B: 100 * RAO} and max(p.locks_proven()) == START + 15


def test_the_hourly_run_has_a_time_limit_for_these_reads_too(h, monkeypatch):
    h.begin()
    goes(h, D + 40, 80_000, 30_000)
    h.emissions(D + 100)
    real, limits = h.source.locks.follow, []

    def out_of_time(sids, hi, ask, go_on=None, **k):
        limits.append(go_on is not None)
        return real(sids, hi, ask, lambda: False, **k)
    monkeypatch.setattr(h.source.locks, "follow", out_of_time)
    h.to(D + 303)
    h.step(blocks=2)
    assert limits and all(limits) and not [m for m in h.points.lock_moves(carried=True) if m.kind == MOVE]


def test_a_larger_lock_alone_is_no_new_lock(h):
    """the owner's lock grew by 30,000 and no event says how: no value, and never 80,000 new. The lock map of the hour finds it, also where no lock ever moved"""
    h.begin()
    h.relock(D + 40, 130_000)
    h.emissions(D + 100)
    got = h.hour(D + 300)
    for view in ("K30", "L30"):
        assert got[view][1].value is None and "30000.000 alpha larger than its events say" in got[view][1].why_null, got[view][1].why_null


def test_a_transfer_stored_undecoded_does_not_stop_the_hour(h, monkeypatch):
    h.begin()
    h.emissions(D + 100)
    real = h.source.store.named_rows
    odd = real([LM.S + "StakeLocked"], 0, D)[:1]

    def one_more(names, lo, hi, *a):
        return real(names, lo, hi, *a) + [replace(x, name=LM.S + "StakeTransferred", block=D + 50, raw="layout") for x in odd if LM.S + "StakeTransferred" in names and lo < D + 50 <= hi]
    monkeypatch.setattr(h.source.store, "named_rows", one_more)
    got = h.hour(D + 300)
    assert got["K30"][1].value is None and "cannot be read" in got["K30"][1].why_null, "no value, and the hour is done"


def test_who_got_a_lock_is_not_known_is_told_once(h):
    h.begin()
    h.source.locks.unsure += ["SN1: one", "SN2: two"]
    h.emissions(D + 100)
    h.hour(D + 300)
    h.svc.resources()
    assert h.source.locks.unsure == [] and [x.text for k, x in h.alerts.memory.all().items() if k.startswith("cut:lock:")] == ["SN1: one; SN2: two"]


def unseen(h, block):
    """a transfer that we do not know of: a wallet we do not know as a holder, or a release file that lacked it"""
    real = h.source.locks.sends
    h.source.locks.sends = lambda sids, lo, hi: [x for x in real(sids, lo, hi) if x.block != block]


def test_a_transfer_we_do_not_know_of_gives_no_value_and_never_a_wrong_one(h):
    """the owner's lock is smaller without an event and a stranger's is larger: that is no release of the owner, it is a move we did not see"""
    h.begin()
    goes(h, D + 40, 80_000, 30_000)
    h.emissions(D + 100)
    unseen(h, D + 40)
    got = h.hour(D + 300)
    assert {(m.kind, m.src, m.alpha // RAO) for m in h.points.lock_moves(D + 299, D + 300, 1)} >= {(LESS, A, 30_000), (MORE, C, 30_000)}
    for view in ("K30", "L30"):
        assert got[view][1].value is None and "without a known transfer" in got[view][1].why_null, got[view][1].why_null


def test_a_stored_day_with_the_wrong_kind_of_a_lock_after_a_key_swap_is_set_right(w):
    """SN66 and SN112, 30 Dec: the day said releasing, the row of the swap permanent"""
    p, at = w.source.points, START + 5
    name = f"lock_ev:{at}:1:mode:{C}"
    days = [DayPart(SID, START - 7200, START, {"a": 1}), DayPart(SID, START, START + 7200, {name: 0, f"lock_ev:{at}:0:swap:{B}:{C}": None, f"lock_ev:{at}:7:mode:{B}": 0})]
    p.add_day_parts(days)
    assert LM.right_modes(p) == []                                                   # without a row of the swap nothing is known better
    p.add_lock_moves([LockMove(at, 5, 1, SWAP, B, C, 900 * RAO, None), LockMove(at, 6, 2, SWAP, B, C, 900 * RAO, True), LockMove(START + 9, 1, 1, MOVE, B, C, 900 * RAO, True)])
    assert LM.right_modes(p) == []                                                   # the kind is not known; another subnet; a transfer
    p.add_lock_moves([LockMove(at, 8, 1, SWAP, B, C, 900 * RAO, True)])
    assert LM.right_modes(p) == [f"SN1 at {at}"] and LM.right_modes(p) == []
    got = p.day_parts(SID, 0, 2**31 - 1)
    assert got[0].parts == days[0].parts and got[1].parts == {**days[1].parts, name: 1}
