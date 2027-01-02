"""The whole service on a fake chain: events and state from one fake node, our tables on DuckDB (Postgres with DTAO_TEST_DSN), files in a folder."""
from __future__ import annotations

import copy
import dataclasses
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from dtao_live import alerts as AL
from dtao_live import alert_texts, disks, publish, repair, status_page
from dtao_live import cycle as CY
from dtao_live import service as SV
from dtao_live.chain_news import ChainNews
from dtao_live.cycle import Cycle
from dtao_live.db.store import EventStore
from dtao_live.follower import Follower, ThreadFetch
from dtao_live.ledger_feed import LedgerFeed
from dtao_live.ledger_reads import LedgerReads
from dtao_live.model import Cls, Kind, Member, PoolPoint, SubnetId, View
from dtao_live.nodes import Nodes
from dtao_live.owner_trail import Trail
from dtao_live.pgsource import PgSource
from dtao_live.reads import Link, Pin, ReadError, key_netuid, read_state
from dtao_live.settings import Settings
from dtao_live.states import FAILED, OK, PgTable, States
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.chat import Chat, Memory
from dtao_live.tests.fakechain import Chain, FakeNode, decoder
from dtao_live.tests.fakechain import Sub as EventSub
from dtao_live.tests.pgtest import BOTH, connect, as_owner

RAO, REG, START = TR.RAO, TR.REG, 9_769_900
S = "SubtensorModule."


class LiveSub(TR.Sub):
    """events and chain state behind one connection; the state is the same at every block unless `at` says otherwise"""

    def __init__(self, node):
        super().__init__(node.state)
        self.n2, self.events = node, EventSub(node)

    def rpc_request(self, method, params):
        if self.n2.down:
            raise ConnectionError(f"{self.n2.url} is down")
        if method == "state_queryStorageAt":
            a = self.events.state_queryStorageAt(*params)[0]["changes"]
            table = self.n2.state.table(int(params[1], 16))
            return {"result": [{"block": params[1], "changes": [[k, v if v is not None else None if table.get(k) is None else "0x" + table[k].hex()] for k, v in a]}]}
        if method in ("chain_getFinalizedHead", "chain_getHeader", "chain_getBlockHash"):
            return {"result": getattr(self.events, method)(*params)}
        return super().rpc_request(method, params)


class LiveNode(FakeNode):
    def __init__(self, chain, state, name="own"):
        super().__init__(chain, name)
        self.state = state
        self.connect = lambda: LiveSub(self)


class Sent:
    """the publish log on the test clock"""

    def __init__(self, world):
        self.w, self.rows = world, {}

    def last_published(self, _mode):
        return {p: (s, self.w.now - t, b) for p, (s, t, b) in self.rows.items()}

    def log_publish(self, path, sha, size, block, mode):
        self.rows[path] = (sha, self.w.now, block)
        self.w.source.points.log_publish(path, sha, size, block, mode)


class World:
    def __init__(self, conn, folder, netuids=(1, 2, 3, 4, 5, 6), start=START):
        self.now, self.start, self.chat, memory = 1_800_000_000.0, start, Chat(), Memory()
        self.sent, self.said = self.chat.sent, memory.said
        self.state = TR.Node(netuids)
        self.state.locks = [(1000 + n, n, 2000 + n, 50_000 * RAO, REG + 100) for n in netuids]
        table = self.state.table
        self.state.table = lambda b: table(b) | {key_netuid("SubtensorModule", "BlockAtRegistration", n) + u.to_bytes(2, "little").hex(): TR.u64(REG)
                                                for n in netuids for u in (0, 1)}
        self.chain = Chain(start, start + 20)
        self.node = LiveNode(self.chain, self.state)
        self.settings = Settings(dsn="host=/x", secrets_dir=str(folder), endpoints=(), publish_dir=str(folder / "out"), data_dir=str(folder), status_dir=str(folder),
                                 backup_dir=str(folder), catchup_procs=0, disk_warn_gb=0, disk_stop_gb=0, sqd_url="", publish_details=True, backup_max_h=10**6)
        (folder / disks.MARK).write_text("")
        (folder / "LAST_OK").write_text("")                     # a backup is there: only the backup tests want its alert
        store = EventStore(conn)
        self.source = PgSource(store)
        self.alerts = AL.Alerts(memory, self.chat, lambda: self.now)
        self.nodes = Nodes([self.node], self.alerts)
        self.states = States(PgTable(conn), self.alerts, lambda: self.now)
        self.decode = decoder([self.node])
        follower = Follower(store, self.nodes, ThreadFetch(self.nodes, 2, self.find), decode=self.find, alert=self.alerts)
        self.svc = SV.Service(self.settings, self.source, self.nodes, self.states, self.alerts, follower, Cycle(self.source, self.nodes, self.states, self.settings),
                              publish.Publisher(publish.FolderSink(folder / "out"), Sent(self)), clock=lambda: self.now)
        follower.on_commit = self.svc.on_commit
        self.ledger = self.svc.cycle.ledger = LedgerReads(self.source.points, self.nodes, lambda: self.now)
        nothing = Trail(0, REG, REG, REG, {}, {}, {}, {}, {}, {}, {})                            # the file of the release: here every answer comes from events and reads
        self.source.trail = LedgerFeed(self.source, (), (), nothing, self.ledger.answer, self.ledger.read)
        self.svc.strict = True                                  # an error of a part is an error of the test
        self.svc.news = ChainNews(self.source, self.nodes, lambda text, loud: self.alerts.teller.send(text, loud), self.alerts.teller.tag, decode=lambda *a: self.svc.follower.decode(*a), clock=lambda: self.now)
        self.out = folder / "out"
        self.seed(store)

    def find(self, link, h, spec, raw):
        return self.node.records(int.from_bytes(raw[1:5], "little"))

    def seed(self, store):
        store.add_archive_range(0, 1, self.start, "archive", "sha", store.range_checks(1, self.start, 0))
        store.set_cursor(self.start, None)
        rows = [Member(SubnetId(n, REG), TR.ck(1000 + n), Cls.OWNER_KEY, REG, source="H0") for n in self.state.netuids[1:]]
        with store.conn.transaction():
            self.source.points.seed_members(rows, self.start)
            self.source.points.save_state(read_state(Link(self.node.connect), self.start, [(r.sid.netuid, r.coldkey) for r in rows], at=Pin(self.start, TR.h(self.start))), "snapshot")
            pools = [p for p in self.source.points.load_state(self.start).pools.values() if p]
            self.source.points.keep_pools(dataclasses.replace(p, block=self.start - d * 7200 + k * 7200 - 3600) for p in pools for d in (30, 180) for k in range(25))          # what the release brings along
        self.source.points.set_lock_cursor(10**9)               # no lock moves in these tests; test_lock_moves has its own mark
        self.svc.follower.start()
        self.svc.news.start()

    def cycle(self):
        """as after a new start"""
        out = Cycle(self.source, self.nodes, self.states, self.settings)
        out.ledger = self.ledger
        return out

    def step(self, blocks=10, seconds=120, deep=False):
        self.chain.head += blocks
        self.now += seconds
        return self.svc.pass_once(deep=deep)

    def live(self):
        return json.loads((self.out / "live.json").read_text())

    def show(self, n):
        return self.live()["subnets"][str(n)]["show"]

    def is_held(self, n):
        """out of the scores of this block; the public file shows the last settled ones"""
        r = next(r for r in self.svc.outcome.results if (r.sid.netuid, r.view.value) == (n, "L30"))
        return r.sid in self.svc.outcome.withheld and r.grade is None and (r.sid, View.L30) in self.svc.shown.held

    def view(self, n, view="L30"):
        """[grade, lock, rug, cut, flow, core flow] behind the published row; all None when the file says "pending" for the subnet"""
        if self.show(n)["v"] is None:
            return [None] * 6
        r = next(r for r in self.svc.shown.results if (r.sid.netuid, r.view.value) == (n, view))
        return [r.grade, *(getattr(r, k).value for k in ("lock", "rug", "cut", "flow", "core_flow"))]


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    return World(connect(request.param), tmp_path)


