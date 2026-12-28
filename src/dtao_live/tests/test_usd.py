"""usd.py: the dollar price of TAO. Nothing that comes back may reach the page unchecked, slow down the prices or stay longer than 15 minutes, and the key goes to one address only"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
from dataclasses import replace
from types import SimpleNamespace

import pytest

from dtao_live import preflight
from dtao_live import service as SV
from dtao_live import usd as U
from dtao_live.price_step import PriceStep
from dtao_live.settings import Settings
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_price_step import PriceWorld

KEY, NOW = "CG-secretsecret", 1_798_276_428                                          # 26 Dec 2026, 09:13:48 UTC
RECORDED = ('{"network_lock_cost":250000000000,"block_number":9800000,"timestamp":"2026-12-26T09:13:48Z","current_price":172.62561234,"usd_quote":{"tvl":null,'
            '"price":172.62561234,"market_cap":2070000000.5,"last_updated":"2026-12-26T09:13:00.000Z","mcap_percent_change_7d_source":"CoinMarketCap"},'
            '"max_supply":21000000,"circulating_supply":12000000.25}')         # an invented answer in the form of theirs


def refused(code):
    return urllib.error.HTTPError("https://x.example", code, "secret words", {}, None)


class World:
    """three sources and a clock. A value is a price, raw bytes or an error"""
    def __init__(self, tmc=172.6, cg=172.0, chain=171.0, key=KEY):
        self.now, self.tmc, self.cg, self.feed, self.asked, self.moves, self.cg_at = float(NOW), tmc, cg, chain, [], True, None
        self.usd = U.UsdPrice(key, get=self.get, chain=self.chain if chain is not None else None, clock=lambda: self.now)

    def get(self, address, headers):
        name = U.MAIN if "taomarketcap" in address else U.SECOND
        self.asked.append(name)
        assert (KEY in str(headers)) == (name == U.SECOND) and KEY not in address
        says = self.tmc if name == U.MAIN else self.cg
        if isinstance(says, Exception):
            raise says
        if isinstance(says, bytes):
            return says
        if name == U.MAIN:
            return json.dumps({**json.loads(RECORDED), "current_price": says, "timestamp": str(self.now) if self.moves else "x"}).encode()
        return json.dumps({"bittensor": {"usd": says, "last_updated_at": int(self.now) - 40 if self.cg_at is None else self.cg_at}}).encode()

    def chain(self):
        self.asked.append(U.THIRD)
        if isinstance(self.feed, Exception):
            raise self.feed
        return self.now - 100, self.feed

    def go(self, minutes=0.5):
        for _ in range(int(minutes * 2)):
            self.usd.once()
            self.now += U.EVERY_S
        self.now -= U.EVERY_S
        out = self.shown()
        self.now += U.EVERY_S
        return out

    def shown(self):
        d = self.usd.doc().get("usd")
        return d and (d["sources"], d["tao"])


def test_the_recorded_answer():
    w = World(RECORDED.encode())
    assert w.usd.doc() == {} and w.usd.once()
    assert w.usd.doc() == {"usd": {"tao": 172.6256, "time": "2026-12-26T09:13:48Z", "sources": ["TaoMarketCap"]}}


def test_the_usual_day_asks_seldom_enough():
    w = World()
    assert w.go(24 * 60) == (["TaoMarketCap"], 172.6)
    n = {k: w.asked.count(k) for k in (U.MAIN, U.SECOND, U.THIRD)}
    assert 2800 <= n[U.MAIN] <= 2880 and 90 <= n[U.SECOND] <= 97 and n[U.THIRD] <= 1
    assert n[U.MAIN] * 31 < U.MONTH_MOST < 100_000 and 31 * 86_400 / U.INSTEAD_S < 10_000


@pytest.mark.parametrize("odd", ["172.5", 0, -5, float("nan"), float("inf"), None, True, [], {}, 2_000_000, 0.001, 10**400, b"", b"<html>secret words</html>", b"[]", b"null", b"{}",
                                 b'{"current_price":', b"\xff\xfe", b"9" * 70_000, OSError("secret words"), TimeoutError(), refused(429), refused(500), refused(302)])
def test_an_answer_that_is_none_changes_nothing_then_coingecko_steps_in(odd):
    w = World()
    w.go()
    w.tmc = odd
    assert w.go(5) == (["TaoMarketCap"], 172.6) and "secret" not in w.usd.note and KEY not in w.usd.note + repr(w.usd)
    assert w.go(10) == (["CoinGecko"], 172.0) and "secret" not in w.usd.note
    w.tmc = 173.0
    assert w.go(16) == (["TaoMarketCap"], 173.0)                                     # after the longest pause it is back


def test_too_many_requests_slow_it_down():
    w = World(tmc=refused(429))
    w.go(60)
    assert w.asked.count(U.MAIN) <= 8 and w.usd.note.endswith("HTTPError 429")
    w.tmc, n = 172.6, len(w.asked)
    w.go(20)
    assert w.shown() == (["TaoMarketCap"], 172.6) and w.asked[n:].count(U.MAIN) >= 9 and w.usd._pause == U.EVERY_S


def test_an_answer_that_stands_still():
    w = World()
    w.moves = False
    assert w.go(10) == (["TaoMarketCap"], 172.6)
    assert w.go(12) == (["CoinGecko"], 172.0) and "same answer" in w.usd.note
    w.tmc = 172.7                                                                    # the price alone is enough
    assert w.go() == (["TaoMarketCap"], 172.7)


def test_a_wrong_price_is_kept_out_and_a_real_jump_comes_through():
    w = World(chain=None)
    w.go(3)
    w.tmc = 190.0                                                                    # 10% off, CoinGecko does not have it
    assert w.go() == (["TaoMarketCap"], 172.6) and "not used" in w.usd.note
    assert w.go() == (["CoinGecko"], 172.0)
    w.tmc = 172.8
    assert w.go() == (["TaoMarketCap"], 172.8)
    w.go(2)
    w.tmc = w.cg = 190.0                                                             # both have it: at once
    assert w.go() == (["TaoMarketCap"], 190.0)


def test_two_of_three_decide():
    w = World(cg=250.0)                                                              # CoinGecko is wrong
    assert w.go(30) == (["TaoMarketCap"], 172.6)
    w = World(tmc=100.0)                                                             # TaoMarketCap is, from the start
    assert w.go(5) == (["CoinGecko"], 172.0)


def test_coingecko_is_not_asked_all_the_time_while_they_differ():
    w = World(tmc=200.0, chain=None)
    w.go(60)
    assert w.asked.count(U.SECOND) <= 61 and w.shown() == (["CoinGecko"], 172.0)


def test_the_chain_is_the_third():
    w = World(tmc=OSError(), cg=OSError())
    assert w.go(3) == (["Bittensor chain"], 171.0) and w.usd.doc()["usd"]["time"] == "2026-12-26T09:12:08Z"
    w.feed = OSError()
    assert w.go(20) is None and w.usd.note
    w.tmc = 172.6
    assert w.go(16) == (["TaoMarketCap"], 172.6)


def test_alone_without_a_key_and_without_a_node():
    w = World(chain=None, key="")
    assert w.go() == (["TaoMarketCap"], 172.6)
    w.tmc = 190.0
    assert w.go(4) == (["TaoMarketCap"], 172.6)
    assert w.go(2) == (["TaoMarketCap"], 190.0)                                      # five minutes long the same: it is so
    w.tmc = OSError()
    w.go(10)
    assert w.go(6) is None


@pytest.mark.parametrize("at", [NOW - U.MAX_AGE_S - 1, NOW + U.AHEAD_S + 1, 0, "2026", 1.5, True, None])
def test_an_old_price_or_a_wrong_time_of_coingecko(at):
    w = World(tmc=OSError(), chain=None)
    w.cg = json.dumps({"bittensor": {"usd": 5, "last_updated_at": at}}).encode()
    assert w.go() is None


def test_the_month_is_counted_and_a_restart_makes_no_room():
    w = World()
    w.usd.once()
    used = w.usd._month[1]
    assert used == int((25 * 86_400 + 9 * 3600 + 13 * 60 + 48) / U.EVERY_S) + 1
    w.usd._month = w.usd._month[0], U.MONTH_MOST
    n = w.asked.count(U.MAIN)
    assert w.go(20) == (["CoinGecko"], 172.0) and w.asked.count(U.MAIN) == n and "this month" in w.usd.note
    w.now += 6 * 86_400
    assert w.go() == (["TaoMarketCap"], 172.6) and w.usd._month == ((2027, 1), 1)


def test_the_clock_was_set_back():
    w = World()
    w.go(5)
    w.now -= 3600
    assert w.shown() is None and w.go(2) == (["TaoMarketCap"], 172.6)


def test_the_feed_of_the_chain():
    link = SimpleNamespace(rpc=lambda what, *_a: "0x" + "11" * 32 if "head" in what and "header" not in what else {"number": hex(9_805_998)},
                           do=lambda _w, fn, *_a: fn(SimpleNamespace(query=lambda *_a, **_k: SimpleNamespace(value={"accepted": 148584853315, "feed": 172920000000, "fed_at": 9_805_978}))))
    read = U.from_chain(SimpleNamespace(active=SimpleNamespace(link=lambda: link)), lambda: 1000.0)
    assert read() == (1000.0 - 20 * 12, 172.92)
    with pytest.raises(LookupError):
        U.from_chain(SimpleNamespace(active=None))()


# ---- the request itself
class Answer:
    """an http answer that comes in pieces"""
    def __init__(self, pieces, wait=0.0):
        self.pieces, self.wait = iter(pieces), wait

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def read1(self, _n):
        time.sleep(self.wait)
        return next(self.pieces, b"")


def test_no_redirect_no_long_answer_and_nothing_about_us(monkeypatch):
    seen, pieces, wait = [], [b"x" * 10], [0.0]

    class Opener:
        def __init__(self, handler):
            assert handler is U._Stay

        def open(self, req, timeout):
            seen.append((req.full_url, dict(req.header_items()), timeout))
            return Answer(pieces, wait[0])
    monkeypatch.setattr(U.urllib.request, "build_opener", Opener)
    assert U.fetch(U.ADDRESS[U.MAIN], {}) == b"x" * 10
    assert seen[0] == ("https://api.taomarketcap.com/public/v1/market/market-data/", {"Accept": "application/json", "User-agent": "price-reader/1.0"}, U.TIMEOUT_S)
    assert U.ADDRESS[U.SECOND].startswith("https://api.coingecko.com/")
    pieces = [b"x" * 8192] * 1000
    assert U.MOST < len(U.fetch(U.ADDRESS[U.MAIN], {})) <= U.MOST + 8192
    assert U._Stay().redirect_request(None, None, 302, "", {}, "https://elsewhere.example") is None         # urllib then raises the 302 as an error
    monkeypatch.setattr(U, "WHOLE_S", 0.1)
    pieces, wait[0] = [b" "] * 1000, 0.02
    t = time.monotonic()
    with pytest.raises(TimeoutError):                                              # one byte at a time
        U.fetch(U.ADDRESS[U.MAIN], {})
    assert time.monotonic() - t < 1


# ---- beside the prices
@pytest.fixture(params=BOTH)
def p(request, tmp_path):
    return PriceWorld(connect(request.param), tmp_path)


def test_in_prices_json_and_out_again(p):
    w = World()
    w.usd.once()
    assert p.step()
    p.svc.prices.usd, p.svc.prices.ask_s = w.usd.doc, 15
    assert p.svc.prices.once() and p.prices()["usd"]["tao"] == 172.6 and "usd" not in p.live()
    w.now += U.MAX_AGE_S + 1
    p.svc.prices.tell(p.prices()["live"] + 1)
    p.now += 6
    assert p.svc.prices.once() and "usd" not in p.prices()                         # the same block again, and the old price is not carried along


def test_with_and_without_a_key(p, tmp_path):
    s = Settings(dsn="host=/x", secrets_dir=str(tmp_path), endpoints=())
    assert SV.make_usd(replace(s, usd_price=False)) is None and SV.make_usd(s).others == [] and [o.name for o in SV.make_usd(s, p.nodes).others] == [U.THIRD]
    (tmp_path / s.usd_key_file).write_text("")                                     # as the installer makes it
    assert SV.make_usd(s).key == "" and preflight.dollar(s).mark == preflight.LATER
    (tmp_path / s.usd_key_file).write_text(KEY + "\n")
    assert SV.make_usd(s).key == KEY and [o.name for o in SV.make_usd(s, p.nodes).others] == [U.SECOND, U.THIRD]
    said = preflight.dollar(s)
    assert said.mark == preflight.OK and KEY not in said.text
    assert p.svc.usd is None and p.step() and p.svc.prices.once() and "usd" not in p.prices() and PriceStep(p.nodes, None).usd() == {}


def test_a_hanging_answer_holds_up_neither_the_prices_nor_the_stop():
    hang, w = threading.Event(), World()
    w.usd.get = lambda *_a: hang.wait(30) and b""
    w.usd.start()
    t = time.monotonic()
    assert w.usd.doc() == {}
    w.usd.end()
    assert time.monotonic() - t < 1 and w.usd._thread.daemon
    hang.set()
