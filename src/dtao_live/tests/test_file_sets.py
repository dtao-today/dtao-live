"""One set of files for each score block (file_sets.py): what a page can load fits together at every moment, whatever stops, fails or is late."""
from __future__ import annotations

import gzip
import json
import sys
import time
from dataclasses import replace

import pytest

from dtao_live import file_sets as FS
from dtao_live import packs as K
from dtao_live import page_parts as PP
from dtao_live import price_step as PS
from dtao_live import publish as P
from dtao_live import settings as SE
from dtao_live import status_page
from dtao_live import trail_files as TF
from dtao_live.packs import Packs
from dtao_live.price_step import PriceStep
from dtao_live.tests.test_page_parts import w  # noqa: F401 - the fixture

# ruff: noqa: F811
N = 5


class Killed(BaseException):
    """kill -9: nothing behind it runs"""


class Store(P.FolderSink):
    """the public store. at: the number of the upload or deletion that is the last one, broken: paths that cannot be uploaded"""

    def __init__(self, folder):
        super().__init__(folder)
        self.ops, self.at, self.after, self.broken, self.puts, self.gone, self.lists = 0, None, False, lambda _p: False, [], [], True

    def _op(self):
        self.ops += 1
        return self.at is not None and self.ops >= self.at

    def put(self, path, body, max_age):
        if self._op() and not self.after:
            raise Killed(path)
        if self.broken(path):
            raise P.PublishError(f"{path}: 503")
        if path not in (P.LIVE, P.PRICES):
            assert path not in self.puts or path.startswith("again"), f"{path} was used before"
        self.puts.append(path)
        super().put(path, body, max_age)
        if self.at is not None and self.ops >= self.at:
            raise Killed(path)

    def delete(self, paths):
        if self._op():
            raise Killed("delete")
        self.gone += paths
        super().delete(paths)

    def names(self, prefix):
        if not self.lists:
            raise P.PublishError("no list")
        return super().names(prefix)


class Site:
    """the service with sets, and a page that looks at the store after every step"""

    def __init__(self, w, tmp_path):
        self.w, self.folder = w, tmp_path
        w.now = 1_700_000_000.0 + 12 * w.chain.head                                          # the fake chain's own clock
        self.store = Store(w.out)
        w.svc.publisher = P.Publisher(self.store, w.svc.publisher.history, detail_min_s=300, clock=lambda: w.now)
        self.begin()
        self.seen = []

    def begin(self):
        """as after a start of the process"""
        w, svc = self.w, self.w.svc
        svc.settings = replace(w.settings, packs=N, pack_every_s=60, publish_trail=True)
        svc.packs = Packs(svc.publisher, self.folder / "packs", N, lambda: w.now)
        svc.trails = TF.TrailFiles(svc.publisher, self.folder / "trail", lambda: w.now)
        svc.prices = PriceStep(w.nodes, lambda: (w.source.points, P.Publisher(self.store, svc.publisher.history)), clock=lambda: w.now, ask_s=15, price_s=30)
        svc.sets = FS.Sender(lambda: (w.source.points, P.Publisher(self.store, svc.publisher.history, clock=lambda: w.now)), svc.packs, svc.parts, svc.trails, svc.prices.tell_set, lambda: w.now)
        svc.prices.record = svc.sets.stored()
        svc.prices.live = w.source.points.last_published("dry").get(P.LIVE, ("", 0, 0))[2] or None
        svc.kept, svc.online, svc.begun_at, svc.outcome = None, None, None, svc.outcome

    def again(self):
        """a new process: what was only in memory is gone"""
        w = self.w
        w.svc.parts.stop()
        w.svc.publisher = P.Publisher(self.store, w.svc.publisher.history, detail_min_s=300, clock=lambda: w.now)
        w.svc.parts = PP.PageParts(w.source, w.nodes, self.folder / "parts", self.folder / "kit", w.svc.parts.command, lambda: w.now)
        self.store.at = None
        w.source.points._last.clear()
        self.begin()

    def finish(self):
        end = time.monotonic() + 20
        while self.w.svc.parts.running() and time.monotonic() < end:
            time.sleep(0.02)
        self.w.svc.finish_parts()

    def round(self, seconds=60, blocks=5, deep=False, price=True):
        made = self.w.step(blocks=blocks, seconds=seconds, deep=deep)
        self.finish()
        if price:
            self.w.svc.prices.once()
        self.look()
        return made

    def doc(self):
        return json.loads(self.store.get(P.PRICES))

    def set(self):
        return (self.doc().get("set") or {}).get("block")

    def look(self):
        """what a page of now and one of before find: every named file is there, and all of it is of the block that is named"""
        if (body := self.store.get(P.PRICES)) is None:
            return None
        doc = json.loads(body)
        files = set(self.store.names("sn/")) | set(self.store.names("trail/"))
        if x := doc.get("packs"):
            assert x["n"] == N and {f"sn/{x['block']}-{k}.bin" for k in range(N)} <= files
        for n, (version, _block, _at) in (doc.get("trail") or {}).items():
            assert f"trail/{n}-{version}.json" in files
        if s := doc.get("set"):
            assert s == doc["packs"] and s["block"] == doc["live"]
            scores = json.loads(gzip.decompress(self.store.get(f"sn/{s['block']}-{s['n']}.bin")))
            assert scores["block"] == s["block"] and scores["schema"] == P.SCHEMA
            for k in range(N):
                block, parts = K.unpack(self.store.get(f"sn/{s['block']}-{k}.bin"))
                assert block == s["block"] and all(at <= block for _v, at, _b in parts.values())
            assert all(at <= s["block"] for _v, at, _t in (doc.get("trail") or {}).values())
            self.seen.append(s["block"])
            assert self.seen == sorted(self.seen), "never back to an older set"
        return doc