def acc(i):
    return "0x" + TR.raw(i).hex()


def event(name, *args, xt=2):
    return {"extrinsic_idx": xt, "event": {"module_id": "SubtensorModule", "event_id": name, "attributes": list(args)}}


def pay(w, n, src, dst, alpha, block):
    """an alpha transfer: the events and the new holdings"""
    hot = acc(2000 + n)
    w.chain.events.setdefault(block, []).extend([
        event("StakeRemoved", acc(src), hot, 5, alpha * RAO, n, 0), event("StakeAdded", acc(dst), hot, 5, alpha * RAO, n, 0),
        event("StakeTransferred", acc(src), acc(dst), hot, n, n, 5)])
    w.state.stake[src][n] -= alpha * RAO
    w.state.stake.setdefault(dst, {})[n] = w.state.stake.get(dst, {}).get(n, 0) + alpha * RAO


def test_first_block_scores_and_publishes(w):
    assert w.step(deep=True)
    d = w.live()
    assert d["block"] == w.chain.head and sorted(d["subnets"]) == list("123456")
    grade, lock, rug, cut, flow, core = w.view(1)
    assert lock == 5.0 and rug is not None and flow == 0.0 and cut is None and d["subnets"]["1"]["price"] == 0.05
    assert not w.step(blocks=1, seconds=10)                       # stored, but no new score block inside cycle_s
    assert w.source.store.cursor()[0] == w.chain.head and w.live()["block"] == w.chain.head - 1
    assert json.loads((w.out / "sn/1.json").read_text())["views"]["L30"]["lock"]["rows"][0]["coldkey"] == TR.ck(1001)


def test_the_first_private_pass_is_told_in_words(w):
    w.step(deep=True)
    text = SV.summary(w.svc, w.svc.outcome)
    assert "6 subnets, 0 without a score" in text and "NOTHING was uploaded" in text and "BLOCKED" not in text
    points = w.source.points
    linked = sum(len({m.coldkey for m in points.members(sid) if m.to_block is None and m.cls.value in ("controlled", "router")}) for sid in points.current_subnets())
    assert f"Linked wallets: {linked} wallets linked to owners, 6 of 6 subnets searched" in text
    w.source.points.hold("operator", "why", w.chain.head)
    assert "PUBLISHING IS BLOCKED: operator: why" in SV.summary(w.svc, w.svc.outcome)


def test_a_payment_makes_a_paid_wallet_and_its_sale_counts(w):
    w.step(deep=True)
    pay(w, 1, 1001, 555, 20_000, w.chain.head + 3)
    assert w.step()
    paid = [m for m in w.source.points.members(SubnetId(1, REG)) if m.cls is Cls.PAID]
    assert [(m.coldkey, m.sign, m.evidence) for m in paid] == [(TR.ck(555), "direct_payment", ((w.chain.head - 7, 2),))]
    w.chain.events[w.chain.head + 1] = [event("StakeRemoved", acc(555), acc(2001), 100 * RAO, 5_000 * RAO, 1, 0)]
    w.state.stake[555][1] -= 5_000 * RAO
    assert w.step() and w.states.not_ok() == {}
    assert w.view(1)[4] == w.view(1, "K30")[4] < 0                # a sale of the owner's alpha counts in both views, whoever sold it (RULES 10.3)
    assert [m.kind for m in w.source.moves(SubnetId(1, REG), [TR.ck(555)], REG, w.chain.head)] == [Kind.XFER_IN, Kind.SELL]


def test_a_missed_event_quarantines_one_subnet_and_three_failures_give_one_alert(w):
    w.step(deep=True)
    w.state.stake[1002][2] -= 30_000 * RAO                       # the chain says less and no event explains it
    w.state.stake[9002][2] += 30_000 * RAO
    assert w.step()
    sid = SubnetId(2, REG)
    assert w.states.of(sid).trigger == "reconcile" and w.is_held(2) and w.view(1)[1] == 5.0
    assert w.live()["subnets"]["2"]["price"] == 0.05             # the price stays live
    for _ in range(3):
        w.now += 700
        for s in w.states.due():
            repair.attempt(w.states, w.source, w.nodes, s, decode=w.find)
        w.state.stake[1002][2] -= 5_000 * RAO                     # it goes wrong again
        w.step()
    assert w.states.of(sid).status == FAILED and len([t for t in w.said if t.startswith("subnet:2:")]) == 1 and w.is_held(2)
    w.states.retry(sid, "operator")
    w.step()
    assert w.states.of(sid).status == OK and w.view(2)[1] == 5.0


