"""trail_files.py: the files of the tracing page beside the scores"""
from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace

import pytest

from dtao_live import service as SV
from dtao_live import trail_files as TF
from dtao_live.model import SubnetId
from dtao_live.publish import FolderSink, Publisher, PublishError, encode

AT = "2026-12-28T13:30:12Z"


class Log:
    def __init__(self):
        self.rows = []

    def last_published(self, _mode):
        return {}

    def log_publish(self, path, sha, size, block, mode):
        self.rows.append((path, block))


def doc(n, block=100, held=5, after=50, why=None):
    view = {"why_null": why} if why else {"wallets": {"rows": [[1, held]]}, "lines": {"30": {"after": after, "x": 1}, "180": None}}
    return {"schema": 1, "netuid": n, "block": block, "views": {"off": view, "on": view}}


class Desk:
    def __init__(self, tmp_path, on=True):
        self.now, self.folder, self.log, self.docs, self.left = 100_000.0, tmp_path, Log(), {}, 10**6
        self.sink = FolderSink(tmp_path / "out")
        self.alive = [SubnetId(n, 10) for n in range(1, 4)]
        self.start(on)

    def start(self, on=True):
        self.f = TF.TrailFiles(Publisher(self.sink, self.log, puts_left=lambda: self.left), self.folder / "trail", lambda: self.now, on)

    def bundle(self, sid, block, missing=None):
        return SimpleNamespace(sid=sid, block=block, ledgers={} if missing else {True: 1}, missing={"ledger": missing} if missing else {}, record=lambda _walk: {}, extrinsics={})

    def round(self, block=100, missing=None):
        due = self.f.due(self.alive)
        new = self.go(due, block, missing)
        self.sink.put("prices.json", encode({"schema": "dtao-prices/1"} | ({"trail": self.f.sign()} if self.f.sign() else {})), 60)
        return new, {s.netuid for s in due}

    def go(self, due, block, missing=None):
        return self.f.step({s: self.bundle(s, block, (missing or {}).get(s.netuid)) for s in sorted(due, key=lambda s: s.netuid)}, AT)

    def there(self):
        return set(self.sink.names("trail/"))


@pytest.fixture
def desk(tmp_path, monkeypatch):
    d = Desk(tmp_path)
    monkeypatch.setattr(TF, "build", lambda b, *_a: d.docs[b.sid.netuid](b.block) if b.sid.netuid in d.docs else doc(b.sid.netuid, b.block))
    return d


def test_every_subnet_has_a_file_and_prices_json_names_it(desk):
    assert desk.round() == (True, {1, 2, 3})
    sign = desk.f.sign()
    assert set(sign) == {"1", "2", "3"} and sign["1"][1:] == [100, AT] and desk.there() == {f"trail/{n}-{x[0]}.json" for n, x in sign.items()}
    assert json.loads(desk.sink.get(f"trail/1-{sign['1'][0]}.json")) == doc(1)
    assert [p for p, _b in desk.log.rows] == ["trail/1.json", "trail/2.json", "trail/3.json"], "one name each in the count of the month"
    assert desk.round() == (False, set()), "not before ten minutes are over"


def test_the_same_content_is_not_sent_again_but_counts_for_the_new_block(desk):
    desk.docs = {1: lambda b: doc(1, b, after=b - 50), 2: lambda b: doc(2, b, held=b)}
    desk.round()
    was, desk.now = desk.f.sign(), desk.now + TF.EVERY_S
    desk.round(400)
    now = desk.f.sign()
    assert now["1"] == [was["1"][0], 400, AT] and now["2"][0] != was["2"][0] and len(desk.log.rows) == 4