@pytest.fixture
def site(w, tmp_path):
    return Site(w, tmp_path)


def whole(site, rounds=1):
    site.round(deep=True)
    for _ in range(rounds - 1):
        site.round()
    assert site.set() == site.w.svc.outcome.block
    return site.set()


# ---- a set
def test_all_files_are_there_before_prices_json_names_them_and_live_json_says_the_same(site):
    site.w.step(deep=True)
    assert site.store.puts == [], "the scores wait for the pages of their block"
    site.finish()
    block = site.w.svc.outcome.block
    assert site.store.puts[-1] == P.LIVE and {f"sn/{block}-{k}.bin" for k in range(N + 1)} < set(site.store.puts)
    assert site.w.svc.prices.told.is_set() and site.w.svc.prices.once()
    doc = site.look()
    assert doc["set"] == doc["packs"] == {"block": block, "n": N} and doc["live"] == block and "hold" not in doc
    assert gzip.decompress(site.store.get(f"sn/{block}-{N}.bin")) == site.store.get(P.LIVE)
    assert doc["trail"] and all(x[1] == block for x in doc["trail"].values())


def test_every_round_has_its_set(site):
    whole(site)
    for _ in range(4):
        site.round()
        assert site.set() == site.w.svc.outcome.block == site.w.live()["block"]
    assert len(set(site.seen)) == 5


def test_a_wallet_file_goes_up_only_when_it_changed_and_says_the_new_block_all_the_same(site):
    first = whole(site)
    was, n = site.doc()["trail"], sum(p.startswith("trail/") for p in site.store.puts)
    site.round()
    now = site.doc()["trail"]
    assert {k: x[0] for k, x in was.items()} == {k: x[0] for k, x in now.items()} and all(x[1] == site.set() > first for x in now.values())
    assert sum(p.startswith("trail/") for p in site.store.puts) == n


# ---- stops
def stops(site, at, after):
    """killed at this upload or deletion of the round after a whole set, then started again: at every moment and in the end all is whole"""
    whole(site, 2)
    site.w.now += K.KEEP_S                                                                      # so that there is something to delete
    site.store.ops, site.store.at, site.store.after = 0, at, after
    before, killed = site.set(), False
    try:
        site.round()
        site.w.svc.sets.tidy()
    except Killed:
        killed = True
    site.look()
    site.again()
    site.w.svc.prices.once()
    site.look()
    site.round()
    site.look()
    assert site.set() == site.w.svc.outcome.block > before
    site.round()
    assert site.set() == site.w.svc.outcome.block
    return killed


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("at", range(1, 11))
def test_a_stop_at_any_upload_and_a_new_start(site, at, after):
    killed = stops(site, at, after)
    assert killed or at > N + 3


@pytest.mark.parametrize("name", ["begin", "publish_live", "record", "commit", "trails", "tell"])
def test_a_stop_between_any_two_steps(site, monkeypatch, name):
    first, svc = whole(site), site.w.svc

    def dead(*_a, **_k):
        raise Killed(name)
    with monkeypatch.context() as m:
        if name == "begin":
            m.setattr(TF.TrailFiles, "begin", dead)
        elif name == "publish_live":
            m.setattr(P.Publisher, "publish_live", dead)
        elif name == "record":
            m.setattr(FS, "Record", dead)
        elif name == "commit":
            m.setattr(Packs, "commit", dead)
        elif name == "trails":
            m.setattr(TF.TrailFiles, "commit", dead)
        else:
            svc.sets.tell = dead
        with pytest.raises(Killed):
            site.round()
    site.look()
    site.again()
    svc.prices.basis = svc.prices.basis or PS.basis_of(svc.outcome.state, svc.first(svc.outcome))
    svc.prices.once()
    assert site.set() == (svc.outcome.block if name in ("commit", "trails", "tell") else first)
    site.look()
    site.round()
    assert site.set() == svc.outcome.block
    site.w.now += K.KEEP_S + 60
    site.round()
    svc.sets.tidy()
    site.look()


def test_a_stop_of_the_service_ends_between_two_steps(site, monkeypatch):
    first = whole(site)
    upload = Packs.upload
    monkeypatch.setattr(Packs, "upload", lambda self, *a, **k: upload(self, *a, **k) and not site.w.svc.sets.stop.set())
    site.round()
    assert site.set() == first == site.w.live()["block"] and "stops" in (site.w.svc.published.failed.get(P.LIVE) or "stops")


# ---- failures
@pytest.mark.parametrize("what", ["pack", "scores", "wallets"])
def test_a_failed_upload_leaves_the_last_set_whole_and_live_json_goes_up(site, what):
    first = whole(site)
    svc = site.w.svc
    if what == "wallets":
        svc.trails.content.clear()                                                              # so all of them go up again
        svc.trails.seen.clear()
    site.store.broken = lambda p: {"pack": p.endswith("-2.bin"), "scores": p.endswith(f"-{N}.bin"), "wallets": p.startswith("trail/")}[what]
    site.round()
    failed = svc.outcome.block
    assert site.set() == first == site.doc()["live"] and site.w.live()["block"] == failed > first
    site.store.broken = lambda _p: False
    site.round()
    assert site.set() == svc.outcome.block > failed
    assert svc.packs.used(failed) and not svc.alerts.open().keys() & {"publish", "publish:files"} if hasattr(svc.alerts.open(), "keys") else True


