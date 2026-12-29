"""Nothing ends or loops the service: a part that fails is left out for a while and told, everything else goes on"""
from __future__ import annotations

import dataclasses
from types import SimpleNamespace as NS

import pytest

from dtao_live import follower as F
from dtao_live.detect import is_open
from dtao_live.db.codec import pubkey
from dtao_live.model import RAO, Cls, DayPart, SubnetId
from dtao_live.nodes import Stop
from dtao_live.reads import ReadError
from dtao_live.states import FAILED, REPAIRING, Status
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.fakechain import stake
from dtao_live.tests.pgtest import BOTH, as_owner, connect
from dtao_live.tests.test_service import REG, World, pay

SID = SubnetId(2, REG)


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    world = World(connect(request.param), tmp_path)
    world.svc.strict = False
    return world


def fail(*_a, **_k):
    raise ValueError("a thing nobody expected")


def test_a_part_that_fails_leaves_the_others_and_is_told_when_it_stays(w, monkeypatch):
    assert w.step(deep=True)
    n, ticks = [0], []

    def broken():
        n[0] += 1
        fail()
    monkeypatch.setattr(w.svc, "older_payouts", broken)
    monkeypatch.setattr(w.svc, "resources", lambda: ticks.append(1))
    w.svc.care()
    w.svc.care()
    assert n == [1] and len(ticks) == 2, "it rests, the parts behind it run"
    for _ in range(3):
        w.now += 400
        w.svc.care()
    assert n[0] >= 3 and "old payouts: ValueError: a thing nobody expected" in w.alerts.open()["error"].text
    monkeypatch.setattr(w.svc, "older_payouts", lambda: None)
    w.now += 3601
    w.svc.care()
    assert "error" not in w.alerts.open() and w.svc.broken == {}


def test_scores_go_up_although_everything_beside_them_fails(w, monkeypatch):
    for name in ("estimates", "cut_checks", "links", "no_new_score", "measure", "finish_parts"):
        monkeypatch.setattr(w.svc, name, fail)
    assert w.step(deep=True) and w.live()["block"] == w.chain.head
    assert w.step() and w.live()["block"] == w.chain.head


def test_a_pass_that_fails_is_tried_again_and_ends_nothing(w, monkeypatch):
    real, svc = w.svc.cycle.run, w.svc
    monkeypatch.setattr(svc.cycle, "run", fail)
    rounds = [0]

    def sleep(_s):
        rounds[0] += 1
        w.now += 120
        w.chain.head += 10
        if rounds[0] == 6:
            monkeypatch.setattr(svc.cycle, "run", real)
        svc.stopping = rounds[0] >= 14
    svc.run(sleep)
    assert rounds[0] == 14 and w.live()["block"] > w.start + 60 and svc.broken == {}


@pytest.mark.parametrize("what", [Stop("only 3 GB free"), MemoryError()])
def test_what_makes_any_work_senseless_still_ends_it(w, monkeypatch, what):
    def ends():
        raise what
    monkeypatch.setattr(w.svc, "clean", ends)
    with pytest.raises(type(what)):
        w.svc.care()


def test_a_lost_database_ends_it_so_that_systemd_starts_it_anew(w, monkeypatch):
    monkeypatch.setattr(w.svc, "clean", fail)
    monkeypatch.setattr(w.source.store, "conn", NS(closed=True))
    with pytest.raises(ValueError):
        w.svc.part("clean-up", w.svc.clean)


# ---------------------------------------------------------------- holds, failed subnets
def test_a_hold_typed_by_a_person_ends_after_a_day(w):
    assert w.step(deep=True)
    w.source.points.hold("operator", "looking at something", w.chain.head)
    w.svc.holds()
    assert "hold:operator" in w.alerts.open()
    with as_owner(w.source.store.conn) as conn:
        conn.execute("UPDATE hold SET opened_at = opened_at - interval '23 hours'")
    w.svc.holds()
    assert w.source.points.open_holds().keys() == {"operator"}
    with as_owner(w.source.store.conn) as conn:
        conn.execute("UPDATE hold SET opened_at = opened_at - interval '2 hours'")
    w.svc.holds()
    assert w.source.points.open_holds() == {} and "hold:operator" not in w.alerts.open()
    assert any(t.startswith("hold:ended") and "24 hours" in t for t in w.said)


