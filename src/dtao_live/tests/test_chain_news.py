"""A new chain version, events nobody knows, blocks nobody can read: the scores go on by the present rules and the operator is told once."""
# ruff: noqa: F811
from __future__ import annotations

import pytest

from dtao_live import alert_texts, publish
from dtao_live import chain_news as CN
from dtao_live import events_check as EC
from dtao_live import follower as F
from dtao_live.db.codec import encode
from dtao_live.model import SubnetId
from dtao_live.states import FAILED, OK
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import as_owner
from dtao_live.tests.test_events_check import two  # noqa: F401 - a fixture
from dtao_live.tests.test_service import REG, w  # noqa: F401 - a fixture


def sent(name, args, xt=1, pallet="SubtensorModule"):
    return {"extrinsic_idx": xt, "event": {"module_id": pallet, "event_id": name, "attributes": args}}


def live_goes_on(w):
    """new scores of the newest block, no hold, no subnet out"""
    assert w.live()["block"] == w.chain.head == w.svc.outcome.block and publish.scored(w.live()) and "hold" not in w.live()
    assert w.source.points.open_holds() == {} and w.states.not_ok() == {} and w.svc.outcome.withheld == {}


def test_a_chain_upgrade_stops_nothing_and_is_told_once(w):
    w.step(deep=True)
    at = w.chain.head + 5
    w.chain.specs[at] = 601
    w.step()
    live_goes_on(w)
    assert w.sent == []                                                             # after the scores, and never from inside the transaction
    for _ in range(5):
        w.svc.care()
        w.step()
    live_goes_on(w)
    text, = w.sent
    assert text.startswith(f"🔴 {alert_texts.NAME}: The chain has a new version") and f"Chain version 600 -> 601 from block {at:,} on." in text
    assert "The scores go on by the present rules." in text and alert_texts.LOOK in text and w.chat.loud == [False]


@pytest.mark.parametrize("args", [[1, 2], {"tao": 5, "a": {"netuid": 1}, "b": {"netuid": 2}, "c": {"netuid": 3}, "d": {"netuid": 4}}, {"netuid": 3, "amount": 5}, {"coldkey": TR.ck(5)}])
def test_an_unknown_event_stops_nothing_and_is_told_once_per_kind(w, args):
    w.step(deep=True)
    for _ in range(6):
        w.chain.events[w.chain.head + 2] = [sent("StakeTurnedAround", args)]
        w.step()
        w.svc.care()
        live_goes_on(w)
    text, = w.sent
    assert "The chain sends something new" in text and "New event SubtensorModule.StakeTurnedAround from block" in text
    w.chain.events[w.chain.head + 2] = [sent("StakeMelted", {"netuid": n, "amount": 5}, n) for n in range(1, 7)]
    w.step()
    w.svc.care()
    live_goes_on(w)
    assert len(w.sent) == 2 and "StakeMelted" in w.sent[1] and "(SN1, SN2, SN3, SN4, SN5, SN6)" in w.sent[1] and "StakeTurnedAround" not in w.sent[1]


def test_a_mere_figure_is_not_told(w):
    w.step(deep=True)
    for name, args in (("StakerYieldSample", {"netuid": 1, "paid": 5, "stake": 7, "instant_bps": 1, "ema_bps": 2}), ("StakeTempoSet", [1, 5]), ("CounterSample", {"netuid": 1, "bps": 5}),
                       ("GammaTransferred", {"netuid": 1, "origin_coldkey": TR.ck(5), "amount": 5})):
        w.chain.events[w.chain.head + 2] = [sent(name, args)]
        w.step()
        w.svc.care()
    live_goes_on(w)
    assert w.sent == []


def test_a_known_event_in_a_new_form_is_kept_for_a_repair_and_counts_nowhere(w):
    """wallets of every subnet, the pools and the day points read around it; the checksum of the block and `repair` still see it"""
    w.step(deep=True)
    at = w.chain.head + 2
    w.chain.events[at] = [sent("StakeAdded", {"netuid": 1, "who": TR.ck(1001), "tao": 5}), sent("StakeRemoved", [TR.ck(1002)], 2), sent("StakeLocked", {"x": 1}, 3)]
    w.step()
    w.svc.care()
    live_goes_on(w)
    store = w.source.store
    assert len(store.undecoded(at, at)) == 3 and not store.damaged(at, at)
    assert store.subnet_rows(1, at - 1, at) == [] and store.named_rows(["SubtensorModule.StakeLocked"], at - 1, at) == []
    assert "New form of the event SubtensorModule.StakeAdded" in w.sent[0] and "can be wrong until an update" in w.sent[0] and len(w.sent) == 1