def test_after_five_minutes_without_a_set_live_json_goes_on_alone_and_the_last_whole_files_stay(site):
    first = whole(site)
    site.store.broken = lambda p: p.endswith("-1.bin")
    for i in range(30):
        site.round()
        doc = site.doc()
        assert doc["packs"] == {"block": first, "n": N} and ("set" in doc) == (i < 5) and doc["live"] == (first if i < 5 else site.w.live()["block"])
        assert site.w.live()["block"] == site.w.svc.outcome.block
        site.w.svc.sets.tidy()
    site.store.broken = lambda _p: False
    site.round()
    assert site.set() == site.w.svc.outcome.block


def test_live_json_that_fails_costs_the_set(site):
    first = whole(site)
    site.store.broken = lambda p: p == P.LIVE
    site.round()
    assert site.set() == first and P.LIVE in site.w.svc.published.failed
    site.store.broken = lambda _p: False
    site.round()
    assert site.set() == site.w.svc.outcome.block


def test_a_page_that_cannot_be_made_goes_along_with_its_older_block_and_the_owner_is_told_after_ten_minutes(site, monkeypatch):
    first, svc = whole(site), site.w.svc
    ready = PP.PageParts.ready

    def one_less(self):
        if (made := ready(self)) is not None:
            made.html.pop(3)
            made.left_out[3] = "SN3 page: a test"
        return made
    monkeypatch.setattr(PP.PageParts, "ready", one_less)
    said = []
    monkeypatch.setattr(svc, "alerts", lambda key, text=None, **_k: said.append((key, text)))
    svc.alerts.open = lambda: ()
    svc.alerts.deaf_for = lambda: 0
    for i in range(13):
        site.round()
        block = site.set()
        assert block == svc.outcome.block and K.unpack(site.store.get(f"sn/{block}-3.bin"))[1][3][1] == first
        told = [t for k, t in said if k == "parts:late"][-1]
        assert bool(told and "SN3" in told) == ((block - first) * 12 > 600), i


def test_a_page_builder_that_fails_stops_no_score(site):
    first, svc = whole(site), site.w.svc
    svc.parts.command = ["false"]
    site.round()
    block = site.set()
    assert block == svc.outcome.block and svc.parts.note and all(at == first for k in range(N) for _v, at, _b in K.unpack(site.store.get(f"sn/{block}-{k}.bin"))[1].values())


def test_a_page_builder_that_is_always_slower_than_a_round_gives_every_second_block_a_set_and_nothing_waits(site, monkeypatch):
    whole(site)
    svc, running, begun = site.w.svc, PP.PageParts.ready, {}
    start = PP.PageParts.start
    monkeypatch.setattr(PP.PageParts, "start", lambda self, *a, **k: begun.update(at=site.w.now) or start(self, *a, **k))
    monkeypatch.setattr(PP.PageParts, "ready", lambda self: None if site.w.now - begun["at"] < 90 else running(self))
    sets = []
    for _ in range(12):
        site.round()
        sets.append(site.set())
        assert svc.sets.job is None or svc.sets.job.block <= svc.outcome.block
        assert "set" in site.doc()
    assert len(set(sets)) >= 5 and svc.outcome.block - sets[-1] <= 15


def test_a_set_does_not_wait_for_a_page_builder_that_hangs_and_the_next_ones_wait_less(site):
    first = whole(site)
    svc, w = site.w.svc, site.w
    svc.parts.command = [sys.executable, "-c", "import time; time.sleep(600)"]
    w.step(blocks=5, seconds=60)
    svc.finish_parts()
    hung = svc.sets.job
    assert hung is not None
    w.step(blocks=5, seconds=60)
    assert svc.sets.job is hung, "the block in between has none"
    w.now += 61
    svc.finish_parts()
    svc.prices.once()
    doc = site.look()
    assert doc["set"]["block"] == hung.block and svc.parts.open and svc.sets.slow, "it may still come to its end"
    assert svc.set_due()
    w.step(blocks=5, seconds=60)
    job = svc.sets.job
    w.now += 25
    svc.finish_parts()
    assert svc.sets.job is job
    w.now += 6
    svc.finish_parts()
    svc.prices.once()
    assert site.look()["set"]["block"] == job.block > hung.block
    assert status_page.set_of_files(svc)["older_subnet_pages"]["SN1"] == first
    svc.parts.stop()


def test_pages_that_were_too_late_for_their_set_come_with_the_next_one_with_their_own_block(site, monkeypatch):
    whole(site)
    svc, w = site.w.svc, site.w
    real, begun = PP.PageParts.ready, [w.now]
    start = PP.PageParts.start
    monkeypatch.setattr(PP.PageParts, "start", lambda self, *a, **k: (r := start(self, *a, **k)) and begun.append(w.now) or r)
    monkeypatch.setattr(PP.PageParts, "ready", lambda self: None if w.now - begun[-1] < 150 else real(self))
    pages = []
    for _ in range(40):
        w.step(blocks=2, seconds=30)
        site.finish()
        svc.prices.once()
        doc = site.look()
        assert "set" in doc
        pages.append(K.unpack(site.store.get(f"sn/{doc['set']['block']}-1.bin"))[1][1][1])
    assert len(set(pages)) >= 4 and svc.outcome.block - pages[-1] <= 30, "a builder that needs two and a half minutes still brings pages"


