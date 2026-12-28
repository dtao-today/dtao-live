"""packs.py: the subnet files in packs. What a page unpacks is byte for byte the single file; the page is told of packs only when all are online"""
from __future__ import annotations

import gzip
import json
import random
import re

import pytest

from dtao_live import packs as K
from dtao_live import page_parts as PP
from dtao_live import publish as P
from dtao_live import service as S
from dtao_live import status_page
from dtao_live.packs import INDEX, NAME, Packs
from dtao_live.price_step import PriceStep
from dtao_live.tests.pgtest import another
from dtao_live.tests.test_page_parts import finish, w  # noqa: F401 - the fixture
from dtao_live.tests.test_publish import TOKEN, History

# ruff: noqa: F811


def doc(n, block, value=1.0, html="<div>x</div>"):
    return {"schema": P.SCHEMA, "block": block, "time": f"t{block}", "netuid": n, "reg": 5, "multisig": [], "views": {"L30": {"grade": 1, "lock": value}}, "html": html}


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def s(tmp_path):
    """(packs of 4, the folder of the store, the clock, the log)"""
    clock, log = Clock(), History()
    return Packs(P.Publisher(P.FolderSink(tmp_path / "store"), log), tmp_path / "kept", 4, clock), tmp_path / "store", clock, log


def online(folder, block, n=4):
    """what a page reads: netuid -> (v, block, the file)"""
    out = {}
    for k in range(n):
        b, files = K.unpack((folder / f"sn/{block}-{k}.bin").read_bytes())
        assert b == block and all(x % n == k for x in files)
        out |= files
    return out


NETS = range(1, 12)


def named(packs, block=None, n=None):
    """the prices.json that is online names the packs of this block; without a block those that are online now, 0 = none"""
    block, n = (packs.online, packs.online_n) if block is None else (block, n or packs.n)
    packs.publisher.sink.put(P.PRICES, P.encode({"schema": "dtao-prices/1", "block": 1} | ({"packs": {"block": block, "n": n}} if block else {})), 60)


# ---- the format
def test_unpacked_it_is_the_single_file_byte_for_byte(s, tmp_path):
    packs, store, _c, _log = s
    docs = {n: doc(n, 100, n / 7, f"<div>SN{n} ä−</div>") for n in NETS}
    single = P.Publisher(P.FolderSink(tmp_path / "single"), History())
    single.publish_files(docs)
    assert packs.take(docs, NETS) == 11 and packs.send(100, f"t{100}") and packs.online == 100
    got = online(store, 100)
    assert set(got) == set(NETS)
    for n, (v, block, body) in got.items():
        assert body == (tmp_path / f"single/sn/{n}.json").read_bytes() and json.loads(body)["v"] == v and block == 100


def test_a_page_can_take_its_part_by_the_index_alone(s):
    packs, store, *_ = s
    packs.take({n: doc(n, 100) for n in NETS}, NETS)
    packs.send(100, f"t{100}")
    raw = (store / "sn/100-3.bin").read_bytes()
    head = json.loads(raw[:INDEX])
    assert head["schema"] == "dtao-pack/1" and head["block"] == 100 and set(head["at"]) == {"3", "7", "11"}
    start, size, v = head["at"]["7"]
    assert json.loads(gzip.decompress(raw[start:start + size])) == {**doc(7, 100), "v": v} and head["time"] == "t100"
    assert sum(x[1] for x in head["at"].values()) + INDEX == len(raw)


def test_the_index_has_room_for_every_subnet_there_can_be():
    f = K.File("a" * 12, 99_999_990, "2026-12-24T14:00:00Z", b"x" * 1_500_000)                     # every one of them held
    assert len(K.pack(99_999_999, "2026-12-24T14:01:00Z", {4000 + i: f for i in range(25)})) > INDEX      # 142 subnets in 7 packs are 21 each
    with pytest.raises(ValueError, match="the index of 60 subnets"):
        K.pack(1, "", {4000 + i: f for i in range(60)})


