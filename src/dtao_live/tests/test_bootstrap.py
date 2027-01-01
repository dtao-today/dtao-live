"""bootstrap.py: the chain reads against answers the public archive gave (recorded), and all steps after the events on a small chain in memory"""
from __future__ import annotations

import csv
import gzip
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dtao_live import bootstrap as B
from dtao_live import cut as C
from dtao_live import cut_days as CD
from dtao_live import miner_lists as ML
from dtao_live import cycle, miner_facts, nodes, past, reads, sign_inputs, slow_price
from dtao_live.cut import period_start
from dtao_live import cut_reads as CR
from dtao_live.cut_reads import HOUR, Values, day_point, hour_point
from dtao_live.cut_trim import HOURS
from dtao_live.db.codec import encode
from dtao_live.follower import ThreadFetch, fetch_block
from dtao_live.model import Cls, DayPart, SubnetId
from dtao_live.reads import Link, ReadError, Subnet
from dtao_live.settings import Settings
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_cut_live import ACTIVE, SID, CutWorld, D, acc, event, pay

RAO = TR.RAO
DOC = json.loads(gzip.decompress(Path(__file__).with_name("bootstrap_answers.json.gz").read_bytes()))


# ---------------------------------------------------------------- recorded answers
class Recorded:
    """a node that knows these answers and no others; `lies` {key: value} makes it answer wrongly on its first connection"""

    def __init__(self, lies=None):
        self.lies, self.connects = lies or {}, 0

    def __call__(self):
        self.connects += 1
        return _Sub(self.lies if self.connects == 1 else {})


class _Sub:
    def __init__(self, lies):
        self.lies = lies

    def close(self):
        pass

    def rpc_request(self, method, params):
        if method == "state_queryStorageAt":                       # by key: a second look asks for some of the keys only
            at = {k: v for q, r in DOC["answers"].items() for m, p in [json.loads(q)] if m == method and p[1] == params[1] for k, v in r[0]["changes"]}
            return {"result": [{"block": params[1], "changes": [[k, self.lies.get(k, at[k])] for k in params[0]]}]}
        return {"result": DOC["answers"][json.dumps([method, params])]}


def ints(d):
    return {int(k): v for k, v in d.items()}


SUBNETS = {n: Subnet(SubnetId(n, reg), None, None, act) for n, (reg, act) in ints(DOC["expect"]["subnets"]).items()}


def test_pools_and_slow_prices_of_recorded_answers():
    got = B.pools_at(Link(Recorded()), DOC["expect"]["block"], SUBNETS)
    assert {p.sid.netuid: [p.tao_in, p.alpha_in, p.alpha_out, p.price_rao] for p in got} == ints(DOC["expect"]["pools"])
    for x, want in ints(DOC["expect"]["prices"]).items():
        assert slow_price.read_day(Link(Recorded()), x, [43, 44, 143]) == ints(want)


def test_the_miners_of_a_day_from_recorded_answers():
    """SN43: the owner's coldkey has 80% of the incentive with a second hotkey, and that is held back by the chain. SN44 has two mechanisms"""
    x = 9_695_009
    got = ML.miner_day(Link(Recorded()), x, x + 7200, [s.sid for s in SUBNETS.values()], lambda n, _a, _b: None if n == 44 else 1000)
    assert set(got) == {43} and got[43] == pytest.approx(DOC["expect"]["miners"]["43"]) and sum(got[43].values()) == pytest.approx(200, rel=0.01) and got[43]["?"] == 0
    both = ML.miner_day(Link(Recorded()), x, x + 7200, [s.sid for s in SUBNETS.values()], lambda *_: 1000)
    assert both[44] == pytest.approx(DOC["expect"]["miners"]["44"]) and "5HjMs5JDrLH3Hknmfm1gDq7nFYAv6M7t9v3EWMctSRXJS9HC" not in both[43]


def test_a_zero_only_one_connection_saw_is_an_error():
    k = reads.key_netuid("SubtensorModule", "SubnetMovingPrice", 44)
    with pytest.raises(ReadError, match="two reads"):
        slow_price.read_day(Link(Recorded({k: None})), 9_770_400, [43, 44])


# ---------------------------------------------------------------- what is worked out from them
def test_large_miners_and_days_that_tell_nothing():
    day = {"7": {"a": 97.0, "b": 2.0, "c": 1.0, "?": 0.0}, "8": {"a": 1.0, "?": 1.0}}
    got = ML.big_miners([day, {"7": {"c": 100.0, "?": 50.0}}], ())
    share = miner_facts.BIG * 100
    assert got == {7: sorted(k for k, x in day["7"].items() if k != "?" and x >= share)}              # neither SN8 nor the second day: too much of it has no known owner


def test_a_registration_soon_after_the_first_tao():
    sub = {5: SubnetId(5, 1000)}
    seen = {(5, "a"): {900, 2000}, (5, "b"): {1500 + miner_facts.WITHIN + 1}, (5, "c"): {3000}, (6, "a"): {2000}}
    assert ML.registered({"a": 500, "b": 1500}, seen, sub) == {5: {"a": 2000} if 2000 - 500 <= miner_facts.WITHIN else {}}


