"""An owner change without a coldkey swap while the service runs (RULES 10.16, 10.17): one made-up SubnetOwnerChanged event, then the hour, the day and the score. Nothing of the release's files
names the former owner here: the stored events and our own rows have to tell it all."""
from __future__ import annotations

import threading

import pytest

from dtao_live import bootstrap as B, cycle as CY, reads, trail_file
from dtao_live.cut_days import DAY
from dtao_live.model import RAO, Cls
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, Duck, as_owner, connect
from dtao_live.tests.test_cut_hourly import HourWorld, sell
from dtao_live.tests.test_cut_live import SID, SM, D, W, link
from dtao_live.tests.test_service import acc, event, pay
from dtao_live.tests.test_trail_file import replay

FORMER, LINKED, NEW, FRIEND = 1001, 555, 4001, 777                # wallets by number: W is LINKED, controlled by the former owner
CHANGE = D + 5_000
KEYS = {n: TR.ck(n) for n in (FORMER, LINKED, NEW, FRIEND)}


class ChangeWorld(HourWorld):
    """subnet 1 belongs to FORMER before CHANGE and to NEW, with an owner hotkey of his own, from it on"""

    def __init__(self, conn, folder):
        super().__init__(conn, folder)
        node, table = self.state, self.state.table
        node.stake[NEW], node.stake[FRIEND] = {1: 1_000 * RAO}, {1: 0}
        self.was = node.owner[1], node.hot[1]
        self.sold = False

        one = threading.Lock()                                   # the readers ask from several threads

        def at(block):
            with one:
                now = node.owner[1], node.hot[1]
                if self.sold and block < CHANGE:
                    node.owner[1], node.hot[1] = self.was
                try:
                    return table(block)
                finally:
                    node.owner[1], node.hot[1] = now
        node.table = at

    def change(self):
        self.chain.events.setdefault(CHANGE, []).extend([
            {"extrinsic_idx": 1, "event": {"module_id": SM, "event_id": "SubnetOwnerChanged", "attributes": {"netuid": 1, "old_coldkey": acc(FORMER), "new_coldkey": acc(NEW)}}},
            event("SubnetOwnerHotkeySet", 1, acc(4101))])
        self.sold, self.state.owner[1], self.state.hot[1] = True, NEW, 4101


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    return ChangeWorld(connect(request.param), tmp_path)


def life(w):
    """before the change: FORMER locks 300 and sells 50 for 5, LINKED sells 20 for 2, FORMER sends 100 to FRIEND. After it: NEW locks 200 and sells 70 for 7, FORMER sells 40 for 4, LINKED 10 for 1
    and FRIEND the 100 for 10"""
    link(w)
    w.begin()
    for at in (D + 151, D + 4_051, D + 5_151):
        w.emissions(at)
    w.lock(D + 1_000, 300, 50_300)
    sell(w, D + 2_000, 5, 50)
    sell(w, D + 3_000, 2, 20, LINKED)
    pay(w, 1, FORMER, FRIEND, 100, D + 4_000)
    w.to(CHANGE - 10)
    w.change()
    w.state.locks.append((NEW, 1, 4101, 0, CHANGE))
    w.lock(D + 5_100, 200, 200, i=len(w.state.locks) - 1)
    sell(w, D + 5_200, 7, 70, NEW)
    sell(w, D + 5_300, 4, 40, FORMER)
    sell(w, D + 5_400, 1, 10, LINKED)
    sell(w, D + 5_500, 10, 100, FRIEND)


def flow(w, view):
    p = w.flow(view).parts
    return {k: round(p[k], 6) for k in ("own", "tao_sold_by_former_owner", "tao_sold_by_others", "tao")}