# ---- what stays, what goes
def test_a_held_subnet_stays_with_its_last_good_file(s):
    packs, store, *_ = s
    packs.take({n: doc(n, 100) for n in NETS}, NETS)
    packs.send(100, f"t{100}")
    before = online(store, 100)
    packs.take({n: doc(n, 105, 2.0) for n in NETS if n != 7}, NETS)
    packs.send(105, f"t{105}")
    now = online(store, 105)
    assert json.loads((store / "sn/105-3.bin").read_bytes()[:INDEX])["at"]["7"][3:] == [100, "t100"]          # the page says of which time it is
    assert now[7] == before[7] and now[7][1] == 100 and all(now[n][1] == 105 and now[n][0] != before[n][0] for n in NETS if n != 7)


def test_same_content_keeps_its_name_and_gets_the_new_block(s):
    packs, store, *_ = s
    packs.take({7: doc(7, 100)}, NETS)
    packs.send(100, f"t{100}")
    assert packs.take({7: doc(7, 105)}, NETS) == 0 and packs.send(105, f"t{105}")
    (v, block, body), old = online(store, 105)[7], online(store, 100)[7]
    assert (v, body) == (old[0], old[2]) and block == 105 and packs.files[7].time == "t105"


def test_an_older_block_and_a_subnet_that_is_gone(s):
    packs, store, *_ = s
    packs.take({n: doc(n, 100) for n in NETS}, NETS)
    packs.take({7: doc(7, 90, 9.0)}, NETS)
    assert packs.files[7].block == 100
    packs.take({}, [n for n in NETS if n != 3])
    assert packs.send(100, f"t{100}") and 3 not in online(store, 100) and not list(packs.folder.glob("3-*"))


def test_after_a_restart_the_packs_are_whole_again(s):
    packs, store, clock, log = s
    packs.take({n: doc(n, 100) for n in NETS}, NETS)
    packs.send(100, f"t{100}")
    again = Packs(packs.publisher, packs.folder, 4, clock)
    assert again.files == packs.files and again.online == 100
    again.take({1: doc(1, 110, 3.0)}, NETS)
    assert again.send(110, f"t{110}") and set(online(store, 110)) == set(NETS)
    other = Packs(packs.publisher, packs.folder, 5, clock)                                   # another number of packs: the four that are there stay named until the five are up
    assert (other.online, other.online_n) == (110, 4)
    other.take({n: doc(n, 120) for n in NETS}, NETS)
    assert other.send(120, "t120") and (other.online, other.online_n) == (120, 5)


def test_a_key_in_a_text_never_goes_up(s, monkeypatch):
    packs, *_ = s
    packs.take({7: doc(7, 100)}, NETS)
    packs.take({7: doc(7, 105, html="<div>vercel_blob_rw_abcdef_123456789</div>")}, NETS)
    assert packs.files[7].block == 100


# ---- the store
def test_one_failed_upload_and_the_page_is_told_nothing(s, monkeypatch):
    packs, store, clock, _log = s
    packs.take({n: doc(n, 100) for n in NETS}, NETS)
    packs.send(100, f"t{100}")
    real = packs.publisher.sink.put

    def put(path, body, max_age):
        if path == "sn/105-2.bin":
            raise P.PublishError("HTTP 500")
        real(path, body, max_age)
    monkeypatch.setattr(packs.publisher.sink, "put", put)
    packs.take({n: doc(n, 105, 2.0) for n in NETS}, NETS)
    assert not packs.send(105, f"t{105}") and packs.online == 100 and "1 of 4" in packs.note
    monkeypatch.setattr(packs.publisher.sink, "put", real)
    assert packs.send(106, f"t{106}") and packs.online == 106
    named(packs)
    packs.tidy()
    clock.now += K.KEEP_S
    assert packs.tidy()
    assert sorted(p.name for p in (store / "sn").iterdir()) == [f"106-{k}.bin" for k in range(4)]           # the rest of the failed one is gone too


