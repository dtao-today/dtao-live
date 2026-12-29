"""events_check.py: the stored events against a second node (every day) and against SQD (once per chain version and decoder)"""
# ruff: noqa: F811
from __future__ import annotations

import io
import json
import random
import urllib.error

import pytest

from dtao_live import audit, status_page
from dtao_live import events_check as EC
from dtao_live import follower as F
from dtao_live import service as SV
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.model import RAO
from dtao_live.pgsource import PgSource
from dtao_live.reads import ReadError
from dtao_live.tests.fakechain import FakeNode, stake, world
from dtao_live.tests.pgtest import BOTH, as_owner, connect
from dtao_live.tests.test_service import START, LiveNode, w  # noqa: F401 - the fixture

ALL = {"want": 1000, "least": 1}


@pytest.fixture(params=BOTH)
def day(request):
    """blocks 101 to 400, delivered by "own"; "paid" is the second node"""
    chain, nodes, choose, decode = world(head=400)
    chain.events = {n: [stake(n % 5, n)] * (1 + n % 2) for n in range(101, 401, 3)}
    store = EventStore(connect(request.param))
    store.add_archive_range(0, 1, 100, "archive", "sha", {"events": 0})
    store.set_cursor(100, None)
    f = F.Follower(store, choose, F.ThreadFetch(choose, 3, decode), decode=decode)
    f.start()
    choose.poll()
    assert f.catch_up()
    return chain, nodes, choose, decode, PgSource(store)


def compare(day, **k):
    _c, _n, choose, decode, src = day
    return EC.second_node(src, choose, 101, 400, random.Random(1), decode=decode, **k)


# ---- A: the second node
def test_random_blocks_are_equal_at_the_other_node(day):
    got = compare(day, want=50, paid=50, least=50)
    assert (got.blocks, got.wrong) == (50, None) and got.text == "50 random blocks of 101 to 400 equal at a second node (50 at paid)"


def test_a_difference_is_found_and_named(day):
    _c, (_own, paid), *_ = day
    paid.wrong[250] = [stake(3, 9)] * len(paid.chain.records(250))                    # as many events, other ones
    got = compare(day, paid=1000, **ALL)
    assert got.wrong and got.wrong.startswith("block 250: ") and "own" in got.wrong and "paid" in got.wrong


def test_another_number_of_events_is_found(day):
    _c, (_own, paid), _choose, _d, src = day
    with as_owner(src.store.conn) as conn:
        conn.execute("UPDATE block SET event_count = event_count + 1 WHERE number = 300")
    assert "block 300: " in compare(day, paid=1000, **ALL).wrong


def test_a_read_that_was_wrong_once_is_no_difference(day, monkeypatch):
    _c, (_own, paid), *_ = day
    real, asked = EC.fetch_block, []

    def flaky(node, n, decode):
        b = real(node, n, decode)
        if n == 222:
            asked.append(n)
            b.event_count += len(asked) == 1
        return b
    monkeypatch.setattr(EC, "fetch_block", flaky)
    assert compare(day, paid=1000, **ALL).wrong is None and asked == [222, 222]


def test_the_paid_node_is_asked_for_few_blocks_and_our_own_first(day):
    chain, nodes, choose, decode, src = day
    assert compare(day, want=200, least=1, paid=60).blocks == 60
    backup = FakeNode(chain, "backup")
    choose.nodes.insert(1, backup)
    nodes.append(backup)
    choose.poll()
    got = compare(day, want=200, least=200)
    assert got.blocks == 200 and "200 at backup" in got.text and "paid" not in got.text


def test_the_node_that_delivered_a_block_is_never_its_own_witness(day):
    _c, (own, paid), *_ = day
    paid.down = True
    before = own.calls
    with pytest.raises(ReadError, match="only 0 of"):
        compare(day)
    assert own.calls == before


def test_a_node_that_fails_is_left_out_after_three_blocks(day):
    chain, nodes, choose, _d, _s = day
    backup = FakeNode(chain, "backup")
    choose.nodes.insert(1, backup)
    nodes.append(backup)
    choose.poll()
    backup.down = True
    calls = []
    real = backup.hash_of
    backup.hash_of = lambda n: (calls.append(n), real(n))[1]
    got = compare(day, want=100, least=60, paid=60)
    assert got.blocks == 60 and "60 at paid" in got.text and len(calls) == EC.GIVE_UP


