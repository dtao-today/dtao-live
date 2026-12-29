"""past.py, the short test: which subnets it has, what it knows, and that every place says what it is"""
from __future__ import annotations

import errno
import gzip
import json
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from dtao_live import bootstrap as B
from dtao_live import held, miner_facts, past, publish, reads, recompute, report, settings, sign_inputs, status_page, uids, watch
from dtao_live.model import CheckValue, Cls, Member, Result, SubnetId, View
from dtao_live.pages import reasons
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.test_bootstrap import b, everything  # noqa: F401 - the fixture
from dtao_live.tests.test_cut_live import SID, D

FIRST = TR.REG - 500                              # SN1 begins inside, SN2 (a test below) before
KEY, LINKED, PAID = "5Key", "5Linked", "5Paid"


@pytest.fixture(autouse=True)
def whole_again():
    yield
    past._doc.clear()


@pytest.fixture
def short(tmp_path):
    past.write(tmp_path, 9_600_000, 20, 9_744_000)
    return tmp_path


def result(view, grade=4):
    c = CheckValue(1.0, 4)
    return Result(SubnetId(9, 9_700_000), view, 9_750_000, grade, None, c, c, c, c, c, 5, 6)


# ---------------------------------------------------------------- the rule
def test_without_the_file_nothing_is_short(tmp_path):
    past.begin(tmp_path)
    assert (past.first(), past.short(), past.words(), past.holds(1)) == (4_880_000, None, "", True)


def test_a_subnet_belongs_to_it_only_when_it_was_registered_after_the_first_block(short):
    past.begin(short)
    assert [past.holds(x) for x in (9_599_999, 9_600_000, 9_600_001)] == [False, False, True]
    assert past.first() == 9_600_000 and past.words(3).startswith("SHORT TEST: only the 3 subnets registered in the 20 days before block 9,744,000 or later.")


@pytest.mark.parametrize(("used", "keys", "linked"), [
    ({KEY: False, LINKED: False}, [], []), ({KEY: False, LINKED: True}, [], [LINKED]), ({KEY: True, LINKED: False}, [KEY], []), ({KEY: False}, [], [LINKED])])
def test_who_is_older_than_the_first_block(short, used, keys, linked):
    """a wallet that was only paid does not matter, and one that was not read counts as older"""
    rows = [Member(SID, KEY, Cls.OWNER_KEY, 1), Member(SID, LINKED, Cls.CONTROLLED, 1), Member(SID, PAID, Cls.PAID, 1)]
    assert past.older(rows, used) == (keys, linked)


def test_an_older_key_takes_every_value_out_and_an_older_linked_wallet_those_with_tracing(short):
    results = {v: result(v) for v in View}
    assert past.known(results, ([], [])) == results
    got = past.known(results, ([], [LINKED]))
    assert [got[v].grade for v in View] == [None, None, 4, 4] and got[View.K30] is results[View.K30]
    got = past.known(results, ([KEY], [LINKED]))
    assert all(r.grade is None and r.lock.value is None and r.price_rao == 5 and r.mcap_rao == 6 for r in got.values())
    why = got[View.L30].why_unrated
    assert KEY in why and held.by_rule(why)                                    # so an older score never stands in for it
    assert publish.public_reason(why) == past.WHY and reasons.word(past.WHY) == reasons.NOT_SCORED and "short test" in reasons.SAID[past.WHY]


# ---------------------------------------------------------------- every step on the small chain
def short_chain(b, second=FIRST - 1):  # noqa: F811
    """SN2 was registered before the first block"""
    table = b.w.state.table
    key = reads.key_netuid("SubtensorModule", "NetworkRegisteredAt", 2)
    b.w.state.table = lambda x: table(x) | {key: TR.u64(second)}
    past.write(b.s.data_dir, FIRST, 20, D)