def test_old_packs_go_after_a_quarter_of_an_hour(s):
    packs, store, clock, _log = s
    for block in (100, 105, 110):
        packs.take({n: doc(n, block, float(block)) for n in NETS}, NETS)
        packs.send(block, f"t{block}")
        named(packs)
        packs.tidy()
        clock.now += 60
    assert len(list((store / "sn").iterdir())) == 12
    clock.now += K.KEEP_S - 90                                                     # 100 has not been named for 930 s, 105 for 870
    packs.tidy()
    assert {p.name.split("-")[0] for p in (store / "sn").iterdir()} == {"105", "110"}
    again = Packs(packs.publisher, packs.folder, 4, clock)                         # a new process finds what the one before left
    again.tidy()
    clock.now += K.KEEP_S
    again.tidy()
    assert {p.name.split("-")[0] for p in (store / "sn").iterdir()} == {"110"}
    (store / "sn/7.json").write_text("{}")
    assert again.off() == 4 and again.online is None and [p.name for p in (store / "sn").iterdir()] == ["7.json"]


def test_the_log_counts_every_upload_under_a_few_names(s):
    packs, _store, _clock, log = s
    for block in (100, 105):
        packs.take({n: doc(n, block, float(block)) for n in NETS}, NETS)
        packs.send(block, f"t{block}")
    assert {p for p in log.rows} == {f"sn/pack-{k}.bin" for k in range(4)}
    assert packs.publisher.pointers() == {}                                        # no single file
    assert P.LIVE in packs.publisher.off() and not (packs.publisher.sink.folder / "sn/pack-0.bin").exists()


def test_the_requests_to_the_real_store():
    calls, pages = [], [{"blobs": [{"pathname": "sn/1-0.bin"}], "hasMore": True, "cursor": "c1"}, {"blobs": [{"pathname": "sn/1-1.bin"}], "hasMore": False}]

    def call(req):
        calls.append(req)
        return 200, json.dumps(pages.pop(0)).encode() if req.get_method() == "GET" else b"{}"
    sink = P.BlobSink(TOKEN, "https://vercel.com/api/blob", call)
    sink.put("sn/1-0.bin", b"x", 3600)
    assert calls[-1].get_header("X-content-type") == "application/octet-stream" and calls[-1].get_header("X-cache-control-max-age") == "3600"
    assert sink.names("sn/") == ["sn/1-0.bin", "sn/1-1.bin"] and "cursor=c1" in calls[-1].full_url
    sink.delete([f"sn/1-{k}.bin" for k in range(60)])
    assert [len(json.loads(c.data)["urls"]) for c in calls[-2:]] == [50, 10] and calls[-1].full_url == "https://vercel.com/api/blob/delete" and calls[-1].get_method() == "POST"


def test_a_store_that_does_not_delete_stops_nothing(s, monkeypatch, caplog):
    packs, _store, clock, _log = s

    def no(_paths):
        raise P.PublishError("deleting old files: HTTP 404")
    monkeypatch.setattr(packs.publisher.sink, "delete", no)
    for block in (100, 105, 110):
        packs.take({n: doc(n, block, float(block)) for n in NETS}, NETS)
        assert packs.send(block, f"t{block}")
        named(packs)
        for _ in range(2):
            clock.now += K.KEEP_S
            packs.tidy()
    assert "HTTP 404" in caplog.text


# ---- in the service
@pytest.fixture
def p(w, tmp_path):
    """the service with packs of 5 and the price thread's step"""
    svc = w.svc
    svc.settings = PP.dataclasses.replace(w.settings, packs=5, pack_every_s=60)
    svc.packs = Packs(svc.publisher, tmp_path / "packs", 5, lambda: w.now)
    svc.prices = PriceStep(w.nodes, lambda: (w.source.points, P.Publisher(svc.publisher.sink, svc.publisher.history)), clock=lambda: w.now, ask_s=15, price_s=30)
    return w