def test_too_few_blocks_are_not_done_never_passed(day):
    with pytest.raises(ReadError, match="only 40 of 60 blocks"):
        compare(day, want=60, paid=40, least=60)
    with pytest.raises(ReadError, match="only 0 of"):
        compare(day, alive=lambda: True)                                              # the service was asked to stop


def test_blocks_of_an_older_decoder_are_left_out(day):
    """a new release may store more or other fields: its reading of an old block is another one, and that is no fault"""
    _c, _n, _choose, _d, src = day
    p = src.points
    assert EC.decoder_since(p, "aa", 400) == 0 and EC.decoder_since(p, "aa", 500) == 0
    assert EC.decoder_since(p, "bb", 390) == 390 and EC.decoder_since(p, "bb", 395) == 390


def test_the_fingerprint_stands_for_all_that_reads_an_event(monkeypatch):
    now = EC.fingerprint()
    assert now == EC.fingerprint() and len(now) == 64
    monkeypatch.setattr(EC.importlib.metadata, "version", lambda _n: "9.9.9")
    assert EC.fingerprint() != now


def test_the_comparison_of_23_dec_was_made_with_this_decoder():
    """fails when the decoder is changed: then take the entry out of PROVEN, a new comparison with SQD is needed"""
    assert [k for k in EC.PROVEN if k == (602, EC.fingerprint())]


def test_a_removed_subnet_is_no_difference():
    """SQD has the bare netuid of NetworkRemoved, and writes an account as hex in what is kept as it came"""
    from dtao_live.db.codec import encode
    from dtao_live.reads import ss58
    name, who = "SubtensorModule.NetworkRemoved", bytes(range(32))
    node, theirs = (encode(5, 0, {"name": name, "args": a, "extrinsicIndex": 1}) for a in ([7], 7))
    assert node.content() != theirs.content() and EC.said(node) == EC.said(theirs) != EC.said(encode(5, 0, {"name": name, "args": 8, "extrinsicIndex": 1}))
    odd = [encode(5, 0, {"name": "SubtensorModule.ColdkeySwapped", "args": {"strange": x}, "extrinsicIndex": 1}) for x in ("0x" + who.hex(), ss58(who))]
    assert odd[0].raw is not None and EC.said(odd[0]) == EC.said(odd[1])


# ---- B: SQD
class Portal:
    """answers like SQD: what the node has, or an error"""
    def __init__(self, day):
        self.day, self.asked, self.answers, self.most, self.change = day, [], [], 10**6, {}

    def __call__(self, _url, body):
        q = json.loads(body)
        self.asked.append((q["fromBlock"], q["toBlock"]))
        if self.answers and (x := self.answers.pop(0)) is not None:
            raise x
        store = self.day[4].store
        out = []
        for n in range(q["fromBlock"], min(q["toBlock"], q["fromBlock"] + self.most - 1) + 1):
            events = [self.as_sqd(r) for r in store.rows(n, n) if r.name in EC.ARCHIVE_NAMES]
            out.append({"header": {"number": n}, "events": self.change.get(n, events)})
        return "\n".join(map(json.dumps, out)).encode()

    @staticmethod
    def as_sqd(row):
        from dtao_live.db.codec import decode
        return {k: v for k, v in decode(row).items() if k in ("name", "args", "extrinsicIndex")}


def busy(code=529):
    return EC.Later(f"SQD is overloaded (HTTP {code})", 10.0)


@pytest.fixture
def sqd(day, monkeypatch):
    monkeypatch.setattr(EC, "SQD_LAG", 50)
    monkeypatch.setattr(EC, "SAMPLE", 100)
    monkeypatch.setattr(EC, "PROVEN", {})
    now, portal = [1000.0], Portal(day)
    s = EC.SqdOnce(day[4], "https://sqd.example", post=portal, clock=lambda: now[0])
    return s, portal, now


def spec_of(day):
    return day[4].store.heads(400, 400)[400].spec