def test_uploads_that_take_too_long_end_the_set_and_live_json_still_goes_up(site):
    first = whole(site)
    svc, w = site.w.svc, site.w
    put, slow = Store.put, [60]

    def hangs(self, path, body, max_age):
        if path.startswith("sn/"):
            w.now += slow[0]
        put(self, path, body, max_age)
    site.store.put = hangs.__get__(site.store)
    w.step(blocks=5, seconds=60)
    began = w.now
    site.finish()
    assert svc.sets.free() and w.now - began <= FS.FILES_S + 8 * slow[0] + 60 and "no time left" in svc.published.failed.get(P.LIVE, "") + svc.sets.note
    slow[0] = 0
    site.round()
    assert site.set() == svc.outcome.block > first


# ---- holds
def hold_at(site, monkeypatch, step):
    """scores go on hold when this step of the next set has just been made"""
    points = site.w.source.points
    if step == "upload":
        real = Packs.upload
        monkeypatch.setattr(Packs, "upload", lambda self, *a, **k: (real(self, *a, **k), points.hold("scores", "a secret reason", 7))[0])
    else:
        real = P.Publisher.publish_live
        monkeypatch.setattr(P.Publisher, "publish_live", lambda self, *a: (real(self, *a), points.hold("scores", "a secret reason", 7))[0])


@pytest.mark.parametrize("step", ["upload", "live"])
def test_a_hold_between_two_steps_keeps_the_set_of_before_for_as_long_as_it_lasts(site, monkeypatch, step):
    first = whole(site)
    with monkeypatch.context() as m:
        hold_at(site, m, step)
        site.round()
    assert site.set() == first and site.w.live()["block"] == (first if step == "upload" else site.w.svc.outcome.block)
    for _ in range(40):
        site.round()
        site.w.svc.sets.tidy()
        doc = site.doc()
        assert doc["set"]["block"] == first and doc["hold"]["why"] == "scores" and set(doc["hold"]["since"]) == {"block", "time"} and "secret" not in json.dumps(doc)
        assert site.w.live()["hold"]["why"] == P.HOLDS["scores"]
    site.w.source.points.release("scores", "a test")
    site.round()
    assert site.set() == site.w.svc.outcome.block and "hold" not in site.doc() and "hold" not in site.w.live()


def test_after_a_hold_the_old_set_stays_named_until_the_new_one_is_there(site):
    first = whole(site)
    points = site.w.source.points
    points.hold("scores", "a test", 7)
    for _ in range(12):
        site.round()
    points.release("scores", "a test")
    site.w.chain.head += 1
    site.w.now += 15
    assert site.w.svc.prices.once() and site.set() == first and "hold" not in site.doc()


def test_scores_of_older_rules_are_a_hold_too(site, monkeypatch):
    first = whole(site)
    svc = site.w.svc
    monkeypatch.setattr(type(svc), "older_rules", lambda _s: True)
    if svc.hourly is None:
        monkeypatch.setattr(svc, "hourly", type("H", (), {"first_state": first, "older": True, "acted": {}, "cut_settings": lambda _s: {}, "of_older_rules": lambda _s: {}, "step": lambda *_a: False})(), raising=False)
    monkeypatch.setattr(type(svc), "cut_checks", lambda *_a: None)
    for _ in range(8):
        site.round()
        assert site.doc()["hold"]["why"] == "rules" and site.set() == first


# ---- prices
def test_a_set_is_named_with_the_prices_of_before_when_there_are_no_new_ones(site, monkeypatch):
    whole(site)
    was = site.doc()
    site.round(price=False)

    def silent(*_a, **_k):
        raise PS.ReadError("no answer")
    with monkeypatch.context() as m:
        m.setattr(PS, "read_step", silent)
        assert not site.w.svc.prices.once()
    doc = site.look()
    assert doc["set"]["block"] == site.w.svc.outcome.block > was["set"]["block"] and (doc["block"], doc["time"], doc["subnets"]) == (was["block"], was["time"], was["subnets"])


def test_without_a_new_block_the_same_prices_name_the_new_set(site):
    whole(site)
    site.w.step(blocks=5, seconds=60)
    site.w.svc.prices.once()
    was = site.doc()
    site.finish()
    assert site.w.svc.prices.once()
    doc = site.look()
    assert doc["set"]["block"] == site.w.svc.outcome.block > was["set"]["block"] and doc["block"] == was["block"]


# ---- few uploads left
def test_when_the_uploads_run_short_no_set_is_named_and_live_json_goes_up_with_every_score(site):
    whole(site)
    svc = site.w.svc
    svc.publisher.month_s, svc.publisher.price_s = (lambda: 30 * 86400.0), 20
    svc.publisher.puts_left = lambda: 172_800 + 80_000
    packs = []
    for _ in range(25):
        site.round()
        doc = site.doc()
        assert "set" not in doc and doc["live"] == site.w.live()["block"] and svc.outcome.block - doc["live"] < 25 + 5, "live.json with the same content goes up every five minutes"
        packs.append(doc["packs"]["block"])
    assert len(set(packs)) == 3 and packs == sorted(packs)
    svc.publisher.puts_left = lambda: 172_000
    for _ in range(12):
        site.round()
    assert site.look()["packs"]["block"] == packs[-1] and site.doc()["live"] > packs[-1]
    svc.publisher.puts_left = lambda: 10**9
    site.round()
    site.round()
    assert site.set() == svc.outcome.block


