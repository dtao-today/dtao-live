"""prices.json as the signpost (0.2.9): new every 30 s and right behind every live.json, and it tells the page how often to ask. Switched off = 0.2.8"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from dtao_live import publish
from dtao_live import service as SV
from dtao_live.settings import Settings
from dtao_live.tests.own_settings import load_in
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_price_step import PriceWorld


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    x = PriceWorld(connect(request.param), tmp_path)
    x.svc.prices.ask_s, x.svc.prices.price_s = 15, 30
    return x


def sent(w):
    """uploads of prices.json so far"""
    return w.source.store.conn.execute("SELECT count(*) FROM publish_log WHERE path = 'prices.json'").fetchone()[0]


def test_switched_off_the_file_is_that_of_0_2_8(w):
    w.svc.prices.ask_s = 0
    assert w.step() and w.svc.prices.once()
    assert set(w.prices()) == {"schema", "block", "time", "subnets", "live"} and not w.svc.prices.told.is_set()
    n, before = sent(w), w.prices()
    w.svc.prices.tell(before["live"] + 1)                                       # known, but no reason for an upload of its own
    assert not w.svc.prices.told.is_set() and not w.svc.prices.once() and sent(w) == n and w.prices() == before


def test_the_page_is_told_how_often_to_ask(w):
    assert w.step() and w.svc.prices.once()
    assert w.prices()["ask"] == 15 and w.prices()["live"] == w.live()["block"]


def test_a_new_live_json_is_named_at_once(w):
    """the prices went up 6 s ago and there is no newer block: the same prices again, with the new name"""
    p = w.svc.prices
    assert w.step() and p.once()
    old, n = w.prices(), sent(w)
    p.live = old["live"] - 5                                                     # as if a newer live.json had gone up since
    w.now += 6
    assert not p.once() and sent(w) == n                                         # nobody told it: nothing new, no upload
    p.tell(old["live"] + 3)
    calls = w.node.link().used()[0].total()
    assert p.once() and sent(w) == n + 1
    assert w.prices() == {**old, "live": old["live"] + 3} and not p.told.is_set()
    assert w.node.link().used()[0].total() - calls <= 2                          # the head and its number, no pools


def test_with_a_newer_block_the_prices_are_new_too(w):
    p = w.svc.prices
    assert w.step() and p.once()
    old, n = w.prices(), sent(w)
    w.chain.head += 1
    w.now += 12
    p.tell(old["live"] + 3)
    assert p.once() and sent(w) == n + 1 and w.prices()["block"] == old["block"] + 1 and w.prices()["live"] == old["live"] + 3


def test_every_upload_of_live_json_tells_it(w):
    p = w.svc.prices
    assert w.step() and p.told.is_set() and p.live == w.live()["block"]
    assert p.once() and not p.told.is_set()
    assert w.step(blocks=1, seconds=12, deep=True)                               # too early for another live.json: nothing to tell
    assert p.live < w.svc.outcome.block and not p.told.is_set()


def test_on_hold_nothing_goes_up_and_it_is_not_kept_for_later(w):
    p = w.svc.prices
    assert w.step() and p.once()
    n = sent(w)
    w.source.points.hold("audit", "a test", w.chain.head)
    p.tell(w.chain.head)
    assert not p.once() and sent(w) == n and not p.told.is_set()


def test_a_step_that_fails_is_made_again_at_the_normal_time(w):
    p = w.svc.prices
    assert w.step() and p.once()
    w.node.down = True
    p.tell(w.chain.head)
    assert not p.once() and not p.told.is_set() and p.note
    w.node.down = False
    w.chain.head += 3
    w.now += 36
    assert p.once() and w.prices()["live"] == p.live


def test_thirty_seconds_between_two_steps(w):
    p = w.svc.prices
    assert w.step() and p.once()
    n = sent(w)
    for _ in range(4):
        w.chain.head += 3
        w.now += 30
        p.live = (p.live or 0) + 1                                               # so that every file is another one
        assert p.once()
    assert sent(w) == n + 4


# ---- the thread
def test_the_thread_does_not_wait_for_its_turn(w, monkeypatch):
    p = w.svc.prices
    assert w.step() and p.once()
    p.price_s, seen, twice = 900, [], threading.Event()

    def once():
        seen.append(p.told.is_set())
        p.told.clear()
        if len(seen) == 2:
            twice.set()
        return True
    monkeypatch.setattr(p, "once", once)
    p.start()
    try:
        time.sleep(0.2)
        assert len(seen) == 1
        p.tell(w.chain.head + 1)
        assert twice.wait(5) and seen == [False, True]
    finally:
        t0 = time.monotonic()
        p.end()
    assert time.monotonic() - t0 < 2 and not p._thread.is_alive()


# ---- settings and cost
def config(tmp_path, *lines):
    f = tmp_path / "c.toml"
    f.write_text('dsn = "dbname=x host=/x"\n' + "\n".join(lines) + '\n[[endpoints]]\nname = "own"\nurl = "ws://127.0.0.1:9944"\n')
    return load_in(tmp_path, f)


def test_the_settings_and_their_limits(tmp_path):
    s = config(tmp_path)
    assert (s.page_ask_s, s.price_s) == (15, 30)
    assert config(tmp_path, "page_ask_s = 0", "price_s = 60").page_ask_s == 0
    assert config(tmp_path, "page_ask_s = 10").page_ask_s == 10 and config(tmp_path, "page_ask_s = 60").page_ask_s == 60
    for bad in ("page_ask_s = 9", "page_ask_s = 61", "page_ask_s = -1", "price_s = 29"):
        with pytest.raises(SystemExit, match="is outside"):
            config(tmp_path, bad)


def test_the_uploads_of_the_signpost_are_counted_before_the_subnet_files():
    s = Settings(dsn="x", secrets_dir="", endpoints=())
    assert SV.price_uploads_s(s) == 20                                           # every 30 s, and one behind each live.json of 60 s
    off = SimpleNamespace(price_s=60, page_ask_s=0, live_min_s=60)
    assert SV.price_uploads_s(off) == 60
    month = 30 * 86400.0
    assert publish.file_interval(172_900, 142, month, 300, 60, SV.price_uploads_s(s)) is None              # 129,600 + 43,200 belong to the two
    assert publish.file_interval(173_000, 142, month, 300, 60, SV.price_uploads_s(s)) is not None