def test_sqd_is_asked_once_a_minute_until_it_answers_and_never_again(day, sqd):
    s, portal, now = sqd
    portal.answers = [busy(), busy(), None]
    spec = spec_of(day)
    for _ in range(12):
        s.step(spec, 400)
        now[0] += 20
        if len(portal.asked) < 3:
            assert s.proof(spec) is None and "overloaded" in s.note
    assert portal.asked == [(251, 350)] * 3 and s.wrong(spec_of(day)) is None
    assert s.proof(spec) == f"blocks 251 to 350 equal to SQD, chain version {spec}, decoder {EC.fingerprint()[:12]}"
    now[0] += 10**6
    s.step(spec, 400)
    assert len(portal.asked) == 3
    again = EC.SqdOnce(day[4], "https://sqd.example", post=portal, clock=lambda: now[0])           # after a restart too
    again.step(spec, 400)
    assert len(portal.asked) == 3 and again.proof(spec) == s.proof(spec)


def test_another_chain_version_or_decoder_needs_its_own_comparison(day, sqd, monkeypatch):
    s, portal, now = sqd
    spec = spec_of(day)
    s.step(spec, 400)
    assert s.proof(spec) and s.proof(spec + 1) is None
    monkeypatch.setattr(EC, "fingerprint", lambda: "f" * 64)
    other = EC.SqdOnce(day[4], "https://sqd.example", post=portal, clock=lambda: now[0])
    assert other.proof(spec) is None
    monkeypatch.setattr(EC, "PROVEN", {(spec, "f" * 64): "blocks 1 to 600, a test run"})
    assert "a test run" in other.proof(spec)


def test_an_answer_in_pieces_goes_on_where_it_ended(day, sqd):
    s, portal, now = sqd
    portal.most, portal.answers = 40, [None, busy(), None, None]
    s.step(spec_of(day), 400)
    assert portal.asked == [(251, 350), (291, 350)] and s.proof(spec_of(day)) is None
    now[0] += 60
    s.step(spec_of(day), 460)                                                          # the same range, although the chain went on
    assert portal.asked[2:] == [(291, 350), (331, 350)] and s.proof(spec_of(day))


def test_a_difference_to_sqd_is_a_fault_until_a_later_comparison_is_equal(day, sqd):
    s, portal, now = sqd
    n = next(b for b in range(251, 351) if any(r.name in EC.ARCHIVE_NAMES for r in day[4].store.rows(b, b)))
    portal.change = {n: []}
    s.step(spec_of(day), 400)
    assert s.wrong(spec_of(day)) and f"block {n}: " in s.wrong(spec_of(day)) and s.proof(spec_of(day)) is None
    portal.change = {}
    now[0] += 3500
    s.step(spec_of(day), 400)
    assert s.wrong(spec_of(day)) and len(portal.asked) == 1
    now[0] += 200
    s.step(spec_of(day), 400)
    assert s.wrong(spec_of(day)) is None and s.proof(spec_of(day))


def test_a_new_chain_version_waits_for_enough_blocks(day, sqd):
    s, portal, _now = sqd
    s.step(spec_of(day), 220)
    assert not portal.asked and "enough blocks" in s.note


def test_one_request_with_its_reason(monkeypatch):
    def answer(code, body=b"", head=None):
        def open_(_req, timeout):
            assert timeout <= 30
            if code == 200:
                return io.BytesIO(body)
            raise urllib.error.HTTPError("https://node.example", code, "x", head or {}, io.BytesIO(body))
        monkeypatch.setattr(EC.urllib.request, "urlopen", open_)
    answer(200, b"{}")
    assert EC.ask("https://node.example", b"") == b"{}"
    answer(529, b'{"error":{"type":"rate_limit_error","code":"overloaded","message":"x"}}', {"retry-after": "90"})
    with pytest.raises(EC.Later, match=r"SQD: overloaded \(HTTP 529\)") as e:
        EC.ask("https://node.example", b"")
    assert e.value.wait == 90
    answer(400, b"no json")
    with pytest.raises(EC.Later, match="HTTP 400") as e:
        EC.ask("https://node.example", b"")
    assert e.value.wait >= 3600                                                        # our own mistake: asking again does not help
    with pytest.raises(ReadError, match="not https"):
        EC.ask("http://node.example", b"")