# ---------------------------------------------------------------- days of older runtimes
class Old(B.OldEvents):
    def __init__(self):
        self.switched, self.old_epochs, self.starts, self.world = {}, {}, {}, None


def split(days, off):
    """what old_split puts at the ends of these days; off = netuid -> the first block without an owner cut"""
    v, ev, asked = Values(), Old(), []
    B.old_split(lambda x, nets: asked.append(x) or {n: x < off.get(n, 10**9) for n in nets}, v, ev, days)
    return v, ev, asked


def test_before_the_chain_had_emission_weights_the_split_is_that_of_its_owner_cut():
    a = 9_270_209
    v, ev, asked = split([(SubnetId(51, 1), a, a + 7200), (SubnetId(74, 1), a, a + 7200)], {74: a + 11})
    assert v.vector(a, "EW|51", 8) == v.vector(a + 7200, "EW|51", 8) == v.vector(a, "EW|74", 8) == list(B.WITH_CUT) and v.vector(a + 7200, "EW|74", 8) == list(B.NO_CUT)
    assert ev.switched == {(74, a + 11): B.NO_CUT} and len(asked) == 2 + 13                         # both ends, then the block of the switch
    for w in (B.WITH_CUT, B.NO_CUT):
        assert sum(w) == 2**64 - 1
    assert B.WITH_CUT[2] / (2**64 - 1) == pytest.approx(11_796 / 65_535, abs=1e-15) and B.WITH_CUT[4] - B.WITH_CUT[3] == 1


def test_the_day_in_which_the_weights_came_ends_with_those_of_the_chain():
    a = 9_313_409
    v, ev, asked = split([(SubnetId(51, 1), a, a + 7200), (SubnetId(8, 1), a + 7200, a + 14_400)], {})
    assert sorted(v.by) == [a] and asked == [a, B.SPLIT_SINCE - 1] and not ev.switched                      # its end is read from the chain, and no later day is touched


def test_an_owner_cut_switched_off_inside_a_day_counts_up_to_that_block():
    a, n = 9_270_209, 74
    v, ev, _ = split([(SubnetId(n, 1), a, a + 7200)], {n: a + 11})
    ev._kept, ev.source, ev.hi = {}, SimpleNamespace(store=SimpleNamespace(named_rows=lambda *_a: [])), a + 7200
    day = CD.Day.__new__(CD.Day)
    day.w, day.v, day.nu, day.a, day.b = SimpleNamespace(events=ev), v, n, a, a + 7200
    assert C.mean_weights(day.slots(), a, a + 7200)[2] / C.U64 == pytest.approx(11_796 / 65_535 * 11 / 7200)


def paid(ev, *events):
    """the store has these payouts alone: (block, netuid, alpha per UID)"""
    rows = [SimpleNamespace(block=b, netuid=n, extra={"emissions": [str(x) for x in alpha]}, name=B.PAYOUT) for b, n, alpha in events]
    ev._kept, ev.hi = {}, 10**9
    ev.source = SimpleNamespace(store=SimpleNamespace(named_rows=lambda names, lo, hi: [r for r in rows if r.name in names and lo < r.block <= hi]), swaps=lambda _hi: [], moves=lambda *_a: [])
    return ev


def old_day(a, *events, born=0, off=()):
    """SN5 from block a on: 2 alpha a block, and a second mechanism without incentive that has a quarter"""
    v, ends = Values(), (a, max(a, born), a + 7200)
    for x in ends:
        v.by[x] = {"AO|5": (2_000).to_bytes(8, "little"), "INC|5": bytes([2 << 2]) + b"\1\0\3\0", "INC|4101": b"", "MC|5": b"\2", "MS|5": bytes([2 << 2]) + (49_151).to_bytes(2, "little") + (16_384).to_bytes(2, "little")}
    ev = paid(Old(), *events)
    B.old_split(lambda _x, nets: {n: n not in off for n in nets}, v, ev, [(SubnetId(5, 1), max(a, born), a + 7200)])
    ev.world = CD.World(v, ev, {5: CD.Who(frozenset(), frozenset())}, {})
    ev.starts = {5: max(a, born)}
    return ev


@pytest.mark.parametrize(("events", "born", "off", "want"), [
    ((), 0, (), 14_400_000 * .41 * .75), ((), 0, (5,), 14_400_000 * .5 * .75), ((), 8_334_209 + 7_000, (), 400_000 * .41 * .75),                # no event yet; no owner cut; a subnet of this day
    (((8_334_209 + 7_100, 5, [7]),), 0, (), 14_400_000 * .41 * .75),                                                                             # the day in which the events begin is whole too
    (((8_334_209 - 60, 9, [1]), (8_334_209 + 300, 5, [7, 0])), 0, (), 7)])                                                                       # the day before had payouts: then the events say it