def test_every_step_with_the_newer_subnet_alone(b, capsys, monkeypatch):  # noqa: F811
    short_chain(b)
    used = {}
    monkeypatch.setattr("dtao_live.cycle.existed", lambda _link, wallets: used.update(dict.fromkeys(wallets, False)) or dict.fromkeys(wallets, False))
    everything(b)
    out = capsys.readouterr().out
    assert set(b.subnets()) == {1} and set(b.all) == {1, 2} and b.book.doc["done"] == list(B.STEPS), out
    assert B.some_subnets(b).startswith("SHORT TEST: only the 1 subnets") and "SN1; 1 of them trade" in B.some_subnets(b)
    assert {sid.netuid for sid in b.points.current_subnets()} == {1} and set(b.points.slow_prices()[9_770_400]) == {1, 2}       # another owner's alpha has a value too
    assert not (TR.ck(556) in used) and TR.ck(1001) in used                                                                # the paid wallet is not asked about
    for _ in range(3):
        b.w.step()
    live = json.loads((Path(b.w.settings.publish_dir) / "live.json").read_text())
    assert set(live["subnets"]) == {"1"} and live["short_test"]["first_block"] == FIRST and "SHORT TEST" in live["short_test"]["text"]
    assert b.w.show(1)["v"]["L"]["al"][0] is not None or b.w.show(1)["s"]["30"][2] is not None
    status = status_page.collect(b.w.svc)
    assert status["short_test"].startswith("SHORT TEST") and "SHORT TEST" in status_page.render(json.loads(json.dumps(status)))


def test_with_an_older_owner_nothing_of_the_subnet_is_known(b, monkeypatch):  # noqa: F811
    short_chain(b)
    monkeypatch.setattr("dtao_live.cycle.existed", lambda _link, wallets: dict.fromkeys(wallets, True))
    everything(b)
    for _ in range(3):
        b.w.step()
    assert {r.why_unrated.split(":")[0] for r in b.w.svc.outcome.results} == {past.WHY} and not b.w.svc.outcome.withheld
    assert b.w.svc.cycle.rescore(SID)[View.L30].why_unrated == b.w.svc.outcome.results[0].why_unrated                       # the audit comes to the same


def test_when_the_first_use_could_not_be_read_nothing_is_known(b, monkeypatch):  # noqa: F811
    short_chain(b)

    def busy(_link, _wallets):
        raise reads.ReadError("busy")
    monkeypatch.setattr("dtao_live.cycle.existed", busy)
    everything(b)
    b.w.step()
    assert {r.grade for r in b.w.svc.outcome.results} == {None}