# ---- in the service
@pytest.fixture
def two(w):
    """the service with a second node"""
    second = LiveNode(w.chain, w.state, "backup")
    w.nodes.nodes.append(second)
    w.svc.follower.decode = lambda link, _h, _spec, raw: link.sub().n2.records(int.from_bytes(raw[1:5], "little"))
    w.second = second
    return w


def test_the_audit_names_the_second_node_and_asks_nobody_else(two):
    w = two
    w.step(blocks=80, deep=True)
    a = w.svc.audit()
    assert a.ok and "random blocks" in a.done["events"] and "at backup" in a.done["events"] and "sqd" not in a.done and "sqd" not in a.not_done
    status_page.write(w.svc)
    page = open(f"{w.settings.status_dir}/status.html").read()
    assert "events second node" in page and "at backup" in page


def test_the_audit_compares_the_miner_deposits_with_the_second_node(two):
    w = two
    w.state.deposits = {(1, 1001): 610 * RAO}
    w.step(blocks=80, deep=True)
    assert w.svc.audit().ok and w.svc.blocked() is None
    with as_owner(w.source.store.conn) as conn:
        conn.execute("UPDATE wallet_point SET miner_deposit = NULL WHERE netuid = 2")          # not read then: nothing to compare
    assert w.svc.audit().ok
    with as_owner(w.source.store.conn) as conn:
        conn.execute("UPDATE wallet_point SET miner_deposit = 5 WHERE netuid = 1 AND miner_deposit > 0")
    assert "miner deposit of" in w.svc.audit().failed["reads"] and w.svc.blocked() is None


def test_the_audit_reads_the_open_longs_at_the_second_node_too(two):
    """it compared the pools without them with the stored ones, so one open long would have stopped the whole site"""
    w = two
    w.state.buys = [(1, 1001, 40_000 * RAO, 1_000 * RAO, 3_000 * RAO), (2, 1002, 9_000 * RAO, 10 * RAO, 50 * RAO)]
    w.state.pledges = [(1, 1001, 2001, 25_000 * RAO, w.chain.head - 300_000)]
    w.step(blocks=80, deep=True)
    pool = w.svc.outcome.state.pools[1]
    assert pool.lent_alpha == 3_000 * RAO and pool.repay_alpha
    a = w.svc.audit()
    assert a.ok and "2 open longs" in a.done["reads"] and w.svc.blocked() is None
    for column, what in (("lent_alpha", "alpha lent to longs"), ("repay_alpha", "alpha that open longs must sell")):
        with as_owner(w.source.store.conn) as conn:
            conn.execute(f"UPDATE pool_point SET {column} = {column} + 1 WHERE netuid = 1 AND block = {w.chain.head}")
        assert f"{what} on SN[1] differs" in w.svc.audit().failed["reads"] and w.svc.blocked() is None
        with as_owner(w.source.store.conn) as conn:
            conn.execute(f"UPDATE pool_point SET {column} = {column} - 1 WHERE netuid = 1 AND block = {w.chain.head}")
        assert w.svc.audit().ok
    with as_owner(w.source.store.conn) as conn:                                         # the first node could not read it: nothing to compare, and no fault
        conn.execute(f"UPDATE pool_point SET repay_alpha = NULL WHERE netuid = 1 AND block = {w.chain.head}")
    assert "reads" in w.svc.audit().done


def test_longs_of_another_form_are_no_difference(two, monkeypatch):
    """a renamed field stopped publishing"""
    w = two
    w.state.buys = [(1, 1001, 40_000 * RAO, 1_000 * RAO, 3_000 * RAO)]
    w.step(blocks=80, deep=True)
    monkeypatch.setattr("dtao_live.audit.read_lent", lambda _rows: (_ for _ in ()).throw(KeyError("lifted_alpha")))
    a = w.svc.audit()
    assert a.ok and "another form" in a.not_done["reads"] and w.svc.blocked() is None