def test_the_pace_counts_all_files_of_a_set(site):
    seen = []
    site.w.svc.publisher.every = lambda files=None, *_a: seen.append(files) or 60
    assert site.w.svc.page_every() == 60 and seen == [N + 1 + FS.CHANGED]


def test_the_limit_of_the_month_has_a_new_name_and_a_lower_one_of_before_counts():
    s = SE.Settings(dsn="host=/x", secrets_dir="", endpoints=())
    assert SE.most_uploads(s) == 2_000_000 and SE.most_uploads(replace(s, blob_puts_month=300_000)) == 300_000 and SE.most_uploads(replace(s, uploads_month=1_200_000)) == 1_200_000
    assert SE.LIMITS["blob_puts_month"][1] == 1_000_000, "0.2.17 does not start with more"


# ---- wallet files
def test_a_content_that_comes_back_has_a_new_name_and_what_goes_is_named_by_nobody(site, monkeypatch):
    says = {"x": 0}
    monkeypatch.setattr(TF, "unchanged", lambda *_a: False)
    real = TF.build
    monkeypatch.setattr(TF, "build", lambda b, *a: {**real(b, *a), "rules": f"test {says['x'] if b.sid.netuid == 2 else 0}"})
    whole(site)
    names = [site.doc()["trail"]["2"][0]]
    for i in range(130):
        if i in (1, 17, 60):                                                                    # another content, back after 16 minutes, and again another one
            says["x"] = {1: 1, 17: 0, 60: 1}[i]
        site.round()
        site.w.svc.sets.tidy()
        if site.doc()["trail"]["2"][0] != names[-1]:
            names.append(site.doc()["trail"]["2"][0])
        site.look()
    assert len(names) == len(set(names)) == 4
    for _ in range(4):
        site.w.now += TF.SLOW_S
        site.w.svc.sets.tidy()
        site.look()
    assert {p for p in site.store.names("trail/") if p.startswith("trail/2-")} == {f"trail/2-{names[-1]}.json"}


def test_a_wallet_file_that_cannot_be_made_keeps_its_own_block(site, monkeypatch):
    first = whole(site)
    monkeypatch.setattr(TF, "unchanged", lambda *_a: False)
    real = TF.build

    def build(b, *a):
        if b.sid.netuid == 2:
            raise ValueError("a test")
        return real(b, *a)
    monkeypatch.setattr(TF, "build", build)
    site.round()
    trail = site.doc()["trail"]
    assert trail["2"][1] == first and trail["3"][1] == site.set() > first


def test_a_number_registered_again_loses_its_wallet_file_with_the_next_set_and_not_before(site):
    whole(site)
    trails = site.w.svc.trails
    batch = trails.prepare({}, [x for x in site.w.source.points.current_subnets() if x.netuid != 3], "t")
    assert 3 not in batch.files and 3 in trails.files and "3" in site.doc()["trail"]


def test_when_something_happens_a_wallet_file_is_made_again_and_once_an_hour_in_any_case(site):
    whole(site)
    svc, made = site.w.svc, []
    real = TF.TrailFiles._made
    svc.trails._made = lambda b, at: made.append(b.sid.netuid) or real(svc.trails, b, at)
    for _ in range(3):
        site.round()
    assert made == []
    svc.trails.sure = {n: site.w.now - TF.SURE_S for n in svc.trails.files}
    site.round()
    assert len(made) == TF.SURE_ONCE and not svc.trails.wrong


def test_what_was_not_noticed_is_told(site, monkeypatch):
    whole(site)
    svc = site.w.svc
    svc.trails.sure, svc.trails.content = dict.fromkeys(svc.trails.files, 0.0), dict.fromkeys(svc.trails.content, "another one")
    site.round()
    assert svc.trails.wrong and "hourly check" in svc.trails.problem()


# ---- the start, deleting, the way back
def test_a_stored_set_is_named_only_when_all_its_files_are_there(site):
    block = whole(site)
    sets = site.w.svc.sets
    assert sets.stored().block == block
    (site.w.out / f"sn/{block}-{N}.bin").rename(site.folder / "away")
    assert sets.stored() is None
    (site.folder / "away").rename(site.w.out / f"sn/{block}-{N}.bin")
    site.store.lists = False
    assert sets.stored() is None
    sets.path.write_text("{")
    assert sets.stored() is None


def test_a_service_that_was_away_names_its_last_files_but_no_old_set(site):
    first = whole(site)
    site.w.now += 3600
    site.w.chain.head += 300
    basis = site.w.svc.prices.basis
    site.again()
    site.w.svc.prices.basis = basis
    site.w.svc.prices.once()
    doc = site.look()
    assert "set" not in doc and doc["packs"]["block"] == doc["live"] == first


def test_old_sets_go_after_a_quarter_of_an_hour_and_none_that_is_named_or_new(site):
    blocks = [whole(site)]
    for _ in range(40):
        site.round()
        site.w.svc.sets.tidy()
        blocks.append(site.set())
    there = {int(p.split("/")[1].split("-")[0]) for p in site.store.names("sn/")}
    assert set(blocks[-15:]) <= there <= set(blocks[-20:]) and blocks[-1] in there
    assert len(site.store.names("sn/")) == len(there) * (N + 1)


def test_nothing_is_deleted_while_prices_json_stands_still(site):
    first = whole(site)
    for _ in range(60):
        site.round(price=False)
        site.w.svc.sets.tidy()
    assert site.look()["set"]["block"] == first


