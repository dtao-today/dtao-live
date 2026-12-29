from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from dtao_live import publish as P
from dtao_live.model import CheckValue, Result, SubnetId, View

AT = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
A, B = SubnetId(1, 10), SubnetId(2, 20)
TOKEN = "vercel_blob_rw_AbC123_topsecretpart"


def result(sid, view, value=12.3456789):
    c = CheckValue(value, 3)
    return Result(sid, view, 100, 3, None, c, c, c, c, c, 5 * 10**7, 10**15)


def subnets(**k):
    return P.by_subnet(result(s, v, **k) for s in (B, A) for v in View)


def doc(block=100, value=1.0):
    """any document with block and time: what the publisher needs (its real content: test_service.py)"""
    return {"schema": "dtao-live/1", "block": block, "time": f"T{block}", "subnets": {"1": {"price": value}}}


class History:
    def __init__(self):
        self.now, self.rows = 0.0, {}

    def last_published(self, mode):
        return {p: (s, self.now - t, b) for p, (s, t, b) in self.rows.items()}

    def log_publish(self, path, sha, size, block, mode):
        self.rows[path] = (sha, self.now, block)


def test_nan_is_refused():
    with pytest.raises(ValueError):
        P.encode({"x": float("nan")})


def test_unchanged_content_is_not_sent_again_but_refreshed(tmp_path):
    h = History()
    p = P.Publisher(P.FolderSink(tmp_path), h)
    assert p.publish(doc(100), {}).sent == [P.LIVE]
    h.now = 130
    assert p.publish(doc(110), {}).sent == []                      # only block and time are new
    h.now = 310                                                    # the page refuses a file older than 15 minutes
    assert p.publish(doc(160), {}).sent == [P.LIVE]
    assert json.loads((tmp_path / P.LIVE).read_text())["block"] == 160 and p.check() is None


def test_minimum_time_between_uploads(tmp_path):
    h = History()
    p = P.Publisher(P.FolderSink(tmp_path), h)
    detail = {1: P.detail_doc(100, AT, A, subnets()[A])}
    assert p.publish(doc(100), detail).sent == [P.LIVE, "sn/1.json"]
    changed = {1: P.detail_doc(105, AT, A, subnets(value=2.0)[A])}
    h.now = 25
    r = p.publish(doc(105, value=2.0), changed)
    assert r.sent == [] and r.waiting == 2
    h.now = 120
    r = p.publish(doc(110, value=2.0), changed)
    assert r.sent == [P.LIVE] and r.waiting == 1                   # a detail file at most once an hour
    h.now = 3600
    assert "sn/1.json" in p.publish(doc(400, value=2.0), changed).sent


def test_a_fast_cycle_behind_a_slow_one_is_not_skipped(tmp_path):
    h, sent = History(), []
    p = P.Publisher(P.FolderSink(tmp_path), h)
    for i, took in enumerate((50, 25, 50, 25, 50, 25)):                                # begun every 60 s, ready after so many seconds
        h.now = 60 * i + took
        sent += p.publish(doc(100 + i, value=float(i)), {}).sent
    assert sent == [P.LIVE] * 6


def test_files_that_are_back_after_off_are_named(tmp_path):
    h = History()
    p = P.Publisher(P.FolderSink(tmp_path), h)
    p.publish(doc(100), {})
    p.off()
    assert p.back() == []
    P.Publisher(P.FolderSink(tmp_path), History()).publish(doc(101), {})                # a service that still runs with the old settings
    assert p.back() == [P.LIVE]


def test_an_older_block_never_replaces_a_newer_one(tmp_path):
    h = History()
    p = P.Publisher(P.FolderSink(tmp_path), h)
    p.publish(doc(200), {})
    h.now = 500
    r = p.publish(doc(150, value=2.0), {})
    assert r.sent == [] and "older" in r.failed[P.LIVE]


def test_a_public_file_has_a_fixed_reason_and_no_wallet_under_suspicion():
    import dataclasses

    from dtao_live.model import Cls, Member
    x, y = "5" + "X" * 47, "5" + "Y" * 47
    rows = [Member(A, x, Cls.PENDING, 1, None, "undecided_control"), Member(A, y, Cls.PENDING, 1, None, "s"), Member(A, y, Cls.PAID, 1)]
    hide = P.unnamed(rows)
    assert hide == {x}                                                # y is paid, whatever else is open about it
    c = CheckValue(None, None, f"wallet {x} not read at block 5: ConnectionError", rows=[{"coldkey": x, "group": "controlled", "tao": 1}, {"coldkey": y, "group": "owner_key", "tao": 2, "note": f"like {x}"}])
    views = {v: dataclasses.replace(r, why_unrated=f"a possible link is not settled: {x}", grade=None, cut=c) for v, r in subnets()[A].items()}
    text = P.encode(P.detail_doc(100, AT, A, views, hide)).decode()
    assert x not in text and y in text and "a wallet is still being checked" in text and "not available at this block" in text and "ConnectionError" not in text