def test_a_difference_at_the_second_node_is_told_and_stops_nothing(two):
    w = two
    w.step(blocks=80, deep=True)
    for n in range(START + 1, w.chain.head + 1):
        w.second.wrong[n] = [stake(3, 9)] * len(w.chain.records(n))
    a = w.svc.audit()
    n = w.source.points.mark(EC.DIFFERS)[0]
    assert not a.ok and "backup" in a.failed["events"] and w.svc.mend == [n] and w.svc.blocked() is None
    w.second.wrong = {n: w.second.wrong[n]}
    for _ in range(3):                                                                 # the two nodes go on contradicting each other: nothing is changed, and everything goes on
        w.step(blocks=20, seconds=3700)
        w.svc.care()
        assert f"block {n}: " in w.source.points.last_audit()[2]["failed"]["events"] and w.svc.mend == [] and w.live()["block"] == w.chain.head
    w.second.no_state.add(n)
    assert "could not be read again" in w.svc.audit().failed["events"]
    w.second.no_state.clear()
    w.second.wrong.clear()
    assert w.svc.audit().ok and "audit" not in w.alerts.open() and w.source.points.open_holds() == {}


def test_a_block_our_node_sent_wrongly_is_mended(two):
    w = two
    n = w.chain.head + 4
    w.node.wrong[n] = [stake(3, 9)] * len(w.chain.records(n))
    w.step(blocks=80, deep=True)
    w.node.wrong.clear()
    w.source.points.set_mark(EC.DIFFERS, n, EC.fingerprint())                          # as if the random blocks had met it
    assert not w.svc.audit().ok and w.svc.mend == [n]
    w.svc.care()
    w.step()
    w.svc.care()
    assert w.source.points.last_audit()[1] and "audit" not in w.alerts.open() and w.source.points.mark(EC.DIFFERS)[0] == 0


def test_without_a_second_node_the_audit_is_not_done_but_not_failed(w):
    w.step(blocks=80, deep=True)
    a = w.svc.audit()
    assert a.ok and "only 0 of" in a.not_done["events"] and w.svc.blocked() is None


def test_the_first_audit_after_an_update_does_not_wait_for_the_night(two):
    w = two
    w.step(blocks=80, deep=True)
    w.source.points.log_audit(w.chain.head, True, {"done": {"events": "blocks 1 to 600 equal to SQD"}, "failed": {}, "not_done": {}})          # of 0.2.7
    assert w.source.points.node_check() is None
    w.svc.care()
    got = w.source.points.node_check()
    assert got and "at backup" in got[0] and got[1] < 60


def test_what_is_said_when_a_source_is_missing_for_long(two, monkeypatch):
    w = two
    w.step(blocks=80, deep=True)
    said = lambda key: w.svc.alerts.memory.all().get(key)  # noqa: E731
    w.svc.sqd = EC.SqdOnce(w.source, "https://sqd.example", post=lambda *_a: (_ for _ in ()).throw(busy()), clock=lambda: w.now)
    w.svc.audit()
    assert said("second") is None and said("second:node") is None
    monkeypatch.setattr(EC.SqdOnce, "waits_for", lambda _s, _spec: 4 * 86400.0)
    monkeypatch.setattr(Points, "node_check", lambda _s: ("x", 40 * 3600.0))
    w.svc.audit()
    assert "SQD" in said("second").text and "4 days" in said("second").text and "40 hours" in said("second:node").text and w.svc.blocked() is None


def test_an_archive_range_that_differed_is_looked_at_until_it_is_right(two):
    w = two
    w.step(deep=True)
    store = w.source.store
    good = store.conn.execute("SELECT checks FROM archive_range").fetchone()[0]
    for k in range(40):                                                                # many others, so that the draw misses it most of the time
        store.add_archive_range(1, 10 + 2 * k, 11 + 2 * k, "x", "sha", store.range_checks(10 + 2 * k, 11 + 2 * k, 1))
    with as_owner(store.conn) as conn:
        conn.execute("UPDATE archive_range SET checks = '{}' WHERE layer = 0")
    w.source.points.set_mark(audit.BAD_RANGE, store.conn.execute("SELECT lo FROM archive_range WHERE layer = 0").fetchone()[0], "00" * 32)
    for seed in range(5):
        assert "changed since the load" in (audit.stored_ranges(w.source, w.chain.head, random.Random(seed))[1] or "")
    with as_owner(store.conn) as conn:
        conn.execute("UPDATE archive_range SET checks = %s WHERE layer = 0", (json.dumps(good) if isinstance(good, dict) else good,))
    assert audit.stored_ranges(w.source, w.chain.head, random.Random(1))[1] is None and w.source.points.mark(audit.BAD_RANGE)[0] == 0


