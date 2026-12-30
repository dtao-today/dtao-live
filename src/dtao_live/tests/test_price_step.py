"""prices.json: every minute, beside the score cycle, with the numbers live.json has at the same block."""
from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime

import pytest

from dtao_live import price_step as PS
from dtao_live import publish, status_page
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.model import SubnetId
from dtao_live.price_step import PriceStep
from dtao_live.reads import ReadError, key_netuid
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, another, connect
from dtao_live.tests.test_service import REG, Sent, World

RAO = TR.RAO


class PriceWorld(World):
    def __init__(self, conn, folder, **k):
        super().__init__(conn, folder, **k)
        self.now = 1_700_000_000.0 + 12 * self.chain.head                         # the fake chain's own clock
        self.reg, table = {}, self.state.table

        def more(block):
            return table(block) | {key_netuid("SubtensorModule", "NetworkRegisteredAt", n): TR.u64(b) for n, b in self.reg.items()}
        self.state.table = more
        self.uploads, self.made = Sent(self), []

        def own():
            points = Points(EventStore(another(conn)))
            self.made.append(points.conn)
            return points, publish.Publisher(publish.FolderSink(self.out), self.uploads)
        self.svc.prices = PriceStep(self.nodes, own, clock=lambda: self.now)

    def minute(self, blocks=5):
        self.chain.head += blocks
        self.now += max(60, 12 * blocks)
        return self.svc.prices.once()

    def prices(self):
        return json.loads((self.out / "prices.json").read_text())

    def no_trade(self, n):
        """SN n does not trade yet: no activation, no alpha outside, but a price"""
        self.state.act[n] = None
        self.state.pool[n] = dict(tao=5_000 * RAO, a_in=100_000 * RAO, a_out=0, burned=None, protocol=None)


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    return PriceWorld(connect(request.param), tmp_path)


def dear(w, monkeypatch, rao):
    """the chain's price of every subnet from now on"""
    from dtao_live import reads
    monkeypatch.setattr(reads, "read_prices", lambda r, netuids: dict.fromkeys(netuids, rao))