def test_a_repaired_subnet_comes_back_by_itself(w):
    w.step(deep=True)
    w.state.stake[1002][2] -= 30_000 * RAO
    w.step()
    w.now += 700
    repair.attempt(w.states, w.source, w.nodes, w.states.due()[0], decode=w.find)
    assert w.step() and w.states.not_ok() == {} and w.view(2)[1] == 5.0 and not [t for t in w.said if t.startswith("subnet:2:")]


def test_a_subnet_that_breaks_again_and_again_is_reported_although_each_repair_held(w):
    w.step(deep=True)
    broken = 0
    while broken < 9:
        broken += 1
        w.state.stake[1002][2] -= 1_000 * RAO
        w.step()
        if w.states.of(SubnetId(2, REG)).status == FAILED:
            break
        w.now += 700
        repair.attempt(w.states, w.source, w.nodes, w.states.due()[0], decode=w.find)
        assert w.step() and w.states.not_ok() == {}
    sent = [t for t in w.said if t.startswith("subnet:2:")]
    assert broken == 6 and len(sent) == 1 and "5 repairs within a day each held only for a while" in sent[0]
    w.states.retry(SubnetId(2, REG), "operator")
    assert w.step() and w.states.not_ok() == {}
    w.state.stake[1002][2] -= 1_000 * RAO
    assert w.step() and w.states.of(SubnetId(2, REG)).status != FAILED           # after the retry the count begins again


def test_many_subnets_with_a_problem_keep_their_last_scores_and_the_rest_goes_on(w):
    """a third of all: nothing stops for that any more"""
    w.step(deep=True)
    for n in (1, 2):
        w.state.stake[1000 + n][n] -= 30_000 * RAO
    assert w.step(seconds=700) and w.live()["block"] == w.chain.head and w.svc.blocked() is None
    assert w.is_held(1) and w.is_held(2) and not w.is_held(3) and w.view(1)[1] == 5.0 == w.view(3)[1]
    text = next(t for t in w.sent if "Many subnets have a problem at once" in t)
    assert "2 of 6 subnets: SN1, SN2" in text and "All others are live" in text


def test_no_score_before_the_gap_is_closed(w):
    w.step(deep=True)
    block = w.live()["block"]
    w.node.empty.add(w.chain.head + 60)
    assert not w.step(blocks=200) and w.live()["block"] == block and w.source.store.cursor()[0] == block + 59
    w.node.empty.clear()
    assert w.step(blocks=0, seconds=700) and w.live()["block"] == block + 200


def test_a_start_that_never_gets_to_a_live_file_is_told_and_the_old_question_goes(w):
    """`slow` counted from the first upload; and 0.2.7 still runs for a moment after the migration that deletes its open question"""
    w.alerts("control", "1 wallet waits for your decision")
    w.svc.pass_once = lambda: False
    rounds = []

    def sleep(_s):
        rounds.append(w.now)
        w.now += 400
        w.svc.stopping = len(rounds) == 3
    w.svc.run(sleep)
    assert "control" not in w.alerts.open() and w.sent[-1].startswith(f"🔴 {alert_texts.NAME}: The scores on the site are old\nThe last scores went up at ")


def test_after_a_start_the_hourly_update_has_two_hours_to_catch_up(w):
    from types import SimpleNamespace
    w.step(deep=True)
    w.svc.hourly = SimpleNamespace(note="old days are read again", acted={}, gaps={}, failed=False, of_older_rules=set)
    w.source.points.set_cut_cursor(w.chain.head - 5000)
    w.svc.started_at = w.now
    w.now += 7000
    w.svc.resources()
    assert "cut:hour" not in w.alerts.memory.all()
    w.now += 300
    w.svc.resources()
    assert "old days are read again" in w.alerts.memory.all()["cut:hour"].text


def test_the_dead_man_hears_of_every_cycle_that_worked_and_of_no_other(w, monkeypatch, tmp_path):
    from dataclasses import replace
    pings = []
    (tmp_path / "deadman_url").write_text("https://dead.example/x")
    monkeypatch.setattr(SV, "ping", pings.append)
    w.svc.settings = replace(w.settings, deadman_url_file="deadman_url")
    w.step(deep=True)
    assert len(pings) == 1
    w.source.points.hold("operator", "looking at something", w.chain.head)          # a hold has its own message: the machine is alive
    w.step()
    assert len(pings) == 2 and w.svc.blocked()
    w.node.down = True
    w.step()
    assert len(pings) == 2


def test_without_telegram_the_dead_man_check_stays_silent_too(w, monkeypatch, tmp_path):
    """a wrong bot token: nobody would hear of the audit that blocks publishing, so the outside check must ring"""
    from dataclasses import replace
    pings, tries = [], []
    (tmp_path / "deadman_url").write_text("https://dead.example/x")
    monkeypatch.setattr(SV, "ping", pings.append)
    w.svc.settings = replace(w.settings, deadman_url_file="deadman_url")

    def refuse(text, _loud, _answer_to=None):
        tries.append(text)
        raise RuntimeError("Telegram: HTTP 401")
    send = w.chat.send
    monkeypatch.setattr(w.chat, "send", refuse)
    w.step(deep=True)
    w.source.points.hold("operator", "looking", 1)
    w.source.points.hold("second", "looking too", 1)
    w.svc.care()
    assert len(tries) == 1                                             # one failed send, then the rest of the pass does not wait for Telegram
    for _ in range(12):
        w.step(blocks=5)
        w.svc.care()
    assert 5 <= len(pings) <= 9
    assert "Telegram takes no message since" in (tmp_path / "status.html").read_text()
    monkeypatch.setattr(w.chat, "send", send)
    n = len(pings)
    w.now += 61
    w.svc.care()
    w.step()
    assert len(pings) == n + 1 and any("looking" in t for t in w.sent)