def test_the_release_before_takes_the_files_over_and_this_one_again(site):
    """0.2.17 knows packs without a file behind them: its lists have them, so it deletes them, and the page goes on with packs"""
    whole(site, 3)
    svc = site.w.svc
    old = Packs(svc.publisher, site.folder / "packs", N, lambda: site.w.now)
    assert old.online == site.set() and old.online_n == N and all(old.ours(p) for p in site.store.names("sn/"))
    site.w.now += 1200
    site.w.chain.head += 100
    sets, svc.sets, svc.packs, svc.prices.record = svc.sets, None, old, None
    svc.prices.packs, svc.prices.live = {"block": old.online, "n": N}, site.w.live()["block"]
    for _ in range(20):
        site.w.step(blocks=5, seconds=60)
        svc.part("trail files", svc.trail_files)
        site.finish()
        svc.prices.once()
        svc.old_files()
    assert "set" not in site.doc() and site.doc()["packs"]["block"] == svc.outcome.block
    assert not [p for p in site.store.names("sn/") if p.endswith(f"-{N}.bin")], "nothing of the sets is left"
    assert sets.stored() is None
    site.again()
    svc.prices.packs = {"block": svc.packs.online, "n": N}
    site.round()
    assert site.set() == svc.outcome.block


def test_unpublish_takes_all_of_it_back(site):
    whole(site, 2)
    svc = site.w.svc
    svc.publisher.off()
    Packs(svc.publisher, site.folder / "packs", 0, time.time).off()
    TF.TrailFiles(svc.publisher, site.folder / "trail", time.time, False).off()
    assert not site.store.names("sn/") and not site.store.names("trail/") and site.doc() == P.OFF == site.w.live()


def test_the_log_counts_every_upload_under_a_few_names(site):
    whole(site)
    paths = {p for p in site.w.svc.publisher.history.rows if p not in (P.LIVE, P.PRICES)}
    assert paths == {f"sn/pack-{k}.bin" for k in range(N + 1)} | {f"trail/{n}.json" for n in site.doc()["trail"]}


def test_the_thread_does_it_alone_and_ends(site):
    svc = site.w.svc
    svc.sets.start()
    site.w.step(deep=True)
    end = time.monotonic() + 20
    while not svc.sets.free() and time.monotonic() < end:
        time.sleep(0.05)
    svc.finish_parts()
    svc.prices.once()
    assert site.look()["set"]["block"] == svc.outcome.block and svc.sets.round_at is not None
    svc.sets.end()
    assert not svc.sets._thread.is_alive()


def test_files_made_for_a_set_that_failed_are_not_made_again(site):
    svc, made, real = site.w.svc, [], TF.TrailFiles._made
    svc.trails._made = lambda b, at: made.append(b.sid.netuid) or real(svc.trails, b, at)
    site.store.broken = lambda p: p.endswith("-1.bin")
    site.round(deep=True)
    n = len(made)
    assert n and site.set() is None
    site.round()
    assert len(made) == n and svc.trails.drafts
    site.store.broken = lambda _p: False
    site.round()
    assert site.set() == svc.outcome.block and len(made) == n and not svc.trails.drafts and len(site.doc()["trail"]) == n


# ---- a page builder that was slow once
def builder_of(site, monkeypatch, seconds):
    """the page builder needs seconds[0] on the clock of the test"""
    real, look, begun = PP.PageParts.ready, PP.PageParts.look, [site.w.now, None]
    start = PP.PageParts.start

    def begin(self, *a, **k):
        if done := start(self, *a, **k):
            begun[:] = [site.w.now, None]
            self._run[0].wait()
        return done

    def ended(self):
        if site.w.now - begun[0] >= seconds[0]:
            look(self)
    monkeypatch.setattr(PP.PageParts, "start", begin)
    monkeypatch.setattr(PP.PageParts, "look", ended)
    monkeypatch.setattr(PP.PageParts, "ready", lambda self: None if site.w.now - begun[0] < seconds[0] else real(self))