def test_a_failed_subnet_gets_three_new_attempts_every_day(w):
    assert w.step(deep=True)
    w.states.table.put(Status(SID, FAILED, "scorer", "x", 3, 1, 2, None), "of an older release: due at once")
    w.svc.repair_one()
    assert w.states.of(SID).status == REPAIRING and w.states.of(SID).attempts == 0
    for _ in range(5):                                            # it fails again and again
        w.states.problem(SID, "scorer", "x")
        w.now += 1000
        w.svc.repair_one()
    assert w.states.of(SID).status == FAILED
    w.now += 23 * 3600 - 5000
    w.svc.repair_one()
    assert w.states.of(SID).status == FAILED
    w.now += 6 * 3600
    w.svc.repair_one()
    assert w.states.of(SID).status == REPAIRING
    assert w.step() and w.states.not_ok() == {} and "subnet:2" not in w.alerts.open()


# ---------------------------------------------------------------- blocks that are missing or not decoded
def test_missing_blocks_are_asked_for_every_hour_until_a_node_has_them(w):
    assert w.step(deep=True)
    at = w.chain.head - 4
    with as_owner(w.source.store.conn) as conn:
        for t, c in (("stake_leg", "block"), ("tao_transfer", "block"), ("chain_event", "block"), ("block", "number")):
            conn.execute(f"DELETE FROM {t} WHERE {c} = {at}")
    w.node.no_state.add(at)
    w.svc.follower.start()
    w.svc.holes_at = 0.0
    assert w.svc.follower.holes == [at] and w.step(), "the scores go on"
    w.svc.fill_holes()
    w.node.no_state.clear()
    w.svc.fill_holes()
    assert w.svc.follower.holes == [at] and "events:hole" in w.alerts.open()
    w.now += 3601
    w.svc.fill_holes()
    assert w.svc.follower.holes == [] and w.source.store.first_gap(w.chain.head) is None and "events:hole" not in w.alerts.open()


def test_blocks_with_a_mark_are_read_again_and_told_until_then(w):
    assert w.step(deep=True)
    n, store = w.chain.head - 2, w.source.store
    b, _why = F.unread_block(w.node, n, lambda *_a: "no")
    store.replace_range(n, n, [b], reason="test", source_b=None)
    real = w.svc.follower.decode
    w.svc.follower.decode = lambda *_a: fail()
    w.svc.read_unread()
    assert store.blocks_with(F.UNREAD) == [n] and "1 blocks came from the nodes" in w.alerts.open()["events:unread"].text
    assert w.step() and w.svc.audit().ok, "a mark is no difference: the audit passes and nothing is held"
    w.svc.follower.decode = real
    w.svc.read_unread()
    assert store.blocks_with(F.UNREAD) == [n], "not before ten minutes are over"
    w.now += 601
    w.svc.read_unread()
    assert store.blocks_with(F.UNREAD) == [] and "events:unread" not in w.alerts.open() and store.damaged(n, n) == []


def test_a_step_of_the_start_that_fails_is_told_and_made_again(w):
    done, broken = [], [True]

    def step():
        if broken[0]:
            fail()
        done.append(1)
    w.svc.at_start("pools of the release", step)
    w.svc.at_start("others", lambda: done.append(2))
    w.svc.care()
    assert "pools of the release: ValueError" in w.alerts.open()["error"].text and done == [2], "at once: nothing else would ever do it"
    broken[0] = False
    w.now += 3601
    w.svc.care()
    w.svc.care()
    assert done == [2, 1] and w.svc.starts == {} and "error" not in w.alerts.open()