def test_a_pool_that_was_not_read_is_pending_and_not_zero(w, monkeypatch):
    from dtao_live import reads as R
    w.step(deep=True)
    before = (w.out / "live.json").read_bytes()
    real = R.read_pools

    def lose(*netuids):
        def pools(r, sids, missing, tag="pool", old=False, **k):
            got = real(r, sids, missing, tag, old, **k)
            for n in netuids if tag == "pool" else ():
                got[n], missing[f"pool:{n}"] = None, "price call: timeout"
            return got
        monkeypatch.setattr(R, "read_pools", pools)
    lose(3)
    assert w.step(seconds=700)
    row = w.live()["subnets"]["3"]
    assert row["price"] is None and row["mcap"] is None and row["show"]["v"] is None and w.svc.shown.held == {} and w.view(1)[1] == 5.0
    assert [s.netuid for s in w.svc.outcome.unread] == [3] and w.states.not_ok() == {} and w.source.reads(w.svc.outcome.block).doc["subnets"]["3"]["trading"] is None
    lose(1, 2, 3, 4, 5, 6)
    before = (w.out / "live.json").read_bytes()
    assert w.step(seconds=700) and (w.out / "live.json").read_bytes() == before
    w.svc.care()
    assert len(w.sent) == 1 and "6 of 6 subnets could not be read" in w.sent[0] and w.sent[0].startswith(f"🔴 {alert_texts.NAME}: Publishing is stopped")
    lose()
    assert w.step(seconds=700) and w.view(3)[1] == 5.0 and w.svc.blocked() is None


def test_open_not_started_and_not_known(w):
    from dataclasses import replace

    from dtao_live.reads import trading
    w.step(deep=True)
    st = w.svc.outcome.state
    assert trading(st, 1) == "open"
    st.pools[1], st.missing["pool:1"] = None, "alpha_out is zero or absent at 5"
    assert trading(st, 1) is None                                      # it has started: an empty pool is a failed read
    st.subnets[1] = replace(st.subnets[1], activation=None)
    assert trading(st, 1) == "not_started"
    for why in ("storage at 5: timeout", "price is zero or absent at 5", ""):
        st.missing["pool:1"] = why
        assert trading(st, 1) is None
    st.missing |= {"pool:1": "alpha_out is zero or absent at 5", "subnet:1": "NetworkRegisteredAt is 0"}
    assert trading(st, 1) is None


def test_taking_back_what_is_public(w):
    w.step(deep=True)
    assert sorted(p.name for p in w.out.rglob("*.json")) == ["1.json", "2.json", "3.json", "4.json", "5.json", "6.json", "live.json"]
    assert len(w.svc.publisher.off()) == 7 and {p.read_text() for p in w.out.rglob("*.json")} == {'{"schema":"dtao-live/off"}'}
    assert w.step(seconds=700) and w.live()["block"] == w.chain.head


def test_a_withheld_subnet_keeps_its_last_settled_detail_and_details_are_off_by_default(w):
    from dataclasses import replace
    w.step(deep=True)
    assert json.loads((w.out / "sn/2.json").read_text())["views"]
    w.states.problem(SubnetId(2, REG), "layout", "x")
    w.step(seconds=4000)
    assert json.loads((w.out / "sn/2.json").read_text())["views"]["L30"]["lock"]["value"] == 5.0 and json.loads((w.out / "sn/1.json").read_text())["views"]
    shutil.rmtree(w.out)
    w.svc.settings = replace(w.settings, publish_details=False)
    w.step(seconds=4000)
    assert [p.name for p in w.out.rglob("*.json")] == ["live.json"]


def test_an_audit_that_fails_is_told_and_stops_nothing(w):
    w.step(deep=True)
    assert w.svc.audit().ok
    with as_owner(w.source.store.conn) as conn:
        conn.execute("UPDATE score SET grade = 5, why = NULL WHERE netuid = 4 AND view = 'L30'")
    a = w.svc.audit()
    assert not a.ok and "SN4" in a.failed["scores"] and w.svc.blocked() is None and w.source.points.open_holds() == {}
    assert w.step(seconds=700) and w.live()["block"] == w.chain.head
    w.svc.care()                                                                    # the hour is not over: not again yet
    assert "The daily check found a difference" in w.sent[-1] and "The site is live" in w.sent[-1] and "SN4" in w.alerts.memory.all()["audit"].text
    w.step(seconds=3700)
    w.svc.care()
    assert w.source.points.last_audit()[1] and "audit" not in w.alerts.open() and len(w.sent) == 1


def test_a_lost_node_changes_nothing_on_the_site(w):
    w.step(deep=True)
    before = (w.out / "live.json").read_bytes()
    w.node.down = True
    assert not w.step() and (w.out / "live.json").read_bytes() == before


def test_status_page_has_states_and_no_address(w):
    w.step(deep=True)
    w.states.problem(SubnetId(5, REG), "reconcile", "wallet <b>x</b> at wss://node.example/secret-key")
    status_page.write(w.svc)
    folder = w.settings.status_dir
    page, doc = (open(f"{folder}/status.{e}").read() for e in ("html", "json"))
    assert "secret-key" not in page + doc and "<b>x</b>" not in page
    assert json.loads(doc)["subnets"]["5"]["status"] == "quarantined" and "5 of 6 ok" in page


def test_the_daily_value_stays_when_a_counted_wallet_locks_and_after_36_hours_the_last_score_is_held(w, monkeypatch):
    from dtao_live.model import CheckValue
    for v in View:
        w.source.points.keep_check(SubnetId(1, REG), v, "cut", START, CheckValue(60.0, 4), "snapshot")
    w.step(deep=True)
    assert w.view(1)[3] == 60.0 and w.svc.outcome.results[0].cut.as_of == START
    lock = {"coldkey": acc(1001), "hotkey": acc(2001), "netuid": 1, "amount": 5}
    w.chain.events[w.chain.head + 2] = [{"extrinsic_idx": 1, "event": {"module_id": "SubtensorModule", "event_id": "StakeLocked", "attributes": lock}}]
    w.step()
    assert w.view(1)[3] == 60.0 and w.view(1)[0] is not None                                # "as of the last daily update"
    monkeypatch.setattr(CY, "KEEP_DAILY", w.chain.head + 5 - START)
    was = w.chain.head
    w.step()
    assert "older than 36 hours" in w.svc.outcome.results[0].cut.why_null and w.view(1)[3] == 60.0 and {h.block for (s, _v), h in w.svc.shown.held.items() if s.netuid == 1} == {was}