# ---- content
def test_at_one_block_both_files_say_the_same(w):
    w.no_trade(3)
    w.svc.first_prices = {"3": {"reg": REG, "30": 40_000_000, "180": 30_000_000, "start": {"30": w.chain.head + 10 - 216_000, "180": w.chain.head + 10 - 1_296_000}}}
    assert w.step()
    assert w.svc.prices.once()
    live, prices = w.live(), w.prices()
    assert prices["schema"] == "dtao-prices/1" and prices["block"] == live["block"] == w.chain.head and set(prices["subnets"]) == set(live["subnets"])
    for n, x in prices["subnets"].items():
        show = live["subnets"][n]["show"]
        assert (x["reg"], x["pr"], x["mc"], x["ch"], x["d"]) == (live["subnets"][n]["reg"], show["pr"], show["mc"], show["ch"], show["d"]), n
    assert prices["time"] == datetime.fromtimestamp(w.now, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert prices["subnets"]["3"]["pr"] == "0.0500" and prices["subnets"]["3"]["ch"]["30"] and prices["subnets"]["1"]["ch"]["30"]


def test_the_price_goes_on_and_the_scores_stay_at_their_block(w, monkeypatch):
    assert w.step() and w.svc.prices.once()
    old, before = w.live(), w.prices()
    dear(w, monkeypatch, 100_000_000)
    w.state.pool[1]["a_out"] = 2_000_000 * RAO                                  # twice the alpha outside: the market cap takes it from the same block
    assert w.minute()
    now = w.prices()
    assert w.live() == old and now["block"] == old["block"] + 5
    assert now["subnets"]["2"]["k"][0] == pytest.approx(2 * before["subnets"]["2"]["k"][0]) and now["subnets"]["1"]["k"][0] == pytest.approx(4 * before["subnets"]["1"]["k"][0])
    assert now["subnets"]["1"]["ch"]["30"] != before["subnets"]["1"]["ch"]["30"]


def test_a_pool_that_was_not_read_has_no_price_and_never_the_old_one(w):
    assert w.step() and w.svc.prices.once()
    w.state.pool[2]["tao"] = 0                                                  # cannot be: a read that went wrong
    assert w.minute()
    x = w.prices()["subnets"]
    assert x["2"]["k"] == [None, None, None] and x["1"]["k"][0] is not None and "1 pools not read" in w.svc.prices.note


def test_many_unread_pools_are_not_published(w):
    assert w.step() and w.svc.prices.once()
    old = w.prices()
    for n in (1, 2, 3):
        w.state.pool[n]["tao"] = 0
    assert not w.minute() and w.prices() == old and "3 of 6 subnets" in w.svc.prices.note


def test_a_number_that_was_given_to_another_subnet_is_left_out(w):
    assert w.step()
    w.reg[2] = w.chain.head + 1
    assert w.minute() and set(w.prices()["subnets"]) == {"1", "3", "4", "5", "6"}


def test_without_a_score_block_for_two_hours_there_is_no_price_change(w):
    assert w.step() and w.minute(blocks=PS.BASIS_MAX - 5)
    assert w.prices()["subnets"]["1"]["ch"]["30"] is not None
    assert w.minute(blocks=20)
    x = w.prices()["subnets"]["1"]
    assert x["k"][0] is not None and x["k"][1:] == [None, None]


# ---- when nothing may go out
def test_a_hold_stops_prices_and_a_hold_of_the_scores_does_not(w):
    assert w.step() and w.svc.prices.once()
    old = w.prices()
    w.source.points.hold("audit", "a wrong value", w.chain.head)
    assert not w.minute() and w.prices() == old and "on hold: audit" in w.svc.prices.note
    w.now += 3600
    w.chain.head += 300
    assert not w.svc.prices.once() and w.svc.prices.problem() is None            # the hold has its own message
    w.source.points.release("audit", "test")
    w.source.points.hold("scores", "a test", w.chain.head)
    assert w.minute() and w.prices()["block"] == w.chain.head


def test_what_stops_live_json_stops_prices_too(w):
    assert w.step() and w.svc.prices.once()
    w.svc.prices.blocked = "4 of 6 subnets have a problem at once"
    assert not w.minute() and "4 of 6 subnets" in w.svc.prices.note


def test_the_cycle_tells_why_nothing_may_go_out(w, monkeypatch):
    monkeypatch.setattr(w.svc, "blocked", lambda: "too many")
    assert w.step() and w.svc.prices.blocked == "too many" and w.svc.prices.basis is not None


def test_publish_prices_false_switches_it_off(w):
    assert w.step()
    w.svc.prices.allowed = False
    assert not w.minute() and not (w.out / "prices.json").exists() and w.svc.prices.problem() is None


def test_unpublish_covers_it(w):
    assert w.step() and w.svc.prices.once()
    w.uploads.rows |= w.svc.publisher.history.rows
    assert "prices.json" in publish.Publisher(publish.FolderSink(w.out), w.uploads).off() and w.prices() == publish.OFF


def test_a_node_address_never_goes_out(w, monkeypatch):
    from dtao_live.pages import live
    from dtao_live import redact
    monkeypatch.setattr(redact, "_known", set())
    redact.remember("wss://node.example/secret-key-1234567890")
    monkeypatch.setattr(live, "prices_doc", lambda block, at, rows, _live: {"block": block, "time": "", "x": "wss://node.example/secret-key-1234567890"})
    assert w.step() and w.svc.prices.once() and "secret-key" not in (w.out / "prices.json").read_text()


# ---- faults
def test_a_failed_step_harms_nothing_and_is_told_after_15_minutes(w, monkeypatch):
    assert w.step() and w.svc.prices.once()
    monkeypatch.setattr(PS, "read_step", lambda *_a: (_ for _ in ()).throw(RuntimeError("broken")))
    for _ in range(14):
        assert not w.minute()
    assert w.step(blocks=1, seconds=12) and w.svc.prices.problem() is None and w.live()["block"] == w.chain.head
    w.svc.resources()
    assert not [t for t in w.said if "prices" in t]
    w.minute()
    w.svc.resources()
    said = [t for t in w.said if "No new prices for 15 minutes" in t]
    assert len(said) == 1 and "broken" in said[0]
    monkeypatch.undo()
    assert w.minute() and w.svc.prices.problem() is None


def test_a_silent_node_is_given_up_after_seconds(w, monkeypatch):
    """a request may wait 60 s and is tried again: a step would take minutes, while the main loop has changed to another node long ago"""
    from dtao_live import nodes
    seen, real = [], PS.read_step
    monkeypatch.setattr(PS, "pin", lambda *a, real=PS.pin: seen.append(nodes._patience.wait) or real(*a))
    monkeypatch.setattr(PS, "read_step", lambda *a: seen.append(nodes._patience.wait) or real(*a))
    assert w.step() and w.svc.prices.once() and seen == [nodes.POLL_WAIT] * 2 and nodes._patience.wait is None


def test_no_new_block_and_an_old_block_are_faults(w):
    assert w.step() and w.svc.prices.once()
    assert not w.minute(blocks=0) and "no block after" in w.svc.prices.note
    w.now += 1200
    assert not w.minute() and "21 minutes old" in w.svc.prices.note
    w.now -= 2400
    assert not w.minute() and "clock" in w.svc.prices.note


def test_a_lost_database_connection_is_opened_again(w):
    assert w.step() and w.svc.prices.once()
    w.made[-1].close()                                                          # the server ended it
    assert not w.minute() and w.minute() and len(w.made) == 2
    assert w.step() and w.live()["block"] == w.chain.head                       # the connection of the main loop is another one


def test_the_text_of_a_fault_shows_no_address(w, monkeypatch, caplog):
    from dtao_live import redact
    monkeypatch.setattr(redact, "_known", set())
    redact.remember("wss://node.example/secret-key-1234567890")
    assert w.step()
    for fault in (RuntimeError, ReadError):
        monkeypatch.setattr(PS, "read_step", lambda *_a, fault=fault: (_ for _ in ()).throw(fault("no answer from wss://node.example/secret-key-1234567890 and wss://other.example/another-key")))
        assert not w.minute() and "no answer" in w.svc.prices.note
        page = json.dumps(status_page.collect(w.svc))
        for text in (w.svc.prices.note, page, caplog.text.split("Traceback")[0]):
            assert "secret-key" not in text and "another-key" not in text, text
    monkeypatch.undo()
    w.svc.prices.blocked = "wss://other.example/another-key is wrong"
    assert not w.minute() and "another-key" not in w.svc.prices.note


# ---- the end of the service, and the two writers
def test_a_stop_ends_the_thread_at_once_while_it_waits(w):
    assert w.step()
    w.svc.prices.start()
    t0 = time.monotonic()
    w.svc.prices.end()
    assert time.monotonic() - t0 < 5 and not w.svc.prices._thread.is_alive()


def test_a_step_that_hangs_does_not_hold_up_the_stop_and_uploads_nothing_after_it(w, monkeypatch):
    assert w.step() and w.svc.prices.once()
    old, inside, go = w.prices(), threading.Event(), threading.Event()
    real = PS.read_step

    def slow(*a):
        inside.set()
        go.wait(30)
        return real(*a)
    monkeypatch.setattr(PS, "read_step", slow)
    monkeypatch.setattr(PS, "JOIN_S", 0.2)
    w.chain.head += 5
    w.now += 60
    p = w.svc.prices
    p.start()
    assert inside.wait(10)
    t0 = time.monotonic()
    p.end()
    assert time.monotonic() - t0 < 2 and p._thread.is_alive() and p._thread.daemon                # the process can end: nobody waits for this thread
    go.set()
    p._thread.join(10)
    assert not p._thread.is_alive() and w.prices() == old and "stopped" in p.note


def test_the_loop_ends_the_thread_also_when_it_crashes(w, monkeypatch):
    monkeypatch.setattr(w.svc, "pass_once", lambda: (_ for _ in ()).throw(RuntimeError("crash")))
    with pytest.raises(RuntimeError, match="crash"):
        w.svc.run(lambda _s: None)
    assert w.svc.prices.stop.is_set() and not w.svc.prices._thread.is_alive()


def test_nothing_ends_the_thread_but_a_stop(w, monkeypatch):
    """a missing secret file raises SystemExit: in a thread that would be a silent end"""
    w.svc.prices.basis = object()
    monkeypatch.setattr(w.svc.prices, "publisher", lambda: (_ for _ in ()).throw(SystemExit("STOP: secret file x")))
    assert not w.svc.prices.once() and "secret file x" in w.svc.prices.note


def test_a_broken_connection_is_closed_before_a_new_one(w):
    assert w.step() and w.svc.prices.once()
    closed = []

    class Dead:
        conn = type("C", (), {"close": lambda _s: closed.append(1)})()

        def open_holds(self):
            raise ConnectionError("gone")
    w.svc.prices._open = Dead(), None
    assert not w.minute() and closed == [1] and w.svc.prices._open is None and w.minute()


def test_a_late_step_never_puts_an_older_block_over_a_newer_one(w):
    assert w.step() and w.minute()
    new, out = w.prices(), publish.Publisher(publish.FolderSink(w.out), w.uploads)
    w.now += 60
    r = out.publish_prices({**new, "block": new["block"] - 3}, 60)
    assert "older than the published" in r.failed["prices.json"] and w.prices() == new


# ---- how often, and what it costs
def test_longs_that_do_not_add_up_cost_one_market_cap_and_no_price(w):
    """one subnet's total stopped prices.json for all"""
    w.state.buys = [(1, 1001, 10_000 * RAO, 1_000 * RAO, 5_000 * RAO)]
    w.state.lift_off = 1
    w.step(deep=True)
    assert w.minute()
    p, live = w.prices()["subnets"], w.live()["subnets"]
    assert p["1"]["mc"] == "pending" and p["1"]["k"][0] is None and p["1"]["pr"] == p["1"]["pr"].strip() != "pending" and p["1"]["ch"]["30"] == p["2"]["ch"]["30"]
    assert "pending" not in (p["2"]["mc"], p["2"]["pr"]) and live["1"]["mcap"] is None and live["1"]["price"] and live["2"]["mcap"]
    w.svc.care()
    assert w.svc.blocked() is None and (text := w.alerts.memory.all()["lent"].text).endswith("not known: SN1") and "on 1 subnet(s)" in text


def test_no_share_of_a_circulating_alpha_that_is_not_known(w, monkeypatch):
    """"+ 15.0% unlocked" and a hint of 5.0% beside a lock of 5.3%: shares with the lent alpha still in them. The score and its lock stay"""
    monkeypatch.setattr("dtao_live.score.NEW_DAYS", 0)
    w.state.buys = [(1, 1001, 10_000 * RAO, 1_000 * RAO, 5_000 * RAO)]
    w.step(deep=True)
    good = w.show(1)
    assert good["v"]["L"]["lk"][2].endswith("unlocked") and "pending" not in good["v"]["L"]["lk"][2] and good["mc"] != "pending"
    lock = [h for h in good["h"] if "|" in h or h != "?"]
    w.state.lift_off = 1
    w.step(seconds=700)
    now = w.show(1)
    assert now["v"]["L"]["lk"][0] == good["v"]["L"]["lk"][0] and now["v"]["L"]["lk"][2] == "+ pending unlocked" and now["mc"] == "pending" and now["pr"] == good["pr"]
    changed = [i for i, (x, y) in enumerate(zip(good["h"], now["h"], strict=True)) if x != y]
    assert lock and any(now["h"][i] == "?" for i in changed), (good["h"], now["h"])
    assert w.show(2)["v"]["L"]["lk"][2] == w.show(2)["v"]["L"]["lk"][2] and "pending" not in w.show(2)["v"]["L"]["lk"][2]


def test_the_market_cap_of_the_price_step_is_that_of_the_score_with_an_open_buy_long(w):
    w.step(deep=True)
    before = w.live()["subnets"]["1"]["mcap"]
    w.state.buys = [(1, 1001, 40_000 * RAO, 1_000 * RAO, 3_000 * RAO)]
    w.step(deep=True)
    assert w.minute() and w.prices()["subnets"]["1"]["mc"] == w.show(1)["mc"] != "pending"
    assert w.live()["subnets"]["1"]["mcap"] < before and w.svc.audit().ok


def test_pledged_locks_that_are_not_read_hold_only_the_market_caps_with_a_buy_long(w, monkeypatch):
    w.state.buys = [(1, 1001, 40_000 * RAO, 1_000 * RAO, 3_000 * RAO)]
    w.step(deep=True)
    monkeypatch.setattr(PS, "pledged_now", lambda _r: (_ for _ in ()).throw(ReadError("no answer")))
    assert w.minute()
    p = w.prices()["subnets"]
    assert p["1"]["mc"] == "pending" and p["1"]["pr"] != "pending" and "pending" not in (p["2"]["mc"], p["2"]["pr"])


def test_longs_that_are_not_read_at_all_stop_no_price(w):
    w.state.buys = [(1, 1001, 10_000 * RAO, 1_000 * RAO, 5_000 * RAO)]
    w.step(deep=True)
    assert w.minute()
    before = w.prices()["subnets"]
    w.state.lost = {"BuyLongPositions"}
    assert w.minute()
    p = w.prices()["subnets"]
    assert {x["mc"] for x in p.values()} == {"pending"} and {n: x["pr"] for n, x in p.items()} == {n: x["pr"] for n, x in before.items()}
    before = w.live()
    assert not w.step() and w.svc.blocked() is None and w.live() == before, "no new score without them: the last ones stay, with their block and their market cap"
    w.state.lost = set()
    assert w.minute() and w.step() and w.live()["block"] > before["block"]


def test_a_step_is_a_handful_of_node_calls(w):
    w.no_trade(3)
    assert w.step() and w.svc.prices.once()
    link = w.node.link()
    before = link.used()[0]
    assert w.minute()
    more = link.used()[0] - before
    assert sum(more.values()) <= 8, more                                        # head, its header, all values, the zeros again, the prices, the open longs and their total


def test_the_paid_node_is_asked_every_two_minutes(w):
    p = w.svc.prices
    w.nodes.poll()
    assert p.every() == 60
    w.node.external = True
    assert p.every() == 120
    p.price_s = 300
    assert p.every() == 300


def test_the_uploads_of_prices_come_before_the_subnet_files():
    month = 30 * 86400.0
    assert publish.file_interval(1_000_000, 142, month, 300, 120, 60) == 300
    assert publish.file_interval(64_900, 142, month, 300, 120, 60) is None              # 21,600 + 43,200 are kept for live.json and prices.json
    assert publish.file_interval(64_900, 142, month, 300, 120) is not None


# ---- the thread
def test_a_long_cycle_does_not_hold_up_the_prices(w, monkeypatch):
    """the main loop sits in a cycle; the thread goes on with a connection of its own to node and database"""
    assert w.step()
    p = w.svc.prices
    w.nodes.poll()
    me, seen, enough = threading.get_ident(), [], threading.Event()
    real = p.once

    def once():
        w.chain.head += 5
        w.now += 60
        seen.append((threading.get_ident(), real(), p.note))
        if len(seen) >= 3:
            enough.set()
        return True
    monkeypatch.setattr(p, "once", once)
    monkeypatch.setattr(p, "every", lambda: 0)
    p.start()
    assert enough.wait(30)                                                      # the main thread does nothing else here: a cycle of any length
    p.end()
    assert not p._thread.is_alive() and all(ok for _i, ok, _n in seen), seen
    assert {i for i, _ok, _n in seen} == {p._thread.ident} != {me}


def test_before_the_first_score_block_it_waits(w):
    assert not w.svc.prices.once() and not (w.out / "prices.json").exists() and w.svc.prices.problem() is None


def test_the_service_builds_it_with_its_own_connection(monkeypatch, tmp_path):
    from dtao_live import service as SV
    from dtao_live.settings import Settings
    made = []
    monkeypatch.setattr(SV, "connect", lambda s: made.append(s) or type("C", (), {"execute": lambda _s, sql, *_a: made.append(sql) or type("R", (), {"fetchone": lambda _r: None})()})())
    s = Settings(dsn="host=/x", secrets_dir="", endpoints=(), publish_prices=False)
    p = SV.make_prices(s, None, publish.FolderSink(tmp_path))
    assert made == [] and p.allowed                                              # a dry run writes the file; the connection is made in the thread
    points, out = p.publisher()
    assert made[0] is s and "statement_timeout" in made[1] and points.conn is not None and out.sink.mode == "dry"
    assert not any("DISTINCT" in x for x in made[1:]), "the whole log of uploads is not read for one file"
    blob = SV.make_prices(s, None, type("B", (), {"mode": "blob"})())
    assert not blob.allowed


def test_a_subnet_that_starts_to_trade_since_the_last_cycle_has_no_guess(w):
    w.no_trade(3)
    assert w.step()
    w.state.act[3] = w.chain.head
    w.state.pool[3]["a_out"] = 10 * RAO
    assert w.minute()
    x = w.prices()["subnets"]["3"]
    assert x["k"][0] is not None and x["reg"] == REG and SubnetId(3, REG) in w.svc.prices.basis.sids.values()




def test_a_long_catch_up_before_the_first_score_is_no_missing_price(w):
    assert not w.svc.prices.once()
    w.now += 1500
    assert not w.svc.prices.once()
    w.svc.prices.basis = object()
    assert w.svc.prices.problem() is None