def signpost(w):
    return json.loads((w.out / "prices.json").read_text())


def test_the_packs_go_up_right_behind_the_score_and_the_signpost_names_them(p):
    p.now = 1_700_000_000.0 + 12 * (p.chain.head + 10)
    p.step(deep=True)
    assert p.svc.packs.online is None
    finish(p)
    block = p.svc.outcome.block
    assert p.svc.packs.online == block and p.svc.prices.told.is_set() and p.svc.prices.packs == {"block": block, "n": 5}
    got = online(p.out, block, 5)
    assert set(got) == {1, 2, 3, 4, 6}                                             # SN5's page could not be made, and there is no older one
    assert "SN1 grade" in json.loads(got[1][2])["html"] and not list((p.out / "sn").glob("*.json"))
    assert "file" not in p.live()["subnets"]["1"]


def test_they_are_new_every_minute_and_named_in_prices_json(p):
    p.now = 1_700_000_000.0 + 12 * (p.chain.head + 10)
    seen = []
    p.step(deep=True)
    finish(p)
    assert p.svc.prices.once() and signpost(p)["packs"] == {"block": p.svc.packs.online, "n": 5}
    for _ in range(3):
        p.step(blocks=5, seconds=60)
        finish(p)
        assert p.svc.prices.once()
        seen.append(signpost(p)["packs"]["block"])
    assert seen == sorted(set(seen)) and seen[-1] == p.svc.outcome.block


def test_pages_that_are_ready_during_a_pass_go_up_before_its_scores_and_the_next_ones_begin_behind_it(p, monkeypatch):
    """they used to wait for the end of the pass, and the pages of every second score were never made (25 Dec: 193 s old in the middle, 336 at most)"""
    p.svc.cycle.between = p.svc.finish_parts                                        # as build() does it
    p.step(deep=True)
    first, parts, calls, seen = p.svc.outcome.block, p.svc.parts, [], []
    parts._run[0].wait()
    ready, score_all = parts.ready, p.svc.cycle.score_all
    monkeypatch.setattr(parts, "ready", lambda: calls.append(1) or (None if len(calls) == 1 else ready()))          # at the start of the pass the builder was still at work
    monkeypatch.setattr(p.svc.cycle, "score_all", lambda *a: seen.append(p.svc.packs.online) or score_all(*a))
    p.step(blocks=5, seconds=60)
    assert seen == [first] and parts.block == p.svc.outcome.block > first


def test_a_fault_while_the_ready_pages_go_up_does_not_cost_the_scores(p, caplog):
    p.step(deep=True)
    p.svc.cycle.between = lambda: (_ for _ in ()).throw(KeyError("a page"))
    before = p.svc.outcome.block
    p.step(blocks=5, seconds=60)
    assert p.svc.outcome.block > before and p.svc.outcome.results and p.svc.settled and "between the chain reads and the scores" in caplog.text


def test_while_scores_are_on_hold_the_last_good_packs_stay_named_and_online(p, tmp_path):
    """The page shows the last files when live data stops. No new packs are made, and none of the named ones is ever deleted, over a restart too"""
    p.now = 1_700_000_000.0 + 12 * (p.chain.head + 10)
    p.step(deep=True)
    finish(p)
    p.svc.prices.once()
    was = signpost(p)["packs"]
    p.source.points.hold("scores", "a test", p.chain.head)
    for _ in range(40):
        p.step(seconds=60, blocks=5)
        finish(p)
        p.svc.prices.once()
        p.svc.old_files()
        assert signpost(p)["packs"] == was and signpost(p)["live"] == p.live()["block"] and set(online(p.out, was["block"], 5)) == {1, 2, 3, 4, 6}
    again = Packs(p.svc.publisher, tmp_path / "packs", 5, lambda: p.now)
    assert (again.online, again.online_n) == (was["block"], 5)
    again.tidy()
    p.now += K.KEEP_S * 9
    again.tidy()
    assert online(p.out, was["block"], 5)