def ticks(site, seconds):
    """the thread of the sender looks every few seconds; a score every minute"""
    for i in range(seconds // 5):
        site.w.now += 5
        site.w.svc.sets.step()
        if i % 12 == 11:
            site.w.chain.head += 5
            site.w.svc.finish_parts()
            site.w.svc.pass_once()
            site.w.svc.prices.once()
            site.look()


def test_after_one_slow_run_scores_and_pages_are_of_one_block_again(site, monkeypatch):
    """a builder that needs 35 s was never waited for again after one run of 130 s"""
    whole(site)
    svc, seconds = site.w.svc, [35]
    builder_of(site, monkeypatch, seconds)
    ticks(site, 180)
    seconds[0] = 130
    ticks(site, 120)
    assert svc.sets.slow or svc.parts.open
    ticks(site, 60)
    seconds[0] = 35
    ticks(site, 360)
    behind = []
    for _ in range(6):
        ticks(site, 60)
        block = site.set()
        behind.append(block - K.unpack(site.store.get(f"sn/{block}-1.bin"))[1][1][1])
    assert behind == [0] * 6 and not svc.sets.slow


def test_pages_of_a_block_in_doubt_do_not_go_up_after_the_hold(site, monkeypatch):
    first = whole(site)
    svc, seconds = site.w.svc, [130]
    builder_of(site, monkeypatch, seconds)
    site.w.step(blocks=5, seconds=60)
    site.w.now += FS.BUILD_S + 1
    svc.sets.step()
    svc.finish_parts()
    late = svc.outcome.block
    assert svc.parts.open and svc.packs.files[1].block == first
    points = site.w.source.points
    points.hold("scores", "a test", 7)
    for _ in range(3):
        site.round()
    points.release("scores", "a test")
    seconds[0] = 1000
    site.w.step(blocks=5, seconds=60)
    seconds[0] = 0
    svc.finish_parts()
    svc.prices.once()
    block = site.look()["set"]["block"]
    at = {n: x[1] for n, x in K.unpack(site.store.get(f"sn/{block}-1.bin"))[1].items()}
    assert block == svc.outcome.block > late and set(at.values()) == {first}
    site.round()
    assert svc.packs.files[1].block == site.set() == svc.outcome.block


def test_pages_that_are_ready_when_a_hold_begins_do_not_get_into_the_stored_files(site):
    first = whole(site)
    svc = site.w.svc
    site.w.step(blocks=5, seconds=60)
    svc.parts._run[0].wait()
    site.w.source.points.hold("scores", "a test", 7)
    svc.finish_parts()
    assert svc.sets.free() and {f.block for f in svc.packs.files.values()} == {first}


def test_pages_older_than_four_minutes_are_not_used(site, monkeypatch):
    first = whole(site)
    svc = site.w.svc
    builder_of(site, monkeypatch, seconds := [500])
    site.w.step(blocks=5, seconds=60)
    site.w.now += FS.BUILD_S + 1
    svc.finish_parts()
    seconds[0] = 0
    site.w.now += 200
    site.w.chain.head += 25
    site.w.step(blocks=5, seconds=60)
    svc.finish_parts()
    svc.prices.once()
    assert site.set() == svc.outcome.block and svc.packs.files[1].block == first


def test_a_late_page_keeps_the_held_scores_of_its_own_block(site, monkeypatch):
    """SN1 was held in the block of the run and is not in the block of the set"""
    first = whole(site)
    svc = site.w.svc
    builder_of(site, monkeypatch, seconds := [130])
    site.w.step(blocks=5, seconds=60)
    svc.sets.run[1].add(1)
    svc.sets.job.held = {1}
    late = svc.sets.job.block
    site.w.now += FS.BUILD_S + 1
    svc.finish_parts()
    seconds[0] = 0
    site.w.step(blocks=5, seconds=60)
    assert svc.sets.job.held == set()
    svc.finish_parts()
    files = svc.packs.files
    assert files[1].block == first and files[2].block == late


# ---- rarer cases
def test_a_store_that_refuses_prices_json_is_asked_at_the_pace_of_the_prices(site, monkeypatch):
    """579 rounds with a question to the node in 3 seconds"""
    whole(site)
    svc = site.w.svc
    asked, real = [], PS.pin
    monkeypatch.setattr(PS, "pin", lambda *a: asked.append(1) or real(*a))
    site.w.step(blocks=5, seconds=60)
    site.finish()
    assert svc.prices.told.is_set()
    tries = []
    site.store.broken = lambda p: p == P.PRICES and not tries.append(1)
    svc.prices.start()
    time.sleep(2.5)
    svc.prices.end()
    assert len(asked) == 1 and len(tries) == 1 and svc.prices.unsaid
    site.store.broken = lambda _p: False
    svc.prices.stop.clear()
    svc.prices.told.clear()
    assert svc.prices.once() is True or site.set() == svc.outcome.block
    assert site.set() == svc.outcome.block and not svc.prices.unsaid


def test_a_set_that_could_not_be_named_is_named_by_the_next_step_also_without_new_prices(site, monkeypatch):
    whole(site)
    svc = site.w.svc
    site.w.step(blocks=5, seconds=60)
    site.finish()
    site.store.broken = lambda p: p == P.PRICES
    svc.prices.once()
    site.store.broken = lambda _p: False
    monkeypatch.setattr(PS, "read_step", lambda *_a: (_ for _ in ()).throw(PS.ReadError("no answer")))
    site.w.chain.head += 1
    svc.prices.once()
    assert site.set() == svc.outcome.block


def test_after_an_older_release_its_newer_packs_are_named_and_not_the_record_of_before(site):
    whole(site)
    svc = site.w.svc
    record = svc.sets.path.read_bytes()
    site.round()
    site.round()
    svc.sets.path.write_bytes(record)
    assert svc.sets.stored() is None and svc.packs.online == svc.outcome.block


@pytest.mark.parametrize(("pace", "sets"), [(60, 8), (120, 4), (180, 3)])
def test_the_pace_of_the_packs_is_the_pace_of_the_sets(site, pace, sets):
    whole(site)
    site.w.svc.settings = replace(site.w.svc.settings, pack_every_s=pace)
    seen = set()
    for _ in range(8):
        site.round()
        assert "set" in site.doc()
        seen.add(site.set())
    assert len(seen - {min(seen)} if pace > 60 else seen) in (sets, sets - 1)


@pytest.mark.parametrize(("pace", "n"), [(181, 5), (300, 3)])
def test_packs_that_are_wanted_rarely_make_no_sets(site, pace, n):
    whole(site)
    site.w.svc.settings = replace(site.w.svc.settings, pack_every_s=pace)
    packs = set()
    for _ in range(12):
        site.round()
        doc = site.doc()
        assert "set" not in doc
        packs.add(doc["packs"]["block"])
    assert len(packs) == n


def test_the_log_of_uploads_is_not_read_as_a_whole_by_who_sends_one_file(site):
    points = site.w.source.points
    for i in range(3):
        points.log_publish(P.LIVE, f"sha{i}", 1, 100 + i, "blob")
        points.log_publish("sn/pack-1.bin", f"x{i}", 1, 100 + i, "blob")
    points.knows_only("blob", P.LIVE, P.PRICES)
    got = points.last_published("blob")
    assert list(got) == [P.LIVE] and got[P.LIVE][0] == "sha2" and got[P.LIVE][2] == 102 and 0 <= got[P.LIVE][1] < 60


def test_nobody_else_writes_live_json_while_a_set_goes_up(site):
    whole(site)
    svc = site.w.svc
    svc.parts.command = [sys.executable, "-c", "import time; time.sleep(600)"]
    site.w.step(blocks=5, seconds=60)
    was, wrote, real = site.w.live()["block"], [], svc.publisher.publish
    svc.publisher.publish = lambda live, more: wrote.append(live["block"]) or real(live, more)
    svc.publisher.month_s, svc.publisher.price_s, svc.publisher.puts_left = (lambda: 30 * 86400.0), 20, lambda: 172_800 + 80_000
    site.w.step(blocks=5, seconds=60)
    assert not svc.sets.free() and wrote == [] and site.w.live()["block"] == was and svc.short()
    svc.parts.stop()


def test_after_a_full_hold_the_time_of_a_late_set_begins_anew(site):
    first = whole(site)
    points = site.w.source.points
    points.hold("mass", "a test", 7)
    for _ in range(10):
        site.w.now += 60
        site.w.chain.head += 5
        site.w.svc.prices.once()
    points.release("mass", "a test")
    site.w.now += 30
    site.w.chain.head += 3
    assert site.w.svc.prices.once() and site.set() == first


def test_the_ninety_minutes_of_a_wallet_file_begin_when_no_prices_json_names_it_any_more(site, monkeypatch):
    monkeypatch.setattr(TF, "unchanged", lambda *_a: False)
    real, says = TF.build, {"x": 0}
    monkeypatch.setattr(TF, "build", lambda b, *a: {**real(b, *a), "rules": f"test {says['x']}"})
    whole(site)
    svc, old = site.w.svc, f"trail/2-{site.doc()['trail']['2'][0]}.json"
    says["x"] = 1
    site.round(price=False)                                                                      # replaced, and prices.json still names the one of before
    for i in range(200):
        site.w.now += 60
        if i == 80:
            site.w.chain.head += 500
            svc.prices.doc = {**site.doc(), "trail": {k: list(v) for k, v in svc.prices.record.trail.items()}}
            site.store.put(P.PRICES, P.encode(svc.prices.doc), 60)
        svc.sets.tidy()
        if i < 80 + 89:
            assert old in site.store.names("trail/"), i
    svc.trails.tidied = 0.0
    site.w.now += 3600
    svc.sets.tidy()
    assert old not in site.store.names("trail/")


def test_with_sets_switched_off_a_named_set_keeps_its_scores_file(site):
    block = whole(site)
    svc = site.w.svc
    packs = Packs(svc.publisher, site.folder / "packs", N, lambda: site.w.now)                    # as with file_sets = false: no file behind the packs
    for _ in range(40):
        site.w.now += 60
        packs.tidy()
    assert site.look()["set"]["block"] == block
    packs.online = None
    for _ in range(40):
        site.w.now += 60
        packs.tidy()
    assert site.look()["set"]["block"] == block


def test_the_first_set_after_a_start_does_not_keep_the_scores_waiting(site, monkeypatch):
    """what the time does not reach comes with the next sets, and says until then of which block it is"""
    first = whole(site)
    site.again()
    monkeypatch.setattr(TF, "build", (lambda real: lambda b, *a: setattr(site.w, "now", site.w.now + 3) or real(b, *a))(TF.build))
    begun = []
    real = TF.TrailFiles.prepare
    monkeypatch.setattr(TF.TrailFiles, "prepare", lambda self, *a: (begun.append(site.w.now), real(self, *a), begun.append(site.w.now))[1])
    site.round()
    n = len(site.doc()["trail"])
    old = [x for x in site.doc()["trail"].values() if x[1] == first]
    assert begun[1] - begun[0] <= TF.SET_SLICE_S + 3 and 0 < len(old) < n
    assert set(status_page.set_of_files(site.w.svc)["older_wallet_files"].values()) == {first}
    site.round()
    site.round()
    assert all(x[1] == site.set() for x in site.doc()["trail"].values())


def test_trouble_with_deleting_is_said_once_and_when_it_is_over(site, monkeypatch, caplog):
    whole(site)
    sets = site.w.svc.sets
    monkeypatch.setattr(sets, "own", lambda: (_ for _ in ()).throw(OSError("the database is away")))
    sets._open = None
    caplog.clear()
    for _ in range(240):
        site.w.now += 5
        sets.tidy()
    assert caplog.text.count("the database is away") == 2
    monkeypatch.undo()
    sets.tidy()
    assert caplog.text.count("it works again") == 1


def test_a_number_that_becomes_known_later_makes_the_file_again(site):
    whole(site)
    b = next(iter(site.w.svc.cycle.trail_bundles.values()), None) or site.w.source.bundle(next(iter(site.w.source.points.current_subnets())), site.w.svc.outcome.block)
    b.extrinsics = {(5, 1): None}
    was = TF.seen_of(b)
    b.extrinsics = {(5, 1): 3}
    assert TF.seen_of(b).same != was.same