def test_the_file_before_stays_for_a_while_and_as_long_as_it_is_named(desk):
    desk.docs = {1: lambda b: doc(1, b, held=b)}
    desk.round(100)
    first = f"trail/1-{desk.f.sign()['1'][0]}.json"
    desk.f.tidy()
    desk.now += TF.EVERY_S
    desk.round(400)
    desk.f.tidy()
    assert first in desk.there()
    told = desk.sink.get("prices.json")
    desk.sink.put("prices.json", encode({"schema": "dtao-prices/1", "trail": {"1": [first[8:20], 100, AT]}}), 60)            # prices.json stands still: a hold
    desk.now += TF.KEEP_S + TF.SLOW_S
    desk.f.tidy()
    assert first in desk.there()
    desk.sink.put("prices.json", told, 60)
    desk.now += TF.SLOW_S
    desk.f.tidy()
    assert first in desk.there(), "its 90 minutes begin when it is named no more"
    desk.now += TF.KEEP_S
    desk.f.tidy()
    assert first not in desk.there() and len(desk.there()) == 3


def test_a_number_registered_again_loses_the_file_of_the_other_subnet_at_once(desk):
    desk.round()
    desk.alive = [SubnetId(1, 10), SubnetId(2, 999)]
    due = desk.f.due(desk.alive)
    assert due == {SubnetId(2, 999)} and set(desk.f.sign()) == {"1"}
    desk.go(due, 1000)
    assert set(desk.f.sign()) == {"1", "2"} and desk.f.sign()["2"][1] == 1000


def test_what_goes_wrong_leaves_the_file_of_before_and_the_others(desk, monkeypatch):
    desk.round()
    was = desk.f.sign()

    def broken(_block):
        raise KeyError("x")
    desk.docs, desk.now = {1: broken, 2: lambda b: doc(2, b, why="not read yet")}, desk.now + TF.EVERY_S
    desk.round(400, {3: "chain reads are not there yet"})
    assert desk.f.sign() == was and desk.f.problem() is None
    desk.now += TF.AGAIN_S
    assert desk.round(500, {3: "x"})[1] == {1, 2, 3}, "again after a quarter of an hour"
    desk.now += TF.TELL_S
    assert desk.f.problem().startswith("SN1, SN2, SN3: KeyError")
    desk.docs = {}
    desk.round(600)
    assert desk.f.problem() is None and desk.f.sign()["1"][1] == 600


@pytest.mark.parametrize("why", ("size", "month", "store", "secret"))
def test_a_file_that_may_not_go_up(desk, monkeypatch, why):
    if why == "size":
        monkeypatch.setattr(TF, "MAX_BYTES", 50)
    elif why == "month":
        desk.left = 0
    elif why == "store":
        monkeypatch.setattr(desk.sink, "put", lambda path, *_a: (_ for _ in ()).throw(PublishError("HTTP 500")) if path.startswith("trail/") else None)
    else:
        monkeypatch.setattr(TF, "clean", lambda text, **_k: text.replace("schema", "?"))
    assert not desk.go(desk.f.due(desk.alive), 100) and desk.f.sign() is None and desk.there() == set() and set(desk.f.failed) == {1, 2, 3}


def test_after_a_start_the_files_are_known_and_a_lost_list_leaves_nothing_behind(desk):
    desk.round()
    was = desk.f.sign()
    desk.start()
    assert desk.f.sign() == was
    for p in (desk.folder / "trail").iterdir():
        p.unlink()
    desk.sink.put("trail/77-0123456789ab.json", b"{}", 60)
    desk.sink.put("trail/readme.txt", b"", 60)
    desk.start()
    assert desk.f.sign() is None
    desk.round()
    desk.f.tidy()
    desk.now += TF.KEEP_S + TF.SLOW_S
    desk.f.tidy()
    assert desk.there() == {f"trail/{n}-{x[0]}.json" for n, x in desk.f.sign().items()} | {"trail/readme.txt"}