def test_a_missing_secret_of_the_sign_of_life_ends_nothing(w):
    w.svc.settings = dataclasses.replace(w.svc.settings, deadman_url_file="not_there")
    assert w.step(deep=True) and w.step() and "sign of life" in w.svc.broken


def test_a_start_with_a_hole_goes_on_scoring(w):
    """the row of a block is lost, its events are still there"""
    at = w.chain.head + 6
    w.chain.events[at] = [stake(1, 9)]
    assert w.step(deep=True)
    with as_owner(w.source.store.conn) as conn:
        conn.execute(f"DELETE FROM block WHERE number = {at}")
    rounds = [0]

    def sleep(_s):
        rounds[0] += 1
        w.now += 120
        w.chain.head += 10
        w.svc.stopping = rounds[0] >= 4
    w.svc.run(sleep)
    assert w.live()["block"] >= w.chain.head - 10 and w.source.store.first_gap(w.chain.head) is None and w.svc.broken == {}


def test_what_was_made_from_wrong_blocks_is_made_again(w):
    """M5: the wallet search goes back in front of them, and a finished day that holds one gets a mark for the daily check"""
    from dtao_live.db.store import EVENTS_AGAIN
    assert w.step(deep=True)
    p, store, n = w.source.points, w.source.store, w.chain.head - 3
    p.add_day_parts([DayPart(SID, n - 7200, n - 1, {"mined": 1}), DayPart(SID, n - 1, n + 7199, {"mined": 2}), DayPart(SID, n + 7199, n + 14399, {"mined": 3})])
    at = p.detect_cursor()
    same = w.node.chain.records(n)
    assert F.repair_range(store, w.nodes, n, n, "test", decode=w.svc.follower.decode) in ("same", "no agreement") and p.detect_cursor() == at
    b = F.fetch_block(w.node, n, w.svc.follower.decode)
    store.replace_range(n, n, [b], reason="nothing new", source_b=None)
    assert p.detect_cursor() == at and not any(EVENTS_AGAIN in d.parts for d in p.day_parts(SID, 0, n + 20_000))
    w.chain.events[n] = [*same[1:], stake(1, 9, n=2)]
    store.replace_range(n, n, [F.fetch_block(w.node, n, w.svc.follower.decode)], reason="other events", source_b=None)
    assert p.detect_cursor() == n - 1 and [EVENTS_AGAIN in d.parts for d in p.day_parts(SID, 0, n + 20_000)] == [False, True, False]
    assert w.step() and p.detect_cursor() == w.chain.head


def test_a_marked_block_is_told_in_the_same_round_and_reading_it_again_says_nothing_about_the_node(w):
    assert w.step(deep=True)
    w.svc.unread_at = w.now + 600
    n = w.chain.head + 1
    w.svc.follower._marked = w.svc.follower.spec, n - 1
    w.svc.follower.why_undecoded = lambda _l, _h, _s, raw, _c: "no" if int.from_bytes(raw[1:5], "little") == n else None
    real = w.svc.follower.decode

    def broken(link, h, spec, raw):
        if int.from_bytes(raw[1:5], "little") == n:
            raise ReadError("cannot decode")
        return real(link, h, spec, raw)
    w.svc.follower.decode = w.svc.follower.fetch.decode = broken
    for _ in range(4):
        w.step(blocks=1)
    assert w.source.store.blocks_with(F.UNREAD) == [n]
    w.node.fails = 0
    w.svc.care()
    assert "events:unread" in w.alerts.open() and w.node.fails == 0