def test_the_service_shows_life_in_every_long_part(w, monkeypatch):
    beats = []
    monkeypatch.setattr(SV.watch, "beat", beats.append)
    w.step(deep=True)
    assert len(beats) >= 3 * len(w.state.netuids[1:])            # wallets, signs and scores of every subnet
    w.svc.stopping, n = True, len(beats)
    assert w.svc.busy() is True and len(beats) == n + 1


def test_each_disk_has_its_own_alert_and_its_own_stop(w, monkeypatch):
    from dataclasses import replace
    free = {"database": 200.0, "backups": 45.0}
    w.svc.settings = replace(w.settings, disk_warn_gb=50, disk_stop_gb=42)
    monkeypatch.setattr(disks, "free_gb", lambda _s: dict(free))
    w.svc.resources()
    assert w.sent == [] and "Only 45 GB free on the disk of the backups" in w.alerts.memory.all()["disk:backups"].text          # half an hour later: a backup job of another program passes
    free.update(backups=3.0)                                                        # there the database only keeps its backups: that disk stops nothing
    w.now += 1900
    w.svc.resources()
    w.alerts.tick()
    assert len(w.sent) == 1 and "Only 3 GB free on the disk of the backups" in w.sent[0]
    free.update(database=41.0, backups=200.0)                                       # audit of 28 Dec 2026: one such reading ended the service for good
    at = w.live()["block"] if (w.out / "live.json").exists() else None
    assert w.step(deep=True) is False and w.svc.full and (w.out / "live.json").exists() is (at is not None) and w.source.store.cursor()[0] < w.chain.head
    w.svc.care()
    assert "Nothing new is written until there is more room" in w.alerts.open()["disk:database"].text
    free.update(database=43.0)
    assert w.step() is False, "2 GB more than the limit first"
    free.update(database=200.0)
    assert w.step(deep=True) and not w.svc.full and w.live()["block"] == w.chain.head
    w.svc.care()
    assert "disk:database" not in w.alerts.open()
    free.update(backups=41.0)
    status_page.write(w.svc)
    assert json.loads(Path(w.settings.status_dir, "status.json").read_text())["disk_free_gb"] == {"database": 200, "backups": 41}


def test_without_its_disk_the_service_does_not_start_and_does_not_go_on(w):
    Path(w.settings.data_dir, disks.MARK).unlink()
    with pytest.raises(RuntimeError, match="not mounted or broken"):
        SV.open_store(w.settings)
    with pytest.raises(RuntimeError, match="not mounted or broken"):
        w.svc.resources()


def test_a_lost_backup_disk_is_an_alert_and_no_stop(w, tmp_path):
    from dataclasses import replace
    (tmp_path / "gone").mkdir()
    w.svc.settings = replace(w.settings, backup_dir=str(tmp_path / "gone"))
    w.svc.resources()
    assert len(w.sent) == 1 and "The disk of the backups is not mounted" in w.sent[0] and "make a backup:\nmount -a" in w.sent[0]
    assert disks.places(replace(w.settings, backup_dir=str(tmp_path / "nothing"))) == {"": w.settings.data_dir}


@pytest.fixture
def quiet(w):
    """SN3 is registered and has a price, but nobody holds its alpha: trading never started"""
    w.source.points.keep_pools(PoolPoint(SubnetId(3, REG), b, 0, 0, 0, 0, 0, 40_000_003) for b in (START - 1_300_000, START - 1))             # our own prices from before
    w.state.act[3], w.state.pool[3]["a_out"] = None, 0
    w.svc.first_prices = {"3": {"reg": REG, "30": 1, "180": 1, "start": {"30": 1, "180": 1}}}       # of an old build: both windows start later now
    return w


def test_a_subnet_before_trading_has_its_price_and_its_price_change(quiet):
    w = quiet
    w.step(deep=True)
    row, st = w.live()["subnets"]["3"], w.svc.outcome.state
    assert st.idle_starts == {30: {3: 40_000_003}, 180: {3: 40_000_003}} and st.idle_prices == {3: 50_000_000}          # with the reads of the traded subnets
    assert w.source.reads(w.svc.outcome.block).doc["subnets"]["3"]["trading"] == "not_started" and w.svc.outcome.state.pools[3] is None
    assert row["mcap"] == 0 and row["show"]["mc"] == "0" and all(k[4] == 0 for k in row["show"]["s"].values())
    assert row["price"] == 0.05 and row["show"]["pr"] == "0.0500" and row["show"]["ch"]["30"] == row["show"]["ch"]["180"] == ["+25%", "up"]
    w.svc.settings = __import__("dataclasses").replace(w.settings, publish_scores=False)
    w.step(seconds=700)
    assert w.live()["subnets"]["3"]["price"] == 0.05                                    # again from the next cycle


def test_the_first_price_of_an_earlier_subnet_is_not_used(quiet):
    w = quiet
    w.svc.first_prices["3"]["reg"] = REG - 1000                                          # its price of 1 rao would be +5,000,000,000%
    w.step(deep=True)
    row = w.live()["subnets"]["3"]
    assert row["price"] == 0.05 and row["show"]["ch"]["30"] == row["show"]["ch"]["180"] == ["+25%", "up"]        # from our own reads
    w.svc.first_prices = {}                                                              # an installation without a site
    w.step(seconds=700)
    assert w.live()["subnets"]["3"]["show"]["ch"]["30"] == ["+25%", "up"]