def test_a_long_list_of_blocks_goes_on_where_it_ended(two, monkeypatch):
    w = two
    w.step(deep=True)
    monkeypatch.setattr(w.svc, "to_mend", lambda _b: [5, 6, 7, 8])
    monkeypatch.setattr(SV.audit, "run", lambda *_a, **_k: audit.Audit(1, failed={"stored": "x"}))
    w.svc.audit()
    assert w.svc.mend == [5, 6, 7, 8]
    w.svc.mended = 6
    w.svc.audit()
    assert w.svc.mend == [7, 8, 5, 6]


def test_damaged_rows_are_mended_only_when_two_nodes_agree(two):
    """what a broken disk leaves. A repair nobody looks at never takes the word of one node; what cannot be mended is told, and the site goes on"""
    w = two
    w.step(blocks=80, deep=True)
    n = w.chain.head - 3
    good = w.source.store.heads(n, n)[n].digest
    with as_owner(w.source.store.conn) as conn:
        conn.execute("UPDATE block SET digest = %s WHERE number = %s", (b"x" * 32, n))
    assert "do not give their checksum" in w.svc.audit().failed["stored"] and w.svc.mend == [n - 1, n]
    w.second.no_state.add(n)                                                           # only one node still has the block
    w.svc.care()
    assert w.svc.mend == [] and w.source.store.damaged(n, n) == [n] and "audit" in w.alerts.open() and w.source.points.open_holds() == {}
    w.second.no_state.clear()
    w.step(seconds=3700)
    w.svc.care()                                                                       # the audit of the next hour finds it again, and now both have it
    assert w.source.store.heads(n, n)[n].digest == good and w.source.store.damaged(n, n) == [] and w.live()["block"] == w.chain.head
    w.step()
    w.svc.care()
    assert w.source.points.last_audit()[1] and "audit" not in w.alerts.open()


@pytest.mark.parametrize("damage", ["hash", "row", "row, one node", "hole, nobody has it", "hash before a hole"])
def test_no_damage_of_the_database_stops_the_scores_or_makes_a_loop(two, monkeypatch, damage):
    """a stored hash that is wrong shows at the block behind it; a lost block row leaves its events. The cursor stays, and the audit is only made again at once after something was healed"""
    w = two
    w.step(deep=True)
    n = w.chain.head + 2
    w.chain.events[n] = [stake(1, 9)]
    w.step(blocks=60)
    monkeypatch.setattr(EC, "second_node", lambda _s, _n, lo, hi, *_a, **_k: EC.Compared(lo, hi, {"backup": 300}))          # the random blocks do not meet it
    asked, run = [], audit.run
    monkeypatch.setattr(SV.audit, "run", lambda *a, **k: asked.append(w.now) or run(*a, **k))
    with as_owner(w.source.store.conn) as conn:
        if damage.startswith("hash"):
            conn.execute("UPDATE block SET hash = %s WHERE number = %s", (b"z" * 32, n))
        gone = {"row": n, "row, one node": n, "hole, nobody has it": n - 1, "hash before a hole": n + 1}.get(damage)
        if gone:
            conn.execute("DELETE FROM block WHERE number = %s", (gone,))
    if damage == "row, one node":
        w.second.no_state.add(n)
    if damage == "hole, nobody has it":
        w.second.no_state.add(n - 1)
        w.node.no_state.add(n - 1)
    cursor = w.source.store.cursor()[0]
    assert not w.svc.audit().ok and w.source.store.cursor()[0] == cursor
    for _ in range(6):
        w.svc.care()
        assert w.step(blocks=5, seconds=60) and w.live()["block"] == w.chain.head
    w.svc.care()
    healed = damage in ("hash", "row", "row, one node")                                # a missing block counts from one node when its hashes fit those of its neighbours, as while following
    assert len(asked) <= 3 and w.source.points.last_audit()[1] is healed and ("audit" in w.alerts.open()) is not healed and w.source.points.open_holds() == {}