def test_why_a_block_cannot_be_decoded(monkeypatch):
    raw = bytes([2 << 2]) + b"\1\2"

    def link(version=5, decoded=(1, 2), error=None):
        def decode(_kind, _data):
            if error:
                raise error
            return list(decoded)
        entry = NS(get_value_type_string=lambda: "T")
        meta = NS(get_metadata_pallet=lambda _p: NS(get_storage_function=lambda _s: entry))
        sub = NS(init_runtime=lambda block_hash: NS(runtime_version=version, metadata=meta), decode_scale=decode)

        def do(_what, fn):
            try:
                return fn(sub)
            except Exception as e:
                raise ReadError(str(e)) from e
        return NS(do=do)
    monkeypatch.setattr(F, "plain", lambda x: x)
    assert F.why_undecoded(link(), "0x", 5, raw, 2) is None
    assert F.why_undecoded(link(decoded=(1,)), "0x", 5, raw, 2) == "1 events decoded, the chain counts 2"
    assert "nobody" in F.why_undecoded(link(error=ValueError("a type nobody knows")), "0x", 5, raw, 2)

    def no_metadata(answer, version=5):
        """the library cannot read the metadata; what does the node itself say?"""
        def broken(block_hash):
            raise ValueError("a form of metadata nobody knows")
        rpc = {"state_getMetadata": answer, "state_getRuntimeVersion": {"specVersion": version}}
        sub = NS(init_runtime=broken, rpc_request=lambda m, _p: {"result": rpc[m]})

        def do(_what, fn):
            try:
                return fn(sub)
            except Exception as e:
                raise ReadError(str(e)) from e
        return NS(do=do)
    assert "metadata cannot be read" in F.why_undecoded(no_metadata("0x" + "ab" * 9000), "0x", 5, raw, 2)
    for bad in (link(version=4), link(error=ConnectionError("gone")), no_metadata("0x"), no_metadata("0x" + "ab" * 9000, version=4)):
        with pytest.raises(ReadError):
            F.why_undecoded(bad, "0x", 5, raw, 2)


# ---------------------------------------------------------------- after a repair
def test_a_link_whose_payment_was_never_there_ends(w, monkeypatch):
    """the wallet stayed "paid", because the search only looks at wallets that an event names"""
    from dtao_live.db.store import EVENTS_AGAIN
    assert w.step(deep=True)
    n, p, store = w.chain.head + 3, w.source.points, w.source.store
    pay(w, 1, 1001, 555, 20_000, n)
    pay(w, 2, 1002, 444, 20_000, n)
    assert w.step()
    paid = lambda netuid: {m.coldkey for m in p.members(SubnetId(netuid, REG)) if m.cls is Cls.PAID and is_open(m)}  # noqa: E731
    assert paid(1) == {TR.ck(555)} and paid(2) == {TR.ck(444)} and p.links_again() == {}
    p.add_day_parts([DayPart(SubnetId(s, REG), n - 100, n + 100, {"mined": 1}) for s in (1, 2, 3)])
    w.chain.events[n] = w.chain.events[n][3:]                                       # the right block has only the payment on SN2
    w.state.stake[1001][1] += 20_000 * RAO
    w.state.stake[555][1] -= 20_000 * RAO
    store.replace_range(n, n, [F.fetch_block(w.node, n, w.svc.follower.decode)], reason="test", source_b=None)
    w.source.forget()
    assert [EVENTS_AGAIN in p.day_parts(SubnetId(s, REG), 0, n + 200)[0].parts for s in (1, 2, 3)] == [True, True, False], "SN2's events have other places in the block"
    assert p.links_again() == {1: n - 1, 2: n - 1}
    real = w.svc.cycle._live
    monkeypatch.setattr(w.svc.cycle, "_live", lambda sub, *a: fail() if sub.sid.netuid == 1 else real(sub, *a))
    w.step()
    assert p.links_again() == {1: n - 1} and paid(1) == {TR.ck(555)}, "what failed is not forgotten"
    monkeypatch.setattr(w.svc.cycle, "_live", real)
    w.now += 700
    w.svc.repair_one()
    assert w.step() and p.links_again() == {} and paid(1) == set() and paid(2) == {TR.ck(444)}
    assert w.step() and paid(1) == set() and w.states.not_ok() == {}