def test_a_young_subnet_before_trading_has_the_price_change_since_its_registration():
    """SN142: registered after the site was built, or in an installation without a site: its price change was missing"""
    from dtao_live import first_prices as FP
    sid, block = SubnetId(142, 9_800_000), 9_822_000
    out = FP.of({}, [sid], block, {30: {142: 7}, 180: {142: 7}})
    assert out == {"142": {"reg": 9_800_000, "30": 7, "180": 7, "start": {"30": 9_800_000, "180": 9_800_000}}}
    assert FP.of({"142": {"reg": 5, "30": 1, "start": {"30": 5}}}, [sid], block, {30: {142: 7}})["142"] == {"reg": 9_800_000, "30": 7, "start": {"30": 9_800_000}}
    assert FP.of({}, [sid], block, {30: {}, 180: {}}) == {}                             # nothing read: no price change, never a guess


@pytest.mark.parametrize("fault", ["activation", "price"])
def test_an_unknown_state_is_no_price_before_trading(quiet, monkeypatch, fault):
    """the pool is empty although trading has begun, or the price is not there: "pending", not a number"""
    from dtao_live import reads as R
    w = quiet
    if fault == "activation":
        w.state.act[3] = REG + 10
    else:
        real = R.read_prices
        monkeypatch.setattr(R, "read_prices", lambda r, netuids: {n: p for n, p in real(r, netuids).items() if n != 3})
    w.step(deep=True)
    row = w.live()["subnets"]["3"]
    assert row["price"] is None and (row["mcap"] is None and row["show"]["mc"] == "pending" if fault == "activation" else row["show"]["ch"] == {"30": None, "180": None})


def test_the_file_of_first_prices(tmp_path):
    from dtao_live import first_prices as FP
    (tmp_path / "live025").mkdir()
    (tmp_path / "live026").mkdir()
    entry = {"3": {"reg": 5, "30": 7, "180": 8, "start": {"30": 6, "180": 5}}}
    for i, name in enumerate(("live026", "live025")):                                  # the highest number counts, not the time
        (tmp_path / name / "first_prices.json").write_text(json.dumps({"3": entry["3"] | {"30": 7 - i}}))
        __import__("os").utime(tmp_path / name / "first_prices.json", (1000 + i, 1000 + i))
    assert FP.load(tmp_path / "none", tmp_path) == entry and FP.load(tmp_path / "none", tmp_path / "live025") == {}
    packed = tmp_path / "packed.json"
    packed.write_text(json.dumps(entry))
    assert FP.load(packed, tmp_path) == entry and FP.of(entry, [SubnetId(3, 5)], 900_000, {}) == entry and FP.of(entry, [SubnetId(3, 6), SubnetId(4, 5)], 900_000, {}) == {}
    assert FP.of(entry, [SubnetId(3, 5)], 900_000, {30: {3: 9, 4: 1}, 180: {}}) == {"3": {"reg": 5, "30": 9, "180": 8, "start": {"30": 684_000, "180": 5}}} and entry["3"]["30"] == 7
    packed.write_text(json.dumps({"3": {"reg": 5, "180": 8, "start": {"180": 5}}}))         # the build had no price for one window
    assert FP.load(packed, tmp_path)["3"]["180"] == 8
    for bad in ({"start": None}, {"start": {"30": 6}}, {"reg": None}, {"30": 0}, {"30": 0.004}):
        packed.write_text(json.dumps({"3": entry["3"] | bad}))
        with pytest.raises(ValueError, match="SN3"):
            FP.load(packed, tmp_path)


# ---- the full wallet search in slices
def small_steps(w, monkeypatch, most=2):
    monkeypatch.setattr(CY, "SEARCH_MOST", most)
    done = []
    signs = w.svc.cycle._signs
    monkeypatch.setattr(w.svc.cycle, "_signs", lambda work, *a: (done.append(work.sid.netuid), signs(work, *a))[1])
    return done


def test_each_cycle_searches_a_few_subnets_and_an_hour_reaches_all(w, monkeypatch):
    done = small_steps(w, monkeypatch)
    for blocks in (310, 10, 10):                                                         # the lists of the start values are older than an hour
        w.step(blocks=blocks)
    assert done == [1, 2, 3, 4, 5, 6] and w.states.not_ok() == {}
    w.step()
    assert len(done) == 6                                                                # nothing is due before the hour is over
    w.now += 3600
    w.step()
    assert done[6:] == [1, 2] and w.svc.cycle.search_age()[1] == pytest.approx(3600 + 120 * 3, abs=1)
    near = w.svc.outcome.state.near_proof
    assert near[1]["complete"] and not near[1].get("carried") and near[3].get("carried") and near[3]["block"] < w.svc.outcome.block     # proven anew for those two only


def test_a_restart_in_the_middle_goes_on_with_the_others(w, monkeypatch):
    done = small_steps(w, monkeypatch)
    w.step(blocks=310)
    old = w.svc.cycle
    w.svc.cycle = w.cycle()                         # a new process: the stored lists tell which subnets had their turn
    w.svc.__post_init__()
    assert {n for n, (_sid, at) in old.searched.items() if w.now - at < 600} == {1, 2}
    more = small_steps(w, monkeypatch)
    for _ in range(4):
        w.step()
    assert done == [1, 2] and more == [3, 4, 5, 6]


def test_restarts_after_every_cycle_still_reach_every_subnet(w, monkeypatch):
    """with the search times only in memory, the high numbers never had their turn, and no alert said so"""
    done = []
    for blocks in (310, 10, 10):
        w.svc.cycle = w.cycle()
        w.svc.__post_init__()
        got = small_steps(w, monkeypatch)
        w.step(blocks=blocks)
        done += got
    assert sorted(done) == [1, 2, 3, 4, 5, 6]
    w.svc.cycle = w.cycle()
    w.svc.__post_init__()
    small_steps(w, monkeypatch, most=0)
    w.now += 5 * 3600
    w.step(blocks=1500)
    assert w.svc.cycle.search_age()[1] > 4 * 3600                                       # the age goes on over a restart