def test_what_the_miners_got_before_the_chain_wrote_it_down(events, born, off, want):
    got = old_day(8_334_209, *events, born=born, off=off).emitted(5, 8_334_209, 8_334_209 + 7200)
    assert got == pytest.approx(want, rel=2e-5)


def test_a_short_test_has_no_days_before_the_payouts(monkeypatch):
    monkeypatch.setattr(past, "_doc", {"first_block": 1, "days": 14, "to": 2})
    assert not old_day(8_334_209).silent(8_334_209)


def test_the_epochs_of_a_short_tempo_on_a_day_without_payout_events(monkeypatch):
    """SN1 had one every 100 blocks, its tempo and one, SN7 one every 360, which the grid sees by itself. A change of the tempo leaves one gap"""
    a, asked = 8_334_209, []
    last = {1: lambda x: x // 100 * 100, 7: lambda x: x // 360 * 360}
    keys = {**{reads.key_netuid("SubtensorModule", "Tempo", n): (t,) for n, t in ((1, 99), (7, 360))}, CR.key("E|1"): 1, CR.key("E|7"): 7}

    def twice(r, ks):
        asked.append((r, len(ks)))
        return {k: (v[0] if isinstance(v := keys[k], tuple) else last[v](r)).to_bytes(8, "little") for k in ks}
    monkeypatch.setattr(B, "twice", twice)
    monkeypatch.setattr(B, "hashes", lambda _l, _x: {})
    monkeypatch.setattr(B, "pin_older", lambda _l, x: x)
    monkeypatch.setattr(B, "PinnedReader", lambda _l, x: x)
    link = SimpleNamespace(each=lambda f, xs: [f(None, x) for x in xs])
    assert B.short_epochs(link, a, a + 7200, [1, 7]) == {1: list(range(8_334_300, a + 7200, 100))} and [n for _x, n in asked] == [2] + [1] * len(CR.grid(a, a + 7200))
    ev = paid(Old(), (a + 91, 1, [1]), (a + 100, 1, [1]))
    ev.old_epochs = {1: [8_334_300, 8_334_400]}
    assert ev.epochs(1, a, a + 120) == [8_334_300, 8_334_309] and ev.epochs(7, a, a + 120) == []
    assert B.short_epochs(link, a, a + 7200, [7]) == {}


def test_a_stake_share_that_was_not_moved_yet_comes_from_the_older_map(monkeypatch):
    hk, ck = TR.ck(1), TR.ck(2)
    here, there = Values(), CR.OLD_SHARES_TO
    new = {CR.key(f"TS|5|{hk}"): (900).to_bytes(16, "little") + bytes(8)}
    old = {CR.old_share_key(f"SH|5|{hk}|{ck}"): ((70 << 64) + 5).to_bytes(16, "little"), CR.old_share_key(f"TS|5|{hk}"): (1 << 64).to_bytes(16, "little")}
    monkeypatch.setattr(CR, "twice", lambda _r, keys: {k: (new | old).get(k) for k in keys})
    monkeypatch.setattr(CR, "hashes", lambda _l, blocks: dict.fromkeys(blocks, "0x1"))
    link = SimpleNamespace(each=lambda f, xs: [f(None, x) for x in xs])
    labels = [f"TS|5|{hk}", f"SH|5|{hk}|{ck}", f"SH|5|{ck}|{hk}", "MC|5"]
    assert CR.read_plan(link, {there - 1: labels, there: labels}, here, lambda _b: None, lambda *_a: None)
    assert [here.share(there - 1, x) for x in labels[:3]] == [900, 70, 0] and [here.share(there, x) for x in labels[:3]] == [900, 0, 0], "the newer map counts first, and later the older one is not asked"


def test_before_the_first_lock_there_is_none():
    empty = lambda x: SimpleNamespace(pin=SimpleNamespace(block=x), keys=lambda *_a: [])  # noqa: E731
    assert CR.read_lock_map(empty(B.LOCKS_SINCE)) == {"locks": {}, "modes": {}, "pledged": {}}
    with pytest.raises(ReadError, match="lock maps empty"):
        CR.read_lock_map(empty(CR.FIRST_LOCK + 1))


def test_what_the_chain_sold_for_root_before_the_baskets():
    """in each block the pool gets what the block puts in, without what was sold for root. Day 1 is all of the old way, day 2 ends in the new one, day 3 is new"""
    sid, z = SubnetId(5, 1), B.ROOT_SOLD_TO
    day = [DayPart(sid, a, a + 7200, {"root_sells_tao": 7.0, f"{HOURS}{hour_point(a + 7199) + HOUR}": 7.0, "x": 1}) for a in (z - 3 - 7200, z - 3, z + 7197)]
    asked = []

    def ask(blocks, nets):
        asked.append((blocks, nets))
        return {x: {5: ((100 - 4) * (x - day[0].from_block), 100)} for x in blocks}                          # 100 goes in, 4 of it are sold, every block
    got = B.old_root_sells(ask, day)
    assert [p.parts["root_sells_tao"] for p in got] == [7 + 4 * 7200, 7 + 4 * 3, 7.0] and got[2] == day[2]
    assert sum(v for k, v in got[0].parts.items() if k.startswith(HOURS)) == got[0].parts["root_sells_tao"] and got[0].parts["x"] == 1
    assert len(asked) == 1 and asked[0][1] == [5] and max(asked[0][0]) == z and B.old_root_sells(ask, day[2:]) == day[2:] and len(asked) == 1


class Raw:
    """a node with these bytes: {block: {key: hex}}; a key that is not there is absent"""

    def __init__(self, at):
        self.at = at

    def close(self):
        pass

    def rpc_request(self, method, params):
        name = lambda x: f"0x{x + 1:064x}"  # noqa: E731
        if method == "chain_getBlockHash":
            return {"result": [name(x) for x in params[0]] if isinstance(params[0], list) else name(params[0])}
        assert method == "state_queryStorageAt"
        x = int(params[1], 16) - 1
        known = {reads.NUMBER_KEY: "0x" + x.to_bytes(4, "little").hex()} | self.at[x]
        return {"result": [{"block": params[1], "changes": [[k, known.get(k)] for k in params[0]]}]}


def test_the_bytes_of_the_owner_cut_and_of_what_went_into_a_pool(monkeypatch):
    """as the chain had them. SN74 switched its owner cut off at block 9,270,220; a subnet that never touched it has no value there"""
    cut = reads.key_netuid("SubtensorModule", "OwnerCutEnabled", 74)
    link = Link(lambda: Raw({9_270_219: {}, 9_270_220: {cut: "0x00"}, 9_270_221: {cut: "0x01"}}))
    assert [B.has_cut(link, x, [4, 74]) for x in (9_270_219, 9_270_220, 9_270_221)] == [{4: True, 74: True}, {4: True, 74: False}, {4: True, 74: True}]

    names = [reads.key_netuid("SubtensorModule", x, 4) for x in ("SubnetProtocolFlow", "SubnetTaoInEmission", "SubnetExcessTao")]
    x = 8_700_000
    link = Link(lambda: Raw({x: dict(zip(names, ("0x7267e03911050000", "0x15b07b0000000000", "0xc850b90100000000"), strict=True)),
                             x + 300: dict(zip(names, ("0x7c03738e13050000", "0xf8ae7b0000000000", "0xf408bb0100000000"), strict=True)),
                             x + 600: {names[0]: "0xfeffffffffffffff"}}))
    got = B.root_flows(link, [x, x + 300, x + 600], [4])
    assert got == {x: {4: (5_571_543_590_770, 37_028_061)}, x + 300: {4: (5_581_552_419_708, 37_140_460)}, x + 600: {4: (-2, 0)}}
    monkeypatch.setattr(B, "hour_point", lambda block: block - block % HOUR)                 # so these 300 blocks are one piece
    p = B.old_root_sells(lambda *_: got, [DayPart(SubnetId(4, 1), x, x + 300, {"root_sells_tao": 0.0})])[0]
    assert p.parts["root_sells_tao"] == 300 * (37_028_061 + 37_140_460) / 2 - (5_581_552_419_708 - 5_571_543_590_770) == 1_116_449_212


def test_progress_tells_what_is_left():
    now, said = [0.0], []
    t = B.Told(lambda: now[0], said.append)
    t.start("days")
    t(10, 110)
    now[0] = 5
    t(12, 110)
    now[0] = 100
    t(60, 110)
    assert len(said) == 2 and "days: 60 of 110 after 100 s, about 100 s left" in said[1]


def test_one_line_of_requests_for_all_threads(monkeypatch):
    slept, now = [], [100.0]
    monkeypatch.setattr(nodes.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(nodes.time, "sleep", slept.append)
    p = nodes.Pace()
    p.gap = 0.2
    for _ in range(3):
        p.wait()
    assert slept == pytest.approx([0, 0.2, 0.4]) and p.count == 3


@pytest.mark.parametrize("gap", [0.0, 0.2])
def test_a_node_that_refuses_is_asked_again_after_a_pause(monkeypatch, gap):
    now = [100.0]
    monkeypatch.setattr(nodes.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(nodes.time, "sleep", lambda s: now.__setitem__(0, now[0] + max(0, s)))
    p, answers = nodes.Pace(), [RuntimeError("Historical work rate limit exceeded"), RuntimeError("HTTP 429"), "yes"]
    p.gap = gap

    def fn():
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    with pytest.raises(RuntimeError, match="rate limit"):                             # the service does not wait: another node or the next pass
        p.ask(fn)
    answers.insert(0, RuntimeError("Historical work rate limit exceeded"))
    p.patience = 900
    now[0] += 1000
    t0 = now[0]
    assert p.ask(fn) == "yes" and 30 <= now[0] - t0 <= 31                              # 10 s, then 20 s
    answers += [ValueError("another fault")]
    with pytest.raises(ValueError):
        p.ask(fn)


def test_the_needs_of_a_run_are_told_before_it():
    x = B.needs(9_796_000, 5)
    assert 150_000 < sum(x["calls"].values()) < 300_000 and x["hours of requests"] == round(sum(x["calls"].values()) / 5 / 3600, 1)


def test_the_days_begin_where_owner_cut_lock_needs_them():
    """30 days before the window of 180 days, but never before the locks or before the subnet itself. The checks ask for the same first day (cut.period_start)"""
    to, old, grown, young = day_point(10_000_000), SubnetId(1, 5), SubnetId(2, 6), SubnetId(3, 7)
    window = to - B.WINDOW * B.DAY
    born = {1: 100, 2: window - 15 * B.DAY + 77}                                     # of the third only its window is known
    got = B.first_days({old: window, grown: window, young: to - 9 * B.DAY + 5}, born, to)
    assert got == {old: to - 210 * B.DAY, grown: born[2], young: to - 9 * B.DAY + 5} and got[old] == period_start(to) and B.DAYS_BACK == 210 <= B.EVENT_DAYS
    soon = B.LOCKS_SINCE + 185 * B.DAY
    assert B.first_days({old: soon - B.WINDOW * B.DAY}, born, soon) == {old: B.LOCKS_SINCE} and period_start(soon) == B.LOCKS_SINCE == day_point(B.LOCKS_SINCE)


# ---------------------------------------------------------------- the steps, on the small chain of test_cut_live.py
class Start(CutWorld):
    """the same chain, and a database with nothing in it but the old events"""

    def seed(self, store):
        self.made_locks(store)
        store.add_archive_range(0, 1, self.start, "archive", "sha", store.range_checks(1, self.start, 0))
        store.set_cursor(self.start, None)

    def __init__(self, conn, folder):
        super().__init__(conn, folder)
        node, table = self.state, self.state.table
        node.table = lambda b: table(b) | {reads.key_netuid("SubtensorModule", "SubnetMovingPrice", n): (n * slow_price.ONE // 20).to_bytes(16, "little") for n in node.netuids[1:]}


@pytest.fixture(params=BOTH)
def b(request, tmp_path, monkeypatch):
    w = Start(connect(request.param), tmp_path)
    monkeypatch.setattr(B, "_migrate", lambda *_a: None)
    monkeypatch.setattr(B, "service", lambda _b: w.svc)
    monkeypatch.setattr(B, "fetch_block", lambda node, n: fetch_block(node, n, w.find))
    monkeypatch.setattr(B, "ThreadFetch", lambda n, _t: ThreadFetch(n, 2, w.find))
    monkeypatch.setattr(B.time, "sleep", lambda _s: None)
    monkeypatch.setattr(past, "WHOLE", w.start - 20)
    monkeypatch.setattr(slow_price, "FIRST", 9_763_200)
    monkeypatch.setattr(B, "SAMPLE", 20)
    for m in (miner_facts, sign_inputs):
        monkeypatch.setattr(m, "PACKED", tmp_path / f"{m.__name__}.json")
    monkeypatch.setattr(cycle, "ASK_MOST", cycle.ASK_MOST)
    monkeypatch.setattr(cycle, "NEED_ROUNDS", cycle.NEED_ROUNDS)
    said = []
    boot = B.Boot(w.settings.__class__(**{**w.settings.__dict__, "endpoints": ({"name": "archive"},), "sqd_url": "https://sqd.example"}), B.Told(say=said.append), lambda _s: w.nodes)
    boot._source, boot.w, boot.said, boot.free = w.source, w, said, lambda: None
    pay(w, 1, 1001, 556, 100, D - 30)
    pay(w, 1, 1001, 555, 100, D - 30)                             # a registered miner of the subnet: no link (RULES 10.9)
    w.chain.head = D + B.events_check.SQD_LAG + 5
    return boot


def everything(b, steps=B.STEPS):
    B.choose(b)
    B.run(b, steps, "node", 1, 1)


def test_from_an_empty_database_to_the_scores(b, tmp_path, capsys, monkeypatch):
    everything(b)
    out, points, w = capsys.readouterr().out, b.points, b.w
    assert b.book.doc["done"] == list(B.STEPS) and b.book.to == D == w.source.store.cursor()[0], out
    assert [(m.coldkey, m.sign) for m in points.members(SID) if m.cls is Cls.PAID] == [(TR.ck(556), "direct_payment")]
    assert {m.coldkey for m in points.members(SID) if m.cls is Cls.OWNER_KEY} >= {TR.ck(1001)}
    assert points.cut_cursor() == D and [(p.from_block, p.to_block) for p in points.day_parts(SID, ACTIVE - 7200, D)] == [(ACTIVE, D)]
    assert "values that are not known" in out and "20 random blocks compared" in out
    assert min(points.slow_prices()) == 9_763_200 and points.slow_prices()[9_770_400] == {1: slow_price.ONE // 20, 2: slow_price.ONE // 10}
    known, facts = json.loads(sign_inputs.PACKED.read_text()), json.loads(gzip.decompress(miner_facts.PACKED.read_bytes()))
    assert known["owner_changes"] == [] and facts["to_block"] == D and set(facts["subnets"]) == {"1", "2"} and len(known["exchanges"]) == len(sign_inputs.exchanges())
    assert B.links(b, tmp_path / "links.csv") == len(list(csv.reader((tmp_path / "links.csv").open()))) - 1 == 3

    for _ in range(3):                                              # the service goes on from there: first the blocks since, then a score
        w.step()
    cut = next(r.cut for r in w.svc.shown.results if (r.sid.netuid, r.view.value) == (1, "L30"))
    assert cut.value is None and cut.parts["nothing_due"] and w.show(1)["v"]["L"]["ct"][0] == "not due", "all it kept is a day old, and the owner side has 30 days to lock"

    days = sorted(b.miner_days.glob("*.json"))
    seen = [p.stat().st_mtime_ns for p in days]
    w.chain.head = D + 7200
    w.step()
    monkeypatch.setattr(b.w.source.points, "add_day_parts", None)                    # the lists alone are made again
    b._subnets = None
    B.facts(b)
    facts = json.loads(gzip.decompress(miner_facts.PACKED.read_bytes()))
    assert facts["to_block"] == D + 7200 and len(list(b.miner_days.glob("*.json"))) == len(days) + 1 and [p.stat().st_mtime_ns for p in days] == seen
    assert B.Book(b.miner_days.parent).to == D


@pytest.mark.parametrize(("lists", "without", "want"), [([1, 1], (), 2), ([1, 2, 2], (), 3), ([1, 1, 1], (2,), 3), ([1, 2, 2, 2], (2, 3), 4)])
def test_the_first_search_goes_on_until_nothing_changes(lists, without, want):
    """an owner's keys from before a key swap are known to the second search only; one that left a subnet out does not count"""
    c, seen = searches(lists, without)
    assert B.settle(c, None, {1: SUBNETS[43]}, SUBNETS) == want == len(seen) and c.all == SUBNETS


def searches(lists, without=()):
    seen, rows = [], iter(lists)

    def detect(*_a):
        seen.append(next(rows))
        return {}, frozenset() if len(seen) in without else frozenset({1})
    return SimpleNamespace(points=SimpleNamespace(members=lambda _s: [SimpleNamespace(to_block=None, n=seen[-1])]), detect=detect), seen


def test_lists_that_never_rest_are_named_and_a_subnet_that_never_answers_stops_it(caplog):
    c, _ = searches(range(99))
    assert B.settle(c, None, {1: SUBNETS[43]}, SUBNETS) == B.SEARCHES and "of SN1 still change" in caplog.text
    c, _ = searches([1] * 99, range(99))
    with pytest.raises(SystemExit, match="the search failed on SN1:"):
        B.settle(c, None, {1: SUBNETS[43]}, SUBNETS)


def test_the_key_an_owner_had_before_a_swap_and_whom_it_paid_are_found_from_an_empty_list(b):
    """the search asks for keys from before a swap only for rows that are stored, so the first one of all does not know them"""
    w = b.w
    w.state.stake[900] = {1: 1_000 * RAO}
    pay(w, 1, 900, 557, 100, D - 36)
    w.chain.events.setdefault(D - 33, []).append({"extrinsic_idx": 2, "event": {"module_id": "SubtensorModule", "event_id": "ColdkeySwapped", "attributes": {"old_coldkey": acc(900), "new_coldkey": acc(1001)}}})
    everything(b, B.STEPS[:5])
    assert [(s.old, s.new) for s in b.source.swaps(D)] == [(TR.ck(900), TR.ck(1001))]
    rows = {(m.coldkey, m.cls) for m in b.points.members(SID)}
    assert {(TR.ck(900), Cls.OWNER_KEY), (TR.ck(1001), Cls.OWNER_KEY), (TR.ck(557), Cls.PAID), (TR.ck(556), Cls.PAID)} <= rows


@pytest.mark.parametrize("silent", [False, True])
def test_a_registration_is_listed_once_under_the_key_of_its_block(b, monkeypatch, caplog, silent):
    """SN89: an owner key gave `old` its first TAO, it registered, and was swapped to `new` later: its hotkey is new's today. It is listed under the key the owner paid, else no link is found.
    `late` had registered itself before `early` was swapped to it, `next` took over before the registration, `plain` was never swapped, `aged` had its first TAO more than 30 days before.
    silent: the node names no owner at the old block, so today's is taken as for all others, and the log says so"""
    w, (old, new, early, late, first, nxt, plain, aged, heir) = b.w, range(700, 709)
    tao = lambda src, dst: {"extrinsic_idx": 1, "event": {"module_id": "Balances", "event_id": "Transfer", "attributes": {"from": acc(src), "to": acc(dst), "amount": RAO}}}  # noqa: E731
    turns = lambda a, z: [{"extrinsic_idx": 2, "event": {"module_id": "SubtensorModule", "event_id": "ColdkeySwapped", "attributes": {"old_coldkey": acc(a), "new_coldkey": acc(z)}}}, tao(a, z)]  # noqa: E731
    monkeypatch.setattr(miner_facts, "WITHIN", 5)
    hot = {3700: (old, new), 3701: (late, late), 3702: (nxt, nxt), 3703: (plain, plain), 3704: (aged, heir)}                     # hotkey -> whose it was when it registered, whose it is today
    for block, *evs in ((D - 44, tao(1001, aged)), (D - 38, *(tao(1001, x) for x in (old, early, late, first, plain))), (D - 36, *turns(first, nxt)),
                        (D - 34, *(event("NeuronRegistered", 1, 7 + i, acc(h)) for i, h in enumerate(hot))), (D - 30, *turns(old, new), *turns(early, late), *turns(aged, heir))):
        w.chain.events.setdefault(block, []).extend(evs)
    asked = []

    def owners_of(r, hotkeys):
        asked.append((r.pin.block, sorted(hotkeys)))
        if silent and r.pin.block == D - 34:
            return {}
        return {TR.ck(h): TR.ck(then if r.pin.block == D - 34 else now) for h, (then, now) in hot.items() if TR.ck(h) in hotkeys}
    monkeypatch.setattr(ML, "owners_of", owners_of)
    everything(b, B.STEPS[:3])
    asked.clear()
    everything(b, B.STEPS[:4])
    facts = json.loads(gzip.decompress(miner_facts.PACKED.read_bytes()))
    assert facts["subnets"]["1"]["registered"] == dict.fromkeys(map(TR.ck, (late, nxt, plain) if silent else (old, late, nxt, plain)), D - 34) and facts["subnets"]["2"]["registered"] == {}
    assert caplog.text.count("the node names no owner of") == 2 * silent
    assert sorted(x for x in asked if len(x[1]) == 1) == sorted((D - 34, [TR.ck(h)]) for h in (3700, 3701))                    # only where a swap came later and the first TAO shortly before


def test_a_stopped_run_goes_on_and_repeats_nothing(b, capsys):
    everything(b, ("events", "prices", "pools"))
    asked = nodes._pace.count, b.w.node.calls
    again = B.Boot(b.s, b.told, b.make)
    again._source, again.free = b._source, b.free
    B.prices(again)
    B.pools(again)
    assert again.book.to == D and b.w.node.calls - asked[1] <= 2 * len(again.subnets()) + 5              # the head, the subnets; no price and no pool again
    capsys.readouterr()
    B.run(again, ("events", "prices", "pools"), "node", 1, 1)
    assert capsys.readouterr().out.count("done before") == 3
    with pytest.raises(SystemExit, match="was begun up to"):
        B.choose(again, D - 7200)


def test_what_an_older_version_began_gets_the_new_tables_first(b, monkeypatch):
    """0.2.13 had no step "locks" and no table for it: only the step "events" and the end of `start` made tables"""
    everything(b, B.STEPS[:5])
    did = []
    monkeypatch.setattr(B, "_migrate", lambda *_a: did.append("tables"))
    monkeypatch.setattr(b, "free", lambda: did.append("free"))
    monkeypatch.setattr(B, "days", lambda _b: did.append("days"))
    B.run(b, B.STEPS[:6], "node", 1, 1)
    assert did == ["free", "tables", "days"]


def test_the_check_finds_a_wrong_block_and_a_missing_day(b, monkeypatch):
    everything(b, B.PAST[:-1])
    monkeypatch.setattr(B, "SAMPLE", 2 * (D - past.first()))
    b.w.node.wrong[D - 30] = [event("StakeAdded", acc(1), acc(2), 5, 5, 1, 0)] * len(b.w.chain.records(D - 30))                # as many, other ones
    monkeypatch.setattr(B.random.Random, "sample", lambda _s, r, _k: list(r))
    with b.source.store.conn.transaction():
        monkeypatch.setattr(b.points, "slow_prices", lambda: {})
        with pytest.raises(SystemExit, match=rf"blocks are not those of the archive node: \[{D - 30}.*slow prices: 2 days missing"):
            B.check(b)


def test_a_day_of_an_older_runtime_gets_both_from_the_chain_of_then(b, monkeypatch):
    """SN1 has no owner cut and SN2 has one; in every block 100 rao go into the pool of each and 4 rao more are sold for root"""
    everything(b, B.STEPS[:5])
    b.book.doc["to"] = D + 7200                                                    # so the day up to D is one of the old ones
    state = b.points.load_state
    monkeypatch.setattr(b.points, "load_state", lambda x: state(min(x, D)))
    B.days(b)
    asked, new = [], {n: b.points.day_parts(SubnetId(n, s.reg_block), ACTIVE - 7200, D) for n, s in ((s.netuid, s) for s in b.points.current_subnets())}
    assert [len(x) for x in new.values()] == [1, 1]
    with b.source.store.conn.transaction():
        b.source.store.conn.execute("DELETE FROM day_part")
    monkeypatch.setattr(B, "SPLIT_SINCE", D + 1)
    monkeypatch.setattr(B, "ROOT_SOLD_TO", D)
    monkeypatch.setattr(B, "has_cut", lambda _link, x, nets: asked.append(x) or {n: n != 1 for n in nets})
    monkeypatch.setattr(B, "root_flows", lambda _link, blocks, nets: {x: dict.fromkeys(nets, (96 * x, 100)) for x in blocks})
    B.days(b)
    for n, was in new.items():
        p, = b.points.day_parts(was[0].sid, ACTIVE - 7200, D)
        assert p.parts["root_sells_tao"] == pytest.approx(was[0].parts["root_sells_tao"] + 4 * (D - p.from_block))
        assert p.parts["owner_slot"] == pytest.approx(0 if n == 1 else p.parts["new_alpha"] * 11_796 / 65_535, rel=1e-9)
    assert set(asked) == {ACTIVE, D}


def test_a_day_without_any_payout_event_has_its_miner_rewards(b, monkeypatch):
    """as the days before June 2026: `mined` was missing on them, and with it Owner cut lock and the score of every older subnet"""
    b.w.chain.events.clear()
    everything(b, B.STEPS[:5])
    b.book.doc["to"] = D + 7200                                                    # so the day up to D is one of the old ones
    state = b.points.load_state
    monkeypatch.setattr(b.points, "load_state", lambda x: state(min(x, D)))
    B.days(b)
    p, = b.points.day_parts(SID, ACTIVE - 7200, D)
    assert p.parts["mined"] == pytest.approx(p.parts["new_alpha"] * .41, rel=1e-3) and p.parts["mined_linked"] == 1
    assert p.parts["mined_unknown"] > 0 and None not in [p.parts[k] for k in ("owner_slot", "take", "miner_tao")]


def test_an_old_event_that_is_kept_raw_is_compared_by_what_it_says():
    """8,360,000 to 8,765,682: RootClaimed without an amount; NetworkRemoved of all times"""
    key, other = bytes(range(32)), bytes(32)
    old = lambda name, args: encode(5, 1, {"name": f"SubtensorModule.{name}", "args": args, "extrinsicIndex": 3})  # noqa: E731
    ours, node = old("RootClaimed", {"coldkey": "0x" + key.hex()}), old("RootClaimed", {"coldkey": reads.ss58(key)})
    names = {ours.name, "SubtensorModule.NetworkRemoved"}
    assert ours.raw and ours.content() != node.content() and B.same_events([ours], [node], names)
    assert not B.same_events([ours], [old("RootClaimed", {"coldkey": reads.ss58(other)})], names) and not B.same_events([ours], [], names)
    assert B.same_events([old("NetworkRemoved", 63)], [old("NetworkRemoved", [63])], names) and not B.same_events([old("NetworkRemoved", 63)], [old("NetworkRemoved", [7])], names)


def test_the_burn_of_a_registration_that_is_not_stored_is_told_and_stops_nothing(capsys):
    """files from before 0.2.18 lack GammaSpent. The portal writes accounts as hex and amounts as text, the node addresses and numbers: that is no difference. A customer's payment at a service
    changes no flow: nobody is told to read his past again for one"""
    key, mining = bytes(range(32)), b"modlsubtensrmining".ljust(32, b"\0")

    def spend(service, form):
        args = {"hotkey": "0x" + key.hex(), "service": "0x" + service.hex(), "amount": "9"} if form == "sqd" else {"hotkey": reads.ss58(key), "service": reads.ss58(service), "amount": 9}
        return encode(5, 1, {"name": "SubtensorModule.GammaSpent", "args": {"netuid": 7} | args, "extrinsicIndex": 3})
    other = SimpleNamespace(ask=lambda *_a: SimpleNamespace(rows=[spend(key, "node"), encode(5, 2, {"name": "SubtensorModule.GammaSpent", "args": [7, "x"], "extrinsicIndex": 3})]))
    assert B.compare_blocks(other, lambda _n: [], [5, 6], 5) == [] and capsys.readouterr().out == ""
    ours = spend(mining, "sqd")
    boot = SimpleNamespace(ask=lambda *_a: SimpleNamespace(rows=[spend(key, "node"), spend(mining, "node")]))
    assert B.compare_blocks(boot, lambda _n: [ours], [5], 5) == [] and capsys.readouterr().out == ""
    assert B.compare_blocks(boot, lambda _n: [], [4, 5, 6], 5) == [] and "in 2 of these blocks: [5, 6]" in capsys.readouterr().out          # block 4 is before the days the windows reach


def test_an_archive_node_is_needed():
    s = Settings(dsn="", secrets_dir="", endpoints=({"name": "own", "keep_blocks": 250},), publish_dir="", data_dir="/nonexistent", status_dir="", backup_dir="")
    with pytest.raises(SystemExit, match="no archive node"):
        B.Boot(s)