def test_only_the_subnets_of_the_events_that_differ_are_worked_out_again(w):
    from dtao_live.db.codec import Row
    assert w.step(deep=True)
    of, a, b = w.source.store._subnets_of, pubkey(TR.ck(1002)), pubkey(TR.ck(999))
    w.source.points.add_day_parts([DayPart(SubnetId(s, REG), 1, 2, {"mined": 1}) for s in (1, 2, 3)])
    s = "SubtensorModule."
    assert of([Row(5, 1, 0, s + "StakeRemoved", ck=b, netuid=3)]) == ({3}, {3})
    assert of([Row(5, 1, 0, s + "IncentiveAlphaEmittedToMiners", netuid=4096 + 3)]) == ({3}, {3})
    assert of([Row(5, 1, 0, s + "StakeTransferred", ck=b, ck2=b, netuid=3, netuid2=1)]) == ({1, 3}, {1, 3})
    assert of([Row(5, 1, 0, "Balances.Transfer", ck=a, ck2=b)]) == ({2}, set()), "a TAO payment of SN2's owner makes links, no day"
    assert of([Row(5, 1, 0, "Balances.Transfer", ck=b, ck2=b)]) == (set(), set())
    assert of([Row(5, 1, 0, s + "HotkeySwapped", ck=a)]) == ({2}, {2})
    assert of([Row(5, 1, None, s + "BasketRedeemed", ck=b)]) == (set(), {1, 2, 3}), "root sells of every subnet"
    assert of([Row(5, 1, None, s + "BasketDeposited")]) == of([Row(5, 1, None, F.UNREAD)]) == (set(), set())


def test_a_block_nobody_has_does_not_hold_up_the_other_missing_ones(w):
    assert w.step(blocks=30, deep=True)
    n = w.chain.head - 20
    with as_owner(w.source.store.conn) as conn:
        for t, c in (("stake_leg", "block"), ("tao_transfer", "block"), ("chain_event", "block"), ("block", "number")):
            conn.execute(f"DELETE FROM {t} WHERE {c} IN ({n}, {n + 5}, {n + 9})")
    w.node.no_state.add(n)
    w.svc.follower.start()
    forgot, real = [], w.source.forget
    w.source.forget = lambda: forgot.append(1) or real()
    w.svc.fill_holes()
    assert forgot == [1], "two of three came: what was worked out without them is not kept until the last one comes"
    assert w.source.store.gaps(w.chain.head) == w.svc.follower.holes == [n] and w.svc.holes_at == w.now + 3600
    assert w.alerts.open()["events:hole"].text.startswith(f"1 blocks from {n} on")
    w.node.no_state.clear()
    w.svc.fill_holes()
    assert w.svc.follower.holes == [n], "an hour later"
    w.now += 3601
    w.svc.fill_holes()
    assert w.source.store.gaps(w.chain.head) == [] and "events:hole" not in w.alerts.open()


def test_marked_blocks_are_not_read_again_with_every_new_one(w, monkeypatch):
    assert w.step(deep=True)
    first, asked, real, again = w.chain.head + 1, [], w.svc.follower.decode, F.repair_range
    monkeypatch.setattr("dtao_live.service.repair_range", lambda *a, **k: asked.append(a[2]) or again(*a, **k))

    def broken(link, h, spec, raw):
        if int.from_bytes(raw[1:5], "little") >= first:
            raise ReadError("cannot decode")
        return real(link, h, spec, raw)
    w.svc.follower.decode = w.svc.follower.fetch.decode = broken
    w.svc.follower.why_undecoded = lambda *_a: "no"
    w.svc.follower._marked = w.svc.follower.spec, first - 1
    for _ in range(10):                                                                             # ten minutes
        w.step(blocks=5, seconds=60)
        w.svc.care()
    assert "events:unread" in w.alerts.open() and len(w.source.store.blocks_with(F.UNREAD)) > 10
    assert max(asked.count(x) for x in set(asked)) <= 2