@pytest.mark.parametrize("where", ["_live", "_signs"])
def test_a_stop_in_the_middle_of_the_search_ends_the_pass_and_stores_nothing(w, monkeypatch, where):
    w.step()
    block, real = w.svc.points.last_state_block(), getattr(w.svc.cycle, where)
    w.now += 3600

    def stop(*a):
        w.svc.stopping = True
        return real(*a)
    monkeypatch.setattr(w.svc.cycle, where, stop)
    w.chain.head += 10
    w.now += 700
    assert w.svc.pass_once() is False and w.svc.points.last_state_block() == block and w.svc.points.detect_cursor() == block and w.states.not_ok() == {}
    w.svc.stopping = False
    monkeypatch.setattr(w.svc.cycle, where, real)
    w.now += 700
    assert w.svc.pass_once() and w.svc.points.last_state_block() == w.chain.head


def test_an_error_in_the_list_of_all_hotkeys_does_not_end_the_full_search():
    assert not SV.listed(SimpleNamespace(cycle=SimpleNamespace(whole_hotkeys=lambda: 1 / 0)))
    assert SV.listed(SimpleNamespace(cycle=SimpleNamespace(whole_hotkeys=lambda: True)))


def test_once_tries_the_missing_blocks_three_times_and_says_when_it_fails(monkeypatch, capsys):
    tries, ended, missing = [], [False, ReadError("no node answers"), True], [False]

    def catch_up():
        x = ended[len(tries)]
        tries.append(x)
        if isinstance(x, Exception):
            raise x
        return x
    svc = SimpleNamespace(follower=SimpleNamespace(start=lambda: 1, behind=lambda: 40), nodes=SimpleNamespace(poll=lambda: 1, head=9), catch_up=catch_up, pass_once=lambda deep: True, outcome="x", pools_missing=lambda: missing[0], outdated=lambda: False, wait_for_parts=lambda: None, prices=None,
                          cycle=SimpleNamespace(whole_hotkeys=lambda: did.append("list") or True))
    did = []
    monkeypatch.setattr(SV, "build", lambda _s: svc)
    monkeypatch.setattr(SV, "all_checks", lambda _s: did.append("daily"))
    monkeypatch.setattr(SV, "summary", lambda *_a: "summary")
    monkeypatch.setattr(SV.status_page, "write", lambda _s: did.append("status"))
    monkeypatch.setattr(SV.time, "sleep", lambda _s: None)
    monkeypatch.setattr(SV.nodes_._pace, "patience", 0.0)
    monkeypatch.setattr(SV.nodes_._pace, "gap", 0.0)
    assert SV.cmd_once(None, True) == 0 and len(tries) == 3 and did == ["daily", "list", "status"] and "summary" in capsys.readouterr().out
    assert SV.nodes_._pace.patience == 0, "without a limit (our own host): a refusal goes to the next node at once"
    tries.clear()
    did.clear()
    SV.nodes_._pace.gap = 0.2                                                            # calls_s = 5, as every new installation has it
    assert SV.cmd_once(None, True) == 0 and SV.nodes_._pace.patience == 900, "a node that refuses too many requests is waited for, as in the bootstrap"
    capsys.readouterr()
    tries.clear()
    did.clear()
    ended[:] = [False] * 3
    assert SV.cmd_once(None, True) == 1 and len(tries) == 3 and did == ["status"]
    said = capsys.readouterr().out
    assert "STOP: 40 blocks are still missing. The lines above say why." in said and "summary" not in said
    tries.clear()                                                                       # a node that refuses now and then: a try that brought blocks is none of the three
    left = [40, 40, 30, 20, 20, 10, 0]
    svc.follower.behind = lambda: left.pop(0) if len(left) > 1 else left[0]
    ended[:] = [False] * 5 + [True]
    assert SV.cmd_once(None, True) == 0 and len(tries) == 6 and "10 blocks are still to come, it goes on" in capsys.readouterr().out
    now, step = [0.0], [0]                                                               # one that gives a few blocks at a time, as many as the chain makes: it ends after an hour
    monkeypatch.setattr(SV.time, "monotonic", lambda: now[0])

    def slow():
        now[0] += 60 * 10
        step[0] += 1
        return False
    svc.catch_up, svc.follower.behind = slow, lambda: 40 + step[0] % 2
    assert SV.cmd_once(None, True) == 1 and 6 <= step[0] <= 8
    said = capsys.readouterr().out
    assert "for an hour the chain has been going on as fast as the node gives its blocks" in said and "blocks are still missing" in said
    step[0] = 0
    svc.follower.behind = lambda: 400 - step[0]                                          # slow, but it comes closer: it may take a day
    svc.catch_up = lambda: slow() or step[0] >= 100
    assert SV.cmd_once(None, True) == 0 and step[0] == 100
    capsys.readouterr()
    svc.catch_up, svc.follower.behind = catch_up, lambda: 40
    tries.clear()                                                                       # the blocks are there, the price pools are not: nothing is published, and the exit code says so
    ended[:], missing[0] = [True], True
    assert SV.cmd_once(None, True) == 1 and "NO VALUES YET" in capsys.readouterr().out
    missing[0] = False
    tries.clear()
    ended[:] = [ReadError("no node answers")] * 3
    svc.nodes.head = 0
    assert SV.cmd_once(None, True) == 1
    said = capsys.readouterr().out
    assert "STOP: no node answered in 3 tries" in said and "still missing" not in said


def test_slow_searches_stop_at_the_time_limit_and_go_on_where_they_were(w, monkeypatch):
    done = small_steps(w, monkeypatch, most=6)
    t = [0.0]
    monkeypatch.setattr(CY.time, "monotonic", lambda: t[0])
    signs = w.svc.cycle._signs

    def slow(*a):
        t[0] += CY.SEARCH_S / 2 + 1
        return signs(*a)
    monkeypatch.setattr(w.svc.cycle, "_signs", slow)
    seen = []
    for blocks in (310, 10, 10):
        w.step(blocks=blocks)
        seen.append(len(done))
    assert seen == [2, 4, 6] and done == [1, 2, 3, 4, 5, 6]