def test_monthly_limit_stops_detail_files_first(tmp_path):
    p = P.Publisher(P.FolderSink(tmp_path), History(), puts_left=lambda: 0)
    r = p.publish(doc(100), {1: P.detail_doc(100, AT, A, subnets()[A])})
    assert r.sent == [P.LIVE] and r.waiting == 1


def test_blob_request_and_a_failed_upload_stays_due():
    calls, answer = [], [(500, b"broken vercel_blob_rw_AbC123_topsecretpart")]

    def call(req):
        calls.append(req)
        return answer[0]
    h = History()
    p = P.Publisher(P.BlobSink(TOKEN, "https://vercel.com/api/blob", call), h)
    r = p.publish(doc(100), {})
    assert r.sent == [] and "HTTP 500" in r.failed[P.LIVE] and "topsecret" not in str(r) and not h.rows
    answer[0] = (200, b"{}")
    assert p.publish(doc(100), {}).sent == [P.LIVE]
    req = calls[-1]
    assert req.full_url == "https://vercel.com/api/blob/?pathname=live.json" and req.get_method() == "PUT"
    assert req.get_header("X-allow-overwrite") == "1" and req.get_header("X-add-random-suffix") == "0"


def test_read_back_finds_a_foreign_file():
    store = {}

    def call(req):
        if req.get_method() == "PUT":
            store["body"] = req.data
            return 200, b"{}"
        assert req.full_url.startswith("https://abc123.public.blob.vercel-storage.com/live.json?")
        return 200, store["body"]
    h = History()
    p = P.Publisher(P.BlobSink(TOKEN, "https://vercel.com/api/blob", call), h, clock=lambda: h.now)
    p.publish(doc(100), {})
    assert p.check() is None
    h.now = P.OLD_S
    store["body"] = P.encode(doc(100, value=99.0))
    assert "not a file we sent" in p.check()
    store["body"] = b"<html>"
    assert "damaged" in p.check()


class SlowStore:
    """shows a file `late` seconds after it was sent, whatever the query is: what Vercel Blob did on 24 Dec 2026"""
    mode = "blob"

    def __init__(self, clock, late):
        self.clock, self.late, self.sent = clock, late, []

    def put(self, _path, body, _max_age):
        self.sent.append((self.clock(), body))

    def get(self, _path):
        return next((b for t, b in reversed(self.sent) if self.clock() - t >= self.late), None)


@pytest.mark.parametrize("late", [0, 3, 55, 90])
def test_a_store_that_shows_the_old_file_for_a_while_is_no_fault(late):
    h = History()
    p = P.Publisher(SlowStore(lambda: h.now, late), h, clock=lambda: h.now)
    for i in range(12):
        h.now = 60.0 * i
        assert p.publish(doc(100 + 5 * i, value=float(i)), {}).sent == [P.LIVE] and p.check() is None, i


def test_a_store_that_stays_behind_is_told():
    h = History()
    store = SlowStore(lambda: h.now, 0)
    p = P.Publisher(store, h, clock=lambda: h.now)
    got = []
    for i in range(6):
        h.now = 60.0 * i
        if i == 2:
            store.late = 10**6                                   # from now on it shows what it had
            store.sent = [(-10**7, store.sent[-1][1])]
        p.publish(doc(100 + 5 * i, value=float(i)), {})
        got.append(p.check())
    assert got[:5] == [None] * 5 and got[5] == "the public live.json is one that was replaced 3 minutes ago"


def test_a_file_that_never_comes_and_the_one_of_the_run_before():
    h = History()
    store = SlowStore(lambda: h.now, 10**6)
    p = P.Publisher(store, h, clock=lambda: h.now)
    p.publish(doc(100), {})
    assert p.check() is None
    store.sent.insert(0, (-10**7, P.encode(P.OFF)))               # after a start: what was there before, e.g. "off"
    assert p.check() is None
    h.now = P.OLD_S
    assert "not a file we sent" in p.check()
    store.sent.clear()
    assert "cannot be read back" in p.check()


@pytest.mark.parametrize(("late", "fine"), [(0, True), (55, True), (10**6, False)])
def test_the_test_upload_waits_for_the_store(late, fine):
    now = [0.0]
    store = SlowStore(lambda: now[0], late)
    store.put("check.json", b"new", 60)
    assert P.read_back(store, "check.json", b"new", lambda s: now.__setitem__(0, now[0] + s)) is fine
    assert now[0] <= P.OLD_S and (not fine or now[0] < late + 5)


def test_a_token_of_another_form_is_refused_without_naming_it():
    with pytest.raises(P.PublishError) as e:
        P.BlobSink("supersecret", "https://vercel.com/api/blob")
    assert "supersecret" not in str(e.value)