def test_the_status_page_and_the_limit_of_the_month(p):
    p.step(deep=True)
    finish(p)
    assert status_page.subnet_pages(p.svc)["packs"].startswith(f"block {p.svc.packs.online}: 5 packs") and p.svc.page_every() == 60
    p.svc.publisher.puts_left = lambda: 180_000
    p.svc.publisher.month_s = lambda: 30 * 86400.0
    p.svc.publisher.price_s = 20
    assert p.svc.page_every() == 600                                                # 172,800 belong to live.json and prices.json; what is left is for a round every 10 minutes: a page refuses what is older than 15
    p.svc.publisher.puts_left = lambda: 172_000
    assert p.svc.page_every() is None


# ---- nothing stays behind
def rounds(packs, clock, blocks, nets=NETS):
    for block in blocks:
        packs.take({n: doc(n, block, float(block)) for n in nets}, nets)
        assert packs.send(block, f"t{block}")
        named(packs)
        clock.now += 60
        packs.tidy()


def there(store):
    return sorted(p.name for p in (store / "sn").iterdir()) if (store / "sn").exists() else []


def there_as_paths(store):
    return [f"sn/{x}" for x in there(store)]


def test_the_store_does_not_list_its_files_and_the_old_packs_go_all_the_same(s, monkeypatch):
    packs, store, clock, _log = s

    def no(_prefix):
        raise P.PublishError("list of the files: HTTP 400")
    monkeypatch.setattr(packs.publisher.sink, "names", no)
    rounds(packs, clock, range(100, 415, 5))
    assert len(there(store)) <= 4 * (1 + K.KEEP_S // 60 + 1)
    assert "HTTP 400" in packs.problem()                                           # and somebody is told
    again = Packs(packs.publisher, packs.folder, 4, clock)                         # a new process knows them without a list
    clock.now += K.KEEP_S
    again.tidy()
    assert there(store) == [f"410-{k}.bin" for k in range(4)]
    with pytest.raises(P.PublishError):
        again.off()
    assert there(store) == [] and again.online is None                             # unpublish: what is known goes, then it says that the list failed


def test_the_owner_is_told_after_an_hour_without_deleting(s, monkeypatch):
    packs, store, clock, _log = s
    real, tries = packs.publisher.sink.delete, []

    def no(paths):
        tries.append(len(paths))
        raise P.PublishError("deleting old files: HTTP 500")
    rounds(packs, clock, [100, 105])
    monkeypatch.setattr(packs.publisher.sink, "delete", no)
    rounds(packs, clock, range(110, 110 + 5 * 60, 5))
    assert packs.problem() is None and max(tries) <= K.MOST
    n = len(tries)
    assert not packs.tidy() and len(tries) == n                                    # not twice within a minute
    clock.now += K.KEEP_S
    packs.tidy()
    assert re.search(r"could not be deleted for \d+ minutes, 24\d are known: .*HTTP 500", packs.problem())
    monkeypatch.setattr(packs.publisher.sink, "delete", real)
    clock.now += K.AGAIN_S
    assert packs.tidy() and packs.problem() is None and len(there(store)) == 4


def test_fewer_packs_and_no_packs_leave_none_of_the_old_ones(s):
    packs, store, clock, _log = s
    rounds(packs, clock, [100, 105])
    fewer = Packs(packs.publisher, packs.folder, 3, clock)
    assert (fewer.online, fewer.online_n) == (105, 4)                               # the page goes on with the four
    clock.now += K.KEEP_S * 9
    fewer.tidy()
    assert set(there(store)) >= {f"105-{k}.bin" for k in range(4)}
    rounds(fewer, clock, [110])
    clock.now += K.KEEP_S
    assert fewer.tidy() and there(store) == [f"110-{k}.bin" for k in range(3)]
    none = Packs(packs.publisher, packs.folder, 0, clock)
    clock.now += K.KEEP_S * 9
    assert none.online is None and not none.tidy() and len(there(store)) == 3       # prices.json still names them
    named(none, 0)
    clock.now += 60
    assert not none.tidy()                                                          # a page may still load them
    clock.now += K.KEEP_S
    assert none.tidy() and there(store) == [] and not (packs.folder / "names-dry.json").exists()


def test_off_and_on_again(s):
    """the packs of before are deleted while packs are off; the next start must not name them"""
    packs, store, clock, _log = s
    rounds(packs, clock, [100])
    none = Packs(packs.publisher, packs.folder, 0, clock)
    named(none, 0)
    none.tidy()
    again = Packs(packs.publisher, packs.folder, 4, clock)
    assert again.online == 100 and again.names == dict.fromkeys(there_as_paths(store))                       # soon again: they are still there
    clock.now += K.KEEP_S
    none.tidy()
    assert there(store) == []
    again = Packs(packs.publisher, packs.folder, 4, clock)
    assert again.online is None and again.names == {}
    rounds(again, clock, [105])
    assert again.online == 105 and len(there(store)) == 4


def test_any_order_of_restarts_and_settings_names_only_files_that_are_there(s):
    packs, store, clock, _log = s
    rng, block = random.Random(6), 100
    for _ in range(300):
        packs = Packs(packs.publisher, packs.folder, rng.choice((0, 0, 3, 4)), clock)
        for _round in range(rng.choice((0, 1, 1, 20))):
            block += 5
            if packs.n and rng.random() < 0.8:
                rounds(packs, clock, [block])
            else:
                if rng.random() < 0.7:                                                # else prices.json could not be written
                    named(packs, 0 if packs.online is None else None)
                clock.now += rng.choice((60, 60, 1000))
                packs.tidy()
            assert packs.paths(packs.online, packs.online_n) <= set(there_as_paths(store))
            if (store / "prices.json").exists() and (x := json.loads((store / "prices.json").read_text()).get("packs")):
                assert packs.paths(x["block"], x["n"]) <= set(there_as_paths(store))
    packs = Packs(packs.publisher, packs.folder, 0, clock)
    named(packs, 0)
    packs.tidy()
    clock.now += K.KEEP_S
    assert packs.tidy() and there(store) == []


def test_a_stop_between_the_upload_and_the_signpost(s, monkeypatch):
    packs, store, clock, _log = s
    rounds(packs, clock, [100])
    monkeypatch.setattr(packs, "_write", lambda name, body, real=packs._write: real(name, body) if name != "online-dry.json" else (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        packs.send(105, "t105")
    again = Packs(packs.publisher, packs.folder, 4, clock)
    clock.now += K.KEEP_S
    again.tidy()
    assert again.online == 100 and there(store) == [f"100-{k}.bin" for k in range(4)]


def test_too_many_subnets_for_one_index_is_a_message(s):
    packs, store, clock, _log = s
    rounds(packs, clock, [100])
    many = range(1, 300)
    packs.take({n: doc(n, 99, float(n)) for n in many}, many)
    assert not packs.send(105, "t105") and "packs must be higher" in packs.note and packs.online == 100 and len(there(store)) == 4


def test_without_public_scores_no_pack_is_named_and_the_old_ones_go(p, tmp_path):
    """publish_scores = false and a restart, publish_details is still true"""
    class Online(P.FolderSink):
        mode = "blob"
    p.now = 1_700_000_000.0 + 12 * (p.chain.head + 10)
    p.step(deep=True)
    finish(p)
    sink = Online(p.svc.publisher.sink.folder)
    out, was = P.Publisher(sink, p.svc.publisher.history), PP.dataclasses.replace(p.svc.settings, data_dir=str(tmp_path), publish_mode="blob", publish_prices=True, publish_details=True)
    on = PP.dataclasses.replace(was, publish_scores=True)
    packs, old = S.make_packs(on, out, True)
    assert packs.online is None and not packs.names and old is None                 # what a dry run made is not in the real store
    assert packs.files and S.make_packs(was, out, True) == (None, None)
    for kind in ("names", "online"):
        (tmp_path / f"packs/{kind}-dry.json").rename(tmp_path / f"packs/{kind}-blob.json")
    packs, old = S.make_packs(on, out, True)
    assert packs.online == p.svc.packs.online and old is None
    for off in (was, PP.dataclasses.replace(on, packs=0)):
        packs, old = S.make_packs(off, out, True)
        assert packs is None and old.n == 0 and old.online is None and len(old.names) == 5
    p.svc.packs, p.svc.old_packs, p.svc.settings, p.svc.publisher = None, old, was, out          # what build() makes of it
    p.svc.prices.packs = None
    old.clock = p.svc.clock
    p.svc.prices.once()
    assert "packs" not in signpost(p) and not p.svc.scores_go()
    assert status_page.subnet_pages(p.svc)["old_packs_to_delete"] == 5
    p.svc.old_files()
    assert p.svc.old_packs is old                                                   # prices.json is without them from now on
    p.now += K.KEEP_S
    p.svc.old_files()
    assert p.svc.old_packs is None and not list((p.out / "sn").glob("*.bin"))


# ---- the last files stay
def test_packs_are_kept_while_prices_json_cannot_be_written_and_go_when_it_was_seen_without_them(p, monkeypatch):
    p.now = 1_700_000_000.0 + 12 * (p.chain.head + 10)
    p.step(deep=True)
    finish(p)
    assert p.svc.prices.once()
    was, sink = signpost(p)["packs"], p.svc.publisher.sink
    put = sink.put

    def no_signpost(path, body, max_age):
        if path == P.PRICES:
            raise P.PublishError("upload of prices.json: TimeoutError")
        put(path, body, max_age)
    monkeypatch.setattr(sink, "put", no_signpost)
    for _ in range(40):                                                             # 40 minutes: before, they were gone after 15
        p.step(seconds=60, blocks=5)
        finish(p)
        assert not p.svc.prices.once()
        p.svc.old_files()
        assert signpost(p)["packs"] == was and online(p.out, was["block"], 5)
    assert p.svc.packs.online > was["block"] and len(list((p.out / "sn").glob("*.bin"))) <= 5 * 18          # those that nobody was ever told of go all the same
    monkeypatch.setattr(sink, "put", put)
    p.step(seconds=60, blocks=5)
    finish(p)
    assert p.svc.prices.once() and signpost(p)["packs"]["block"] == p.svc.packs.online
    p.svc.old_files()
    p.now += K.KEEP_S - 1
    p.svc.old_files()
    assert online(p.out, was["block"], 5)                                           # a page that is open may still ask for them
    p.now += K.AGAIN_S
    p.svc.old_files()
    assert not list((p.out / "sn").glob(f"{was['block']}-*")) and online(p.out, p.svc.packs.online, 5)


def test_an_upload_that_was_reported_as_failed_and_arrived_all_the_same(s):
    """what counts is what the store answers, not what we believe"""
    packs, store, clock, _log = s
    rounds(packs, clock, [100])
    packs.take({1: doc(1, 105, 5.0)}, NETS)
    packs.send(105, "t105")
    named(packs, 105)                                                               # arrived, while we count it as failed
    packs.take({1: doc(1, 110, 6.0)}, NETS)
    packs.send(110, "t110")
    for _ in range(40):
        clock.now += 60
        packs.tidy()
    assert there(store) == sorted(f"{b}-{k}.bin" for b in (105, 110) for k in range(4))


@pytest.mark.parametrize("answer", [None, b"", b"<html>", b"[]", b'{"schema": "other"}', b'{"schema": "dtao-prices/1", "packs": {"block": 1}}'])
def test_without_a_clear_answer_nothing_is_deleted_and_the_owner_is_told(s, monkeypatch, answer):
    packs, store, clock, _log = s
    rounds(packs, clock, [100, 105, 110])
    monkeypatch.setattr(packs.publisher.sink, "get", lambda _path: answer)
    for _ in range(80):
        clock.now += 60
        packs.tidy()
    assert len(there(store)) == 12 and "prices.json could not be read back" in packs.problem() and "8 are known" in packs.problem()


def test_the_store_is_asked_once_a_minute_and_only_when_it_can_change_something(s, monkeypatch):
    packs, _store, clock, _log = s
    real, asked = packs.publisher.sink.get, []
    monkeypatch.setattr(packs.publisher.sink, "get", lambda path: asked.append(path) or real(path))
    rounds(packs, clock, [100])
    assert not asked
    for block in range(105, 155, 5):
        packs.take({n: doc(n, block, float(block)) for n in NETS}, NETS)
        packs.send(block, "t")
        named(packs)
        for _ in range(6):
            clock.now += 10
            packs.tidy()
    assert 10 <= len(asked) <= 11
    clock.now += K.KEEP_S
    packs.tidy()
    n = len(asked)
    for _ in range(50):
        clock.now += 60
        packs.tidy()
    assert len(asked) == n


def test_with_a_lost_folder_the_packs_that_are_online_stay_the_ones_the_page_is_told_of(s, tmp_path):
    packs, store, clock, _log = s
    rounds(packs, clock, [100, 105])
    fresh = Packs(packs.publisher, tmp_path / "new", 5, clock)
    assert fresh.online is None
    fresh.adopt()
    assert (fresh.online, fresh.online_n) == (105, 4) and Packs(packs.publisher, tmp_path / "new", 5, clock).online == 105
    clock.now += K.KEEP_S * 9
    fresh.tidy()
    clock.now += K.KEEP_S
    fresh.tidy()
    assert there(store) == [f"105-{k}.bin" for k in range(4)]
    (store / "sn/105-2.bin").unlink()
    half = Packs(packs.publisher, tmp_path / "newer", 5, clock)
    half.adopt()
    assert half.online is None                                                      # one is missing: a page must not be sent there
    half.adopt()                                                                    # the store has answered: it is not asked again
    assert half.online is None


def test_a_store_that_is_silent_at_the_start_is_asked_again(s, tmp_path, monkeypatch):
    packs, _store, clock, _log = s
    rounds(packs, clock, [100])
    sink, asked = packs.publisher.sink, []
    get = sink.get
    monkeypatch.setattr(sink, "get", lambda path: asked.append(path))
    fresh = Packs(packs.publisher, tmp_path / "new", 5, clock)
    assert not fresh.adopt() and not fresh.adopt() and len(asked) == 1
    monkeypatch.setattr(sink, "get", get)
    assert not fresh.adopt()                                                        # not twice within a minute
    clock.now += K.AGAIN_S
    assert fresh.adopt() and (fresh.online, fresh.online_n) == (100, 4) and not fresh.adopt()


def test_a_long_pile_goes_in_parts(s):
    """21,600 files in one pass would take longer than the watcher of hanging programs allows"""
    packs, store, clock, _log = s
    packs.names = dict.fromkeys((f"sn/{b}-0.bin" for b in range(1, 2501)), clock.now)
    named(packs, 0)
    clock.now += K.KEEP_S
    left = []
    for _ in range(4):
        packs.tidy()
        left.append(len(packs.names))
        clock.now += K.AGAIN_S
    assert left == [1500, 500, 0, 0]


def test_prices_json_is_read_with_a_short_limit(monkeypatch):
    seen = []
    monkeypatch.setattr(P, "http", lambda req, timeout=30.0: seen.append(timeout) or (200, b"{}"))
    sink = P.BlobSink(TOKEN, "https://vercel.com/api/blob", P.http)
    sink.get(P.PRICES)
    sink.get(P.LIVE)
    assert seen == [P.READ_S, 30.0] and P.READ_S <= 10


def test_a_name_is_never_used_twice_and_has_its_form():
    assert NAME.fullmatch(K.name(9_792_214, 14)) and re.fullmatch(NAME, "sn/7.json") is None and another is not None