def test_an_event_with_more_fields_than_we_know_is_read_by_the_old_rules(w):
    """what the next chain version most likely does; a transfer that was lost would turn its two legs into a sale and a purchase"""
    w.step(deep=True)
    at = w.chain.head + 2
    a, b, hk = (TR.ck(n) for n in (1001, 77, 2001))
    old = [sent("StakeRemoved", [a, hk, 5, 50, 1, 0]), sent("StakeAdded", [b, hk, 5, 50, 1, 0]), sent("StakeTransferred", [a, b, hk, 1, 1, 5])]
    for n, more in ((at, []), (at + 1, [7])):
        w.chain.events[n] = [{**e, "event": {**e["event"], "attributes": e["event"]["attributes"] + more}} for e in old]
    w.chain.events[at + 2] = [sent("GammaMinted", {"netuid": 1, "coldkey": a, "hotkey": hk, "tao": 5, "alpha": 6, "value": 7, "gamma": 8, "reason": "x"})]
    w.step()
    w.svc.care()
    live_goes_on(w)
    store = w.source.store
    one, two = (sorted(r.content() for r in store.rows(n, n) if r.name != F.NEW_FORM) for n in (at, at + 1))
    assert one == two and len(one) == 3 and all(r.raw is None for r in store.rows(at, at))
    assert {r.name for r in store.undecoded(at, at + 2)} == {F.NEW_FORM} and not store.damaged(at, at + 2)
    assert store.named_rows(["SubtensorModule.GammaMinted"], at, at + 2)[0].raw is None
    moves = [[(m.kind, m.alpha) for m in w.source.moves(SubnetId(1, REG), [a, b], n - 1, n)] for n in (at, at + 1)]
    assert moves[0] == moves[1] and len(moves[0]) == 2
    text, = w.sent
    assert "New form of the event SubtensorModule.StakeTransferred" in text and "can be wrong until an update" in text