def test_a_search_that_fails_takes_out_one_subnet_and_is_seen(w, monkeypatch):
    done = small_steps(w, monkeypatch, most=3)
    signs = w.svc.cycle._signs

    def fail(work, *a):
        if work.sid.netuid == 2:
            raise ValueError("a fault in the signs")
        return signs(work, *a)
    monkeypatch.setattr(w.svc.cycle, "_signs", fail)
    w.step(blocks=310)
    w.step()
    assert done == [1, 3, 4, 5, 6] and [s.netuid for s in w.states.not_ok()] == [2]
    status_page.write(w.svc)
    assert "a fault in the signs" in Path(w.settings.status_dir, "status.json").read_text()


def test_a_search_that_does_not_get_round_is_told(w, monkeypatch):
    small_steps(w, monkeypatch, most=0)
    w.step()
    w.now += SV.SEARCH_LATE_S + 60
    w.step()
    w.svc.care()
    assert any("full search for wallets of the owners is slow" in t for t in w.said)


def test_every_connection_plans_each_query_for_its_own_values():
    from dtao_live.tests.pgtest import DSN
    if not DSN:
        pytest.skip("NOT TESTED: no Postgres (set DTAO_TEST_DSN)")
    s = Settings(dsn=DSN, secrets_dir="", endpoints=())
    for _ in range(2):                                                                   # a lost connection ends the process, and the new one comes through here too
        conn = SV.connect(s)
        assert conn.execute("SHOW plan_cache_mode").fetchone() == ("force_custom_plan",)
        conn.close()


def test_nobody_else_opens_a_connection():
    """only service.connect(): the setting above would be missing elsewhere. The loader and the migrations ask none of these queries, the program of the big moves sets it itself"""
    root = Path(SV.__file__).parent
    found = sorted(p.relative_to(root).as_posix() for p in root.rglob("*.py") if "psycopg.connect(" in p.read_text() and "/tests/" not in str(p))
    assert found == ["big_moves.py", "bootstrap.py", "db/load_archive.py", "db/migrate.py", "service.py"]


# ---- the miner deposits
def no_deposits(state):
    """from now on this node does not answer for the deposits; gives back what makes it answer again"""
    keys, asked = state.keys, []

    def lost(head):
        if head == TR.DEPOSITS:
            asked.append(head)
            raise ConnectionError("no answer")
        return keys(head)
    state.keys = lost
    return asked, lambda: setattr(state, "keys", keys)


def test_a_node_without_the_miner_deposits_does_not_hold_the_scores_when_another_one_has_them(w):
    w.state.deposits = {(1, 1001): 610 * RAO}
    w.nodes.nodes.append(LiveNode(w.chain, copy.copy(w.state), "backup"))
    w.svc.follower.decode = lambda link, _h, _spec, raw: link.sub().n2.records(int.from_bytes(raw[1:5], "little"))
    asked, _again = no_deposits(w.state)
    w.step(blocks=80, deep=True)
    st = w.svc.outcome.state
    assert asked and st.wallets[1, TR.ck(1001)].miner_deposit == 610 * RAO and "deposits" not in st.missing and w.nodes.active is w.node and w.view(1)[2] is not None


def test_when_no_node_reads_the_miner_deposits_the_last_settled_scores_stay_and_the_next_block_asks_again(w):
    w.step(blocks=80, deep=True)
    before, (_asked, again) = w.view(1), no_deposits(w.state)
    online = w.live()["block"]
    assert w.step(blocks=80, deep=True) is False and "miner deposits cannot be read at any node" in w.alerts.open()["events:read"].text
    assert w.view(1) == before and w.live()["block"] == online and w.svc.audit().ok and w.svc.blocked() is None
    again()
    w.step(blocks=80, deep=True)
    assert w.svc.outcome.state.wallets[1, TR.ck(1001)].miner_deposit == 0 and w.view(1)[2] is not None and w.view(1)[0] is not None


@pytest.mark.parametrize("fault", [KeyError("x"), TypeError("x"), ValueError("x")])
def test_deposits_in_another_form_do_not_end_the_pass(w, monkeypatch, fault):
    monkeypatch.setattr(CY, "read_deposits", lambda _r: (_ for _ in ()).throw(fault))
    keys = w.state.keys
    monkeypatch.setattr(w.state, "keys", lambda head: (_ for _ in ()).throw(ConnectionError("no answer")) if head == TR.DEPOSITS else keys(head))
    assert w.step(blocks=80, deep=True) is False and "miner deposits cannot be read at any node" in w.alerts.open()["events:read"].text


def test_the_clean_up_behind_an_audit_goes_on_between_the_scores(w, monkeypatch):
    """inside the audit it held everything up for 3 h 40"""
    for _ in range(4):
        assert w.step(blocks=60, seconds=720)
    svc = w.svc
    monkeypatch.setattr(SV, "KEEP_BLOCKS", 100)
    monkeypatch.setattr(SV, "CLEAN_S", -1.0)                       # one part in every pass
    count = lambda: w.svc.source.store.conn.execute("SELECT count(*) FROM score_read").fetchone()[0]  # noqa: E731
    before = count()
    assert svc.audit().ok and svc.clean_to is not None and count() == before             # nothing yet
    passes = 0
    while svc.clean_to is not None:
        svc.clean()
        passes += 1
        assert passes < 50
    assert passes > 3 and count() < before and w.step(blocks=60, seconds=720)


def test_a_clean_up_that_takes_too_long_stops_nothing(w):
    class Long(Exception):
        sqlstate = SV.TOO_LONG

    def steps():
        yield
        raise Long
    assert w.step()
    w.svc.clean_to = steps()
    w.svc.clean()
    assert w.svc.clean_to is None and any("clean-up" in t for t in w.said) and w.step(blocks=60, seconds=720)
    w.svc.clean_to = (1 / 0 for _ in range(1))                     # a fault of our own is not hidden
    with pytest.raises(ZeroDivisionError):
        w.svc.clean()


def test_the_audit_of_a_block_of_0_2_8_leaves_out_what_the_miner_deposit_decides(w):
    """after the update the last block has scores, but nobody read the deposits then"""
    w.step(blocks=80, deep=True)
    with as_owner(w.source.store.conn) as conn:
        conn.execute("UPDATE wallet_point SET miner_deposit = NULL")
    a = w.svc.audit()
    assert "scores" in a.done and "not compared, a read had failed: SN[1, 2" in a.done["scores"] and w.svc.blocked() is None