def test_a_proxy_or_staked_alpha_from_before_counts_as_well():
    """an owner account without a key, made before the first block and paid after it, has no entry in System.Account then, but a proxy on it"""
    who = {n: TR.ck(n) for n in (1, 2, 3, 4, 5)}
    keys = {n: [] for n in who}

    class Reader:
        def __init__(self, link, pin):
            self.link, self.pin = link, pin

        def storage(self, ks, again=()):
            for i, k in enumerate(ks):                                         # in the order of the wallets: account, staked hotkeys, proxies
                if len(ks) == 15:
                    keys[sorted(who, key=who.get)[i // 3]].append(k)
            on = {keys[1][0]: b"\0" * 4 + b"\1", keys[2][1]: b"\4" + b"x" * 32, keys[3][2]: b"\4" + b"y" * 40, keys[4][2]: b"\0" * 17, keys[4][0]: b"\0" * 80}
            return {k: on.get(k) for k in ks}
    link = SimpleNamespace(second=lambda: link)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(uids, "PinnedReader", Reader)
        m.setattr(uids, "pin_older", lambda _l, b: b)
        got = uids.existed(link, who.values())
    assert {n: got[ck] for n, ck in who.items()} == {1: True, 2: True, 3: True, 4: False, 5: False}
    assert keys[1][2].startswith(reads.prefix("Proxy", "Proxies")) and keys[1][0].startswith(reads.prefix("System", "Account")) and len({k for ks in keys.values() for k in ks}) == 15


def test_a_few_days_without_an_owner_change_or_a_miner_are_no_fault(short, tmp_path, monkeypatch):
    monkeypatch.setattr(sign_inputs, "PACKED", tmp_path / "known.json")
    monkeypatch.setattr(miner_facts, "PACKED", tmp_path / "facts.gz")
    sign_inputs.PACKED.write_text(json.dumps({"exchanges": [], "hubs": [], "mined": {}, "owner_changes": []}))
    miner_facts.PACKED.write_bytes(gzip.compress(json.dumps({"from_block": 1, "to_block": 2, "subnets": {"9": {"reg_block": 1, "registered": {}, "big": []}}}).encode()))
    miner_facts.load.cache_clear()
    try:
        assert sign_inputs.known().owner_changes == () and miner_facts.load().to_block == 2
        past._doc.clear()                                                       # in a whole installation an empty list is a fault, as before
        miner_facts.load.cache_clear()
        with pytest.raises(SystemExit, match="are empty"):
            sign_inputs.known()
        with pytest.raises(SystemExit, match="names no miners"):
            miner_facts.load()
    finally:
        miner_facts.load.cache_clear()


def test_a_dead_disk_stops_the_service_but_not_the_watcher(tmp_path, monkeypatch):
    """the watcher loads the settings too, and tells that the disk is gone"""
    past.write(tmp_path, 9_600_000, 20, 9_744_000)

    read = Path.read_text

    def dead(self, *a, **k):
        if self.name == past.FILE:
            raise OSError(errno.EIO, "Input/output error")
        return read(self, *a, **k)
    conf = tmp_path / "config.toml"
    conf.write_text((Path(settings.__file__).parent / "deploy/config.example.toml").read_text().replace('data_dir = "/data/work"', f'data_dir = "{tmp_path}"'))
    with monkeypatch.context() as m:
        m.setattr(Path, "read_text", dead)
        with pytest.raises(SystemExit, match="not known whether this is a short test"):
            settings.load(conf)
        assert settings.load(conf, watcher=True).data_dir == str(tmp_path) and past.short() is None
        with pytest.raises(SystemExit, match="secret"):                         # it came past the settings
            watch.main(["--config", str(conf)])
    for text in ("", "{", "{}", "[]", '{"first_block": null, "days": 14, "to": 9}'):     # a broken file is no answer
        (tmp_path / past.FILE).write_text(text)
        with pytest.raises(SystemExit, match="not known whether this is a short test"):
            settings.load(conf)
        assert settings.load(conf, watcher=True).data_dir == str(tmp_path) and past.short() is None
    (tmp_path / past.FILE).unlink()
    assert settings.load(conf).data_dir == str(tmp_path) and past.short() is None


# ---------------------------------------------------------------- it stays what it is
def boot(folder, **doc):
    b = SimpleNamespace(book=B.Book(folder / "bootstrap"), s=SimpleNamespace(data_dir=str(folder)))
    if doc:
        b.book.save(**doc)
    past.begin(folder)
    return b


def test_a_short_test_never_becomes_a_whole_installation_nor_the_other_way_round(tmp_path):
    B.one_kind(boot(tmp_path), None)
    B.one_kind(boot(tmp_path), 20)
    whole = boot(tmp_path, to=9_744_209)
    B.one_kind(whole, None)
    with pytest.raises(SystemExit, match="has, or is getting, the whole past"):
        B.one_kind(whole, 20)
    past.write(tmp_path, 9_600_000, 20, 9_744_209)
    B.one_kind(whole, 30)                                                       # it goes on as it was begun
    with pytest.raises(SystemExit, match="start --short goes on with it"):
        B.one_kind(whole, None)


@pytest.mark.parametrize("days", [0, 9, 46])
def test_the_number_of_days_has_limits(b, days):  # noqa: F811
    with pytest.raises(SystemExit, match="10 to 45 days"):
        B.choose(b, None, days)
    assert past.short() is None and "to" not in b.book.doc


def test_the_first_block_lies_the_days_before_the_last_one(b):  # noqa: F811
    B.choose(b, None, 20)
    assert (past.first(), b.book.to) == (D - 20 * 7200, D)
    b.w.chain.head += 7200
    B.choose(b, None, 20)                                                       # chosen once
    assert (past.first(), b.book.to) == (D - 20 * 7200, D)


def test_the_settings_of_every_program_bring_it(short, tmp_path):
    past._doc.clear()
    text = (Path(settings.__file__).parent / "deploy/config.example.toml").read_text()
    conf = tmp_path / "config.toml"
    conf.write_text(re.sub(r"^#? ?data_dir = .*$", "", text, flags=re.M).replace("dsn =", f'data_dir = "{short}"\ndsn =', 1))
    settings.load(conf)
    assert past.first() == 9_600_000


def test_a_short_test_waits_for_sqd_and_never_takes_the_blocks_from_the_node(short, monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(B, "load", lambda _p: SimpleNamespace(data_dir=str(short)))
    monkeypatch.setattr(B, "folders", lambda _s: None)
    monkeypatch.setattr(B, "Boot", lambda _s: SimpleNamespace(book=SimpleNamespace(to=9, doc={"to": 9})))
    monkeypatch.setattr(B, "choose", lambda *_a: 9)
    monkeypatch.setattr(B, "some_subnets", lambda _b: "SHORT TEST")
    monkeypatch.setattr(B, "run", lambda *a, **_k: ran.append(a[5]))
    assert B.main(["run", "--short", "20", "--node-after", "30", "--config", "x"]) == 0 and "SHORT TEST" in capsys.readouterr().out
    past._doc.clear()
    assert B.main(["run", "--node-after", "30", "--config", "x"]) == 0
    assert ran == [0, 30]


def test_the_plan_of_a_short_test_tells_its_requests(capsys):
    for url, calls_s, says in (("wss://mine.example", 5.0, "48 minutes at 5 a second"), ("wss://archive.chain.opentensor.ai:443", 5.0, "6 hours at the 0.7 a second that the free public"),
                               ("wss://archive.chain.opentensor.ai:443", 0.3, "13 hours at 0.3 a second")):
        B.show_plan(SimpleNamespace(s=SimpleNamespace(calls_s=calls_s, endpoints=[{"url": url}])), 14)
        assert f"a short test of 14 days: about 14,400 requests to the archive node, {says}" in capsys.readouterr().out


# ---------------------------------------------------------------- the report
def doc(block=9, **subnets):
    show = lambda x: {"show": {"v": {v: {"al": [x]} for v in recompute.VIEWS}, "s": {k: [0, x, x, x, x, x, x, x] for k in recompute.VIEWS.values()}}}  # noqa: E731
    return {"block": block, "rules": "r", "subnets": {n.removeprefix("n"): show(x) for n, x in subnets.items()}}


def test_the_report_names_what_is_not_known_and_compares_the_rest(short):
    why = f"{past.WHY}: x"
    results = [replace(result(v), sid=SubnetId(7, 9_700_000), why_unrated=why) for v in View] + [replace(result(v), sid=SubnetId(8, 9_700_000), why_unrated=why if v.tracing else None) for v in View]
    mine, site = doc(n7=0, n8=1, n9=2), doc(n1=3, n7=1, n8=1, n9=2)
    mine["subnets"]["8"]["show"]["v"]["L"]["al"], mine["subnets"]["8"]["show"]["s"]["30"] = ["pending"], [None] * 8
    a, b_, unknown, notes = report.short_test(mine, site, results)
    assert unknown == {7, 8} and set(a["subnets"]) == set(b_["subnets"]) == {"8", "9"}
    assert notes[0].startswith("SHORT TEST: only the 3 subnets") and "SN7: nothing is compared" in notes[1] and "SN8: nothing with Tracing on" in notes[2] and "1 older subnets" in notes[3]
    assert recompute.compare(a, b_)[1:] == ["2 of 2 subnets equal. A value may differ because the two blocks are not the same; make both files at nearly the same time"]
    b_["subnets"]["8"]["show"]["s"]["30k"][2] = 77                              # a real difference is still one
    assert any(x.startswith("SN8 30k") for x in recompute.compare(a, b_))
    assert set(mine["subnets"]) == {"7", "8", "9"}


def test_the_wallets_of_the_older_subnets_are_no_differences():
    """the first real run listed 2,726 of them"""
    site = ({1: {KEY: "owner"}, 9: {KEY: "owner"}}, {1: 100, 9: 101})
    got, source = report.only((site, "live subnet files"), {9, 8})
    assert got == ({9: {KEY: "owner"}}, {9: 101}) and source == "live subnet files"
    head = report.links({9: [Member(SID, KEY, Cls.OWNER_KEY, 1)]}, got, source)
    assert len(head) == 1 and "1 wallets equal" in head[0] and "no difference" in head[0]
    assert report.only((site, "x"), {8})[0] is None and report.only((None, "why"), {9}) == (None, "why")


# ---------------------------------------------------------------- the events since the last day point
class Portal:
    def __init__(self, head, cursor, service=None):
        self.pulled, self.loaded, self.at = [], [], cursor
        self.nodes = SimpleNamespace(head=head, poll=lambda: None)
        self.source = SimpleNamespace(store=SimpleNamespace(cursor=lambda: (self.at, service)))
        self.free, self.s = lambda: None, SimpleNamespace(dsn="x")


@pytest.mark.parametrize(("head", "service", "want"), [(20_000, None, [(10_001, 18_800)]), (11_500, None, []), (20_000, "0xaa", [])])
def test_the_blocks_since_come_from_sqd_unless_the_service_has_run(tmp_path, monkeypatch, head, service, want):
    p = Portal(head, 10_000, service)
    compared = []
    monkeypatch.setattr(B, "compare_blocks", lambda _b, _s, blocks, lately: compared.append((len(blocks), min(blocks) >= lately == 10_001)))
    p.book = B.Book(tmp_path)
    p.book.save(to=10_000)
    monkeypatch.setattr(B, "pull_events", lambda _b, _files, lo, hi, *_a: p.pulled.append((lo, hi)))
    monkeypatch.setattr(B.load_archive, "plan", lambda *_a: [])
    monkeypatch.setattr(B.load_archive, "load", lambda *_a: p.loaded.append(1))
    B.later(p)
    p.nodes.head += 5_000                                                      # a second try after a stop asks for the same blocks
    B.later(p)
    assert p.pulled == want * 2 and len(p.loaded) == len(p.pulled) and compared == [(B.LATER_SAMPLE, True)] * len(p.pulled)


def test_blocks_that_are_loaded_but_not_compared_are_compared_on_the_next_try(tmp_path, monkeypatch):
    """the archive node was busy, or the blocks differ: the same command must not take them as they are"""
    p, answers, asked = Portal(20_000, 10_000), [reads.ReadError("busy"), [12_345], []], []
    p.book = B.Book(tmp_path)
    p.book.save(to=10_000)

    def compare(_b, _s, blocks, lately):
        asked.append((blocks, lately))
        if isinstance(x := answers.pop(0), Exception):
            raise x
        return x
    for name, fn in (("pull_events", lambda _b, _f, lo, hi, *_a: p.pulled.append((lo, hi))), ("compare_blocks", compare)):
        monkeypatch.setattr(B, name, fn)
    monkeypatch.setattr(B.load_archive, "plan", lambda *_a: [])
    monkeypatch.setattr(B.load_archive, "load", lambda *_a: setattr(p, "at", 18_800))
    with pytest.raises(reads.ReadError, match="busy"):
        B.later(p)
    p.nodes.head += 5_000
    with pytest.raises(SystemExit, match=r"blocks \[12345\] are not those"):
        B.later(p)
    B.later(p)
    assert p.pulled == [(10_001, 18_800)] and answers == [] and asked == [asked[0]] * 3


def test_the_blocks_since_are_compared_and_no_block_is_made_up(tmp_path, monkeypatch):
    p = Portal(None, 10_000)
    p.book = B.Book(tmp_path)
    p.book.save(to=10_000)
    with pytest.raises(reads.ReadError, match="no node says"):
        B.later(p)
    assert "later" not in p.book.doc
    p.nodes.head = 20_000
    for name, fn in (("pull_events", lambda *_a: None), ("compare_blocks", lambda *_a: [12_345])):
        monkeypatch.setattr(B, name, fn)
    monkeypatch.setattr(B.load_archive, "plan", lambda *_a: [])
    monkeypatch.setattr(B.load_archive, "load", lambda *_a: None)
    with pytest.raises(SystemExit, match=r"blocks \[12345\] are not those of the archive node"):
        B.later(p)