def test_the_links_the_flow_the_hour_and_the_day_after_an_owner_change(w):
    life(w)
    old = w.points.day_parts(SID, D - DAY, D)
    w.hour(D + 6_000)
    rows = {(m.coldkey, m.cls): (m.from_block, m.to_block) for m in w.points.members(SID)}
    assert rows[KEYS[FORMER], Cls.OWNER_KEY][1] == CHANGE == rows[KEYS[NEW], Cls.OWNER_KEY][0] == rows[W, Cls.CONTROLLED][1], rows

    def check():
        """by hand: NEW -7; the former owner -5 as the owner and -4 after it, with Tracing on his linked wallet -2 and -1 too; FRIEND -10"""
        assert flow(w, "K30") == {"own": -7, "tao_sold_by_former_owner": -9, "tao_sold_by_others": -10, "tao": -26}
        assert flow(w, "L30") == {"own": -7, "tao_sold_by_former_owner": -12, "tao_sold_by_others": -10, "tao": -29}
        for view in ("L30", "K30"):
            c = w.cut(view)
            assert c.why_null is None and round(c.parts["new_locks"]) == 500, (view, c.why_null, c.parts)          # 300 of the former owner before, 200 of the new one after
            assert {r["coldkey"]: (r["group"], round(r["new_locks"])) for r in c.rows if r.get("new_locks")} == {KEYS[FORMER]: ("former_owner", 300), KEYS[NEW]: ("owner_key", 200)}
    check()
    w.hour(D + DAY - 300)
    check()
    w.to(D + DAY + 6, deep=True)
    w.step(blocks=2)
    assert w.points.cut_cursor() == D + DAY, w.svc.checks.note
    check()
    day = next(d for d in w.points.day_parts(SID, D, D + DAY) if d.from_block == D and d.to_block == D + DAY)
    assert all(day.parts.get(f"covers:{KEYS[x]}") for x in (FORMER, LINKED, NEW)), "the day names the wallets of both owners"
    now = {d.from_block: d.parts for d in w.points.day_parts(SID, D - DAY, D)}
    assert old and all(now[d.from_block].items() >= d.parts.items() and f"covers:{KEYS[NEW]}" not in now[d.from_block] for d in old), "a day that was over before the change stays the former owner's"
    w.source.forget()                                                                            # as after a restart: nothing of it is only in memory
    w.step(blocks=2)
    check()
    b = w.source.bundle(SID, w.svc.outcome.block, days=True)
    assert list(b.changes) == [CHANGE]
    doc = trail_file.build(b, lambda _at: None, b.record(trail_file.walk))
    assert replay(doc) == []
    rows = {doc["accounts"][x[0]]: dict(zip(doc["views"]["on"]["wallets"]["fields"], x, strict=True)) for x in doc["views"]["on"]["wallets"]["rows"]}
    assert [(rows[KEYS[n]]["role"], rows[KEYS[n]]["sold"] / RAO, rows[KEYS[n]]["sold_as_owner"] / RAO) for n in (FORMER, LINKED, FRIEND)] == [("former_owner", 40, 50), ("former_owner", 10, 20), ("other", 100, 0)]


def test_an_installation_after_the_change_finds_what_a_service_running_then_has(w, monkeypatch):
    """the first search from an empty list, made after the change: with a search as of the block before it, the links, the wallets of the old days and the sales are those of the service that was there"""
    monkeypatch.setattr(CY, "was_used", lambda _link, wallets: dict.fromkeys(wallets, False))
    w.begin()
    for at in (D + 151, D + 4_051, D + 5_151):
        w.emissions(at)
    w.chain.events.setdefault(D + 100, []).append({"extrinsic_idx": 1, "event": {"module_id": "Balances", "event_id": "Transfer", "attributes": {"from": acc(FORMER), "to": acc(LINKED), "amount": RAO}}})
    pay(w, 1, FORMER, LINKED, 100, D + 200)
    sell(w, D + 3_000, 2, 20, LINKED)
    w.to(CHANGE - 10)
    w.change()
    sell(w, D + 5_300, 4, 40, FORMER)
    sell(w, D + 5_400, 1, 10, LINKED)
    w.hour(D + 6_000)

    def seen():
        block = w.svc.outcome.block
        return ({(m.coldkey, m.cls, m.from_block, m.to_block, m.sign if m.cls is Cls.CONTROLLED else "") for m in w.points.members(SID)}, [flow(w, v) for v in ("L30", "K30", "L180", "K180")], w.svc.hourly._before([SID], block), w.cut("L30").value)
    was = seen()
    assert (KEYS[LINKED], Cls.CONTROLLED, D + 200, CHANGE, "first_tao") in was[0] and was[1][:2] == [
        {"own": 0, "tao_sold_by_former_owner": -7, "tao_sold_by_others": 0, "tao": -7}, {"own": 0, "tao_sold_by_former_owner": -4, "tao_sold_by_others": -3, "tao": -7}]
    at, link_ = w.svc.outcome.block, w.nodes.active.link()

    def read(block):
        pin = reads.pin_older(link_, block)
        return pin, {n: x for n, x in reads.read_subnets(reads.PinnedReader(link_, pin), {}).items() if n}

    def empty():
        with as_owner(w.points.conn) as conn:
            guards = () if isinstance(conn, Duck) else ("DISABLE", "ENABLE")                      # the database lets nobody delete these rows; an empty table is what this test is about
            for on in guards[:1]:
                conn.execute(f"ALTER TABLE member {on} TRIGGER USER")
            conn.execute("DELETE FROM member")
            for on in guards[1:]:
                conn.execute(f"ALTER TABLE member {on} TRIGGER USER")
            conn.execute("DELETE FROM sync_cursor WHERE name = 'detect'")
        w.source.forget()
        w.svc.cycle = w.cycle()
        return read(at)
    pin, now = empty()
    w.points.seed_members([], at)
    B.settle(w.svc.cycle, pin, now, now)
    assert not {m.coldkey for m in w.points.members(SID)} & {KEYS[LINKED], KEYS[FORMER]}, "the search from today alone: the former owner and his wallets are not there"
    pin, now = empty()
    B.former_owners(w.svc.cycle, pin, now, now, read)
    B.settle(w.svc.cycle, pin, now, now)
    w.source.forget()
    w.step(blocks=2)
    assert seen() == was
    searched = []
    monkeypatch.setattr(B, "settle", lambda *a: searched.append(a))
    B.former_owners(w.svc.cycle, pin, now, now, read)
    assert searched == [], "after a stop behind it, it is not made again"