def test_switched_off_everything_goes(desk):
    desk.round()
    desk.start(on=False)
    assert desk.f.sign() is None and desk.f.due(desk.alive) == set()
    desk.sink.put("prices.json", b'{"schema": "dtao-prices/1"}', 60)
    assert not desk.f.tidy()
    desk.now += TF.KEEP_S + TF.AGAIN_S
    assert desk.f.tidy() and desk.there() == set()


def test_when_the_uploads_of_the_month_run_short_once_an_hour(desk, monkeypatch):
    p, short = desk.f.publisher, [True]
    monkeypatch.setattr(p, "every", lambda *_a: p.detail_min_s * 4 if short[0] else p.detail_min_s)
    desk.round()
    desk.now += TF.EVERY_S
    assert desk.round(150) == (False, set())
    desk.now, short[0] = desk.now + TF.SLOW_S - TF.EVERY_S, False
    assert desk.round(400)[1] == {1, 2, 3}
    desk.now += TF.EVERY_S
    assert desk.round(450)[1] == {1, 2, 3}


def test_only_a_few_in_one_round_and_the_time_holds(desk, monkeypatch):
    desk.alive = [SubnetId(n, 10) for n in range(1, 51)]
    seen = []
    for _ in range(3):
        seen.append(desk.round()[1])
    assert [len(x) for x in seen] == [TF.AT_ONCE, TF.AT_ONCE, 10] and set.union(*seen) == set(range(1, 51))
    desk.now += TF.EVERY_S

    def slow(b):
        desk.now += 4
        return doc(1, b)
    desk.docs = {n: slow for n in range(1, 51)}
    before = len([x for x in desk.f.files.values() if x.block == 100])
    desk.round(400)
    assert len([x for x in desk.f.files.values() if x.block == 400]) == 2 and before == 50


@pytest.mark.parametrize("answer", (None, b"<html>", b"{}", b'{"schema": "dtao-live/off"}'))
def test_without_a_clear_answer_of_the_store_nothing_is_deleted(desk, answer):
    desk.docs = {1: lambda b: doc(1, b, held=b)}
    desk.round(100)
    desk.f.tidy()
    desk.now += TF.EVERY_S
    desk.round(400)
    desk.now += TF.KEEP_S + TF.SLOW_S
    if answer is None:
        desk.sink.delete(["prices.json"])
    else:
        desk.sink.put("prices.json", answer, 60)
    desk.f.tidy()
    assert len(desk.there()) == 4
    desk.now += TF.KEEP_S + TF.SLOW_S
    desk.f.tidy()
    assert len(desk.there()) == (3 if answer and b"off" in answer else 4), "after `unpublish` nobody is told of any: 90 minutes after that was seen"


def test_a_store_that_does_not_list_its_files_holds_up_nobody(desk, monkeypatch):
    desk.round()
    monkeypatch.setattr(desk.sink, "names", lambda _p: (_ for _ in ()).throw(PublishError("HTTP 500")))
    assert desk.f.tidy() is False


def test_subnets_that_are_out_of_the_scores_take_no_place(desk):
    desk.alive = [SubnetId(n, 10) for n in range(1, 51)]
    for _ in range(4):
        desk.go({s for s in desk.f.due(desk.alive) if s.netuid > 15}, 100)
    assert set(desk.f.files) == set(range(16, 51))


def test_switches():
    s = SimpleNamespace(data_dir="/nowhere/at/all", publish_trail=True, publish_scores=True, publish_prices=True)
    blob = SimpleNamespace(sink=SimpleNamespace(mode="blob"))
    assert SV.make_trails(s, blob).on
    for k in ("publish_trail", "publish_scores", "publish_prices"):
        assert SV.make_trails(SimpleNamespace(**{**vars(s), k: False}), blob) is None


def test_the_version_is_the_content():
    a = TF.version_of(doc(1))
    assert TF.version_of(doc(1, block=7, after=9)) == a != TF.version_of(doc(1, held=6)) and TF.OURS.fullmatch(f"trail/1-{a}.json")
    assert dataclasses.is_dataclass(TF.File)