def test_a_database_that_is_slow_or_a_fault_of_our_own_ends_nothing(w, monkeypatch):
    w.step(deep=True)
    monkeypatch.setattr(w.source.store, "undecoded", lambda *_a: 1 // 0)
    w.step()
    w.svc.care()
    live_goes_on(w)


def test_a_message_that_did_not_arrive_is_sent_later_and_a_restart_repeats_none(w):
    w.step(deep=True)
    w.chat.down = True
    w.chain.specs[w.chain.head + 5] = 601
    w.step()
    w.svc.care()
    live_goes_on(w)
    assert w.sent == []
    w.chat.down = False
    w.step(seconds=300)
    w.svc.care()
    assert len(w.sent) == 1
    w.svc.news = CN.ChainNews(w.source, w.nodes, w.svc.news.send, w.svc.news.tag, clock=lambda: w.now)
    w.svc.news.start()
    w.step()
    w.svc.care()
    assert len(w.sent) == 1


@pytest.mark.parametrize("held", [("upgrade",), ("unknown", "audit"), ("upgrade", "unknown")])
def test_an_update_over_an_open_hold_ends_it_and_says_so_in_the_new_words(w, held):
    """0.2.11 left the host with this hold; nobody types anything"""
    points = w.source.points
    with as_owner(points.conn) as conn:
        conn.execute("DELETE FROM sync_cursor WHERE name = 'news'")
    w.step(deep=True)
    at = w.chain.head + 5
    w.chain.specs[at] = 601
    w.chain.events[at + 1] = [sent("StakeMelted", {"netuid": 3, "amount": 5})]
    w.step()
    for kind in held:
        points.hold(kind, "of the release before", at if kind == "upgrade" else at + 1)
    w.states.problem(SubnetId(4, REG), "layout", "SubtensorModule.StakeMelted at 5-1: unknown event", quiet=True)
    assert w.states.of(SubnetId(4, REG)).status == FAILED
    w.svc.run(lambda _s: setattr(w.svc, "stopping", True))
    assert points.open_holds() == {} and w.states.of(SubnetId(4, REG)).status != FAILED
    w.svc.stopping = False
    w.step()
    live_goes_on(w)
    assert w.states.of(SubnetId(4, REG)).status == OK
    news = [t for t in w.sent if "The scores go on by the present rules" in t]
    assert len(news) == 1 and "StakeMelted" in news[0] and ("600 -> 601" in news[0]) == ("upgrade" in held)


# ---- the first blocks of a new version at a second node
@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(CN, "COMPARE", 60)
    monkeypatch.setattr(CN, "CHUNK", 20)


def left(w):
    return w.source.points.mark(CN.LAST)[0] - w.source.points.mark(CN.NEXT)[0] + 1


def rounds(w, n, blocks=20):
    for _ in range(n):
        w.step(blocks=blocks)
        w.svc.care()


def test_the_first_blocks_are_compared_a_few_in_a_round_while_the_scores_go_on(two, small):
    w = two
    w.step(deep=True)
    w.chain.specs[w.chain.head + 5] = 601
    rounds(w, 2)
    assert left(w) == 40
    w.svc.news = CN.ChainNews(w.source, w.nodes, w.svc.news.send, w.svc.news.tag, decode=w.svc.news.decode, clock=lambda: w.now)          # a restart in between
    w.svc.news.start()
    rounds(w, 3)
    live_goes_on(w)
    assert left(w) == 0 and len(w.sent) == 1


def test_a_second_upgrade_meanwhile_is_compared_as_well(two, small):
    w = two
    w.step(deep=True)
    first, last = w.chain.head + 5, w.chain.head + 35
    w.chain.specs = {first: 601, last: 602}
    rounds(w, 2)
    assert w.source.points.mark(CN.LAST)[0] == last + 59 and w.source.points.mark(CN.NEXT)[0] == first + 20
    rounds(w, 5)
    live_goes_on(w)
    assert left(w) == 0 and len(w.sent) == 2


def test_blocks_the_second_node_has_no_longer_are_given_up_after_a_day(two, small, caplog):
    w = two
    w.step(deep=True)
    w.chain.specs[w.chain.head + 5] = 601
    w.second.down = True
    rounds(w, 2)
    w.source.points.set_mark(CN.LAST, w.chain.head - CN.GIVE_UP - 100, EC.fingerprint())
    w.source.points.set_mark(CN.NEXT, w.chain.head - CN.GIVE_UP - 130, EC.fingerprint())
    w.now += 700
    w.svc.care()
    assert left(w) == 0 and "never compared with a second node" in caplog.text


def test_a_block_that_differs_is_read_again_and_a_node_that_is_down_stops_nothing(two, small):
    w = two
    w.step(deep=True)
    at = w.chain.head + 5
    w.chain.specs[at] = 601
    w.second.down = True
    rounds(w, 3)
    live_goes_on(w)
    assert left(w) == 60 and w.svc.news.later > w.now
    w.second.down = False
    w.now += 700
    store = w.source.store
    wrong = encode(at + 3, 7, {"name": "SubtensorModule.GammaMinted", "args": {"netuid": 1, "amount": 5}, "extrinsicIndex": 1})
    head = store.heads(at + 3, at + 3)[at + 3]
    with as_owner(store.conn) as conn:                                              # what a node sent wrongly, with a checksum that fits it
        conn.execute("UPDATE block SET digest = %s WHERE number = %s", (EC.codec.digest([wrong]), at + 3))
    store.copy_rows([wrong])
    rounds(w, 8)
    live_goes_on(w)
    assert left(w) == 0 and store.heads(at + 3, at + 3)[at + 3].digest == head.digest and not store.damaged(at + 3, at + 3)


# ---- SQD
def test_a_difference_with_sqd_is_told_in_the_summary_and_stops_nothing(w, monkeypatch):
    w.svc.sqd = EC.SqdOnce(w.source, "https://sqd.example", post=lambda *_a: b"", clock=lambda: w.now)
    w.step(deep=True)
    monkeypatch.setattr(EC.SqdOnce, "wrong", lambda _s, spec: f"block 7: the stored events are not those of SQD ({spec})")
    w.svc.care()
    a = w.svc.audit()
    w.step(seconds=700)
    live_goes_on(w)
    assert a.ok and "not those of SQD" in a.not_done["sqd"] and "block 7" in w.alerts.memory.all()["sqd"].text and w.sent == []
