"""The subnet files: how often they are uploaded, the monthly limit, and what live.json says about them."""
from __future__ import annotations

import json
import threading
from datetime import UTC, datetime

from dtao_live import publish as P

MONTH = 31 * 86400


class History:
    def __init__(self):
        self.now, self.rows, self.count = 0.0, {}, 0

    def last_published(self, _mode):
        return {p: (s, self.now - t, b) for p, (s, t, b) in self.rows.items()}

    def log_publish(self, path, sha, _size, block, _mode):
        self.rows[path] = (sha, self.now, block)
        self.count += 1


def sub(n, block, text="a"):
    return {"schema": P.SCHEMA, "block": block, "time": f"T{block}", "netuid": n, "reg": 10, "html": f"<div>{text}</div>"}


def live(block):
    return {"schema": P.SCHEMA, "block": block, "time": f"T{block}", "subnets": {}}


def publisher(tmp_path, h, **k):
    return P.Publisher(P.FolderSink(tmp_path), h, detail_min_s=300, **k)


# ---- how often
def test_five_minutes_as_long_as_the_month_can_be_finished_at_fifteen():
    need = 142 * (MONTH / 900 + 2) + MONTH / 120                            # every file every 15 minutes and two rounds to spare, live.json every 2
    assert P.file_interval(need + 1, 142, MONTH, 300, 120) == 300
    assert P.file_interval(need - 1, 142, MONTH, 300, 120) == 900
    assert P.file_interval(142 + MONTH / 120, 142, MONTH, 300, 120) is None       # what is left belongs to live.json
    assert P.file_interval(10**9, 142, MONTH, 1200, 120) == 1200            # never more often than the setting


def test_the_worst_month_stays_inside_the_limit():
    """every file of 142 subnets changes at every update, 31 days, 1,000,000 uploads"""
    for files in (142, 200, 256):
        left, t, fast, stops = 1_000_000.0, 0.0, 0.0, 0
        while t < MONTH:
            every = P.file_interval(left, files, MONTH - t, 300, 120)
            stops += every is None
            step = every or 900
            fast += step if every == 300 else 0
            left -= (files if every else 0) + step / 120
            t += step
        assert left >= 0 and stops * 900 <= 3600, (files, left, stops)
        if files == 142:
            assert 19 < fast / 86400 < 21.5                                  # 5 minutes for about 20 days, then 15


def test_rest_of_the_month():
    assert P.month_left(datetime(2026, 12, 31, 23, 0, tzinfo=UTC)) == 3600 and P.month_left(datetime(2027, 2, 1, tzinfo=UTC)) == 28 * 86400


# ---- what is sent, what live.json says
def test_only_changed_files_are_sent_and_the_pointer_follows(tmp_path):
    h = History()
    p = publisher(tmp_path, h)
    r = p.publish_files({1: sub(1, 100), 2: sub(2, 100)})
    assert sorted(r.sent) == ["sn/1.json", "sn/2.json"] and p.pointers()[1].block == 100
    v = p.pointers()[1].v
    h.now = 300
    r = p.publish_files({1: sub(1, 125), 2: sub(2, 125, "b")})
    assert r.sent == ["sn/2.json"] and r.waiting == 0
    assert p.pointers()[1] == P.Pointer(v, 125)                              # looked at again at 125: nothing new
    assert p.pointers()[2].block == 125 and p.pointers()[2].v != v and len(v) == 12


def test_a_change_that_waits_keeps_the_block_of_what_is_online(tmp_path):
    h = History()
    p = publisher(tmp_path, h)
    p.publish_files({1: sub(1, 100)})
    h.now = 120
    r = p.publish_files({1: sub(1, 110, "b")})
    assert r.sent == [] and r.waiting == 1 and p.pointers()[1].block == 100
    h.now = 300
    assert p.publish_files({1: sub(1, 125, "b")}).sent == ["sn/1.json"] and p.pointers()[1].block == 125


def test_at_the_limit_no_file_goes_and_live_json_does(tmp_path):
    h = History()
    p = publisher(tmp_path, h, puts_left=lambda: 5, month_s=lambda: 86400.0)
    r = p.publish_files({1: sub(1, 100)})
    assert r.sent == [] and r.waiting == 1 and p.pointers() == {}
    assert p.publish(live(100), {}).sent == [P.LIVE]


def test_the_interval_that_counts_now_is_known(tmp_path):
    left = [10**9]
    p = publisher(tmp_path, History(), puts_left=lambda: left[0], month_s=lambda: float(MONTH))
    p.publish_files({n: sub(n, 100) for n in range(1, 143)})
    assert p.every() == 300
    left[0] = 300_000
    assert p.every() == 900
    left[0] = 0
    assert p.every() is None


def test_the_bars_alone_are_no_change(tmp_path):
    h = History()
    p = publisher(tmp_path, h)
    one = sub(1, 100) | {"html": '<i style="flex-grow:87730"></i><b>88kα</b>'}
    p.publish_files({1: one})
    h.now = 300
    assert p.publish_files({1: one | {"block": 125, "html": one["html"].replace("87730", "87740")}}).sent == []
    h.now = 600
    assert p.publish_files({1: one | {"block": 150, "html": one["html"].replace("88kα", "89kα")}}).sent == ["sn/1.json"]


def test_after_a_restart_the_pointers_come_from_the_log(tmp_path):
    h = History()
    publisher(tmp_path, h).publish_files({1: sub(1, 100)})
    again = publisher(tmp_path, h)
    assert again.pointers()[1].block == 100 and again.pointers()[1].v == P.content_hash(sub(1, 100))[:12]
    again.off()
    assert json.loads((tmp_path / "sn/1.json").read_text()) == P.OFF
    assert again.pointers() == {} and publisher(tmp_path, h).pointers() == {}


def test_an_older_block_and_a_failed_upload_change_nothing(tmp_path):
    h = History()

    class Broken(P.FolderSink):
        broken = False

        def put(self, path, body, max_age):
            if self.broken:
                raise P.PublishError("HTTP 500")
            super().put(path, body, max_age)
    sink = Broken(tmp_path)
    p = P.Publisher(sink, h, detail_min_s=300)
    p.publish_files({1: sub(1, 200)})
    h.now = 300
    assert "older" in p.publish_files({1: sub(1, 150, "b")}).failed["sn/1.json"] and p.pointers()[1].block == 200
    sink.broken = True
    assert "HTTP 500" in p.publish_files({1: sub(1, 225, "b")}).failed["sn/1.json"] and p.pointers()[1].block == 200
    sink.broken = False
    assert p.publish_files({1: sub(1, 225, "b")}).sent == ["sn/1.json"]


def test_files_go_up_side_by_side(tmp_path):
    """one after the other, 142 uploads would hold the loop that reads the blocks for about half a minute"""
    gate, h = threading.Barrier(4, timeout=5), History()

    class Slow(P.FolderSink):
        def put(self, path, body, max_age):
            gate.wait()
            super().put(path, body, max_age)
    assert len(P.Publisher(Slow(tmp_path), h, detail_min_s=300).publish_files({n: sub(n, 100) for n in range(1, 9)}).sent) == 8
