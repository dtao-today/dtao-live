"""report.py: a score at a given block, and the comparison with the site's files"""
from __future__ import annotations

import gzip
import http.client
import json
import zlib

import pytest

from dtao_live import report as RP
from dtao_live.model import Cls, Member, SubnetId
from dtao_live.packs import FILE_MOST as K_MOST, File, pack
from dtao_live.reads import ReadError
from dtao_live.tests.test_service import REG, w  # noqa: F401 - the fixture


def test_the_service_scores_the_block_of_the_site_and_not_the_newest(w):  # noqa: F811
    site = w.chain.head + 7
    w.chain.head += 25
    assert RP.score_at(w.svc, site, lambda _s: None, say=lambda _t: None) and w.source.store.cursor()[0] == site
    assert json.loads((w.out / "live.json").read_text())["block"] == site
    members = {s.netuid: w.source.points.members(s) for s in w.source.points.current_subnets()}
    doc = {"snapshot": {"block": site}, "subnets": {str(n): {"views": {"on_180d": {"wallets": [{"coldkey": m.coldkey, "group": "Owner's wallets"} for m in ms]}}} for n, ms in members.items()}}
    live = json.loads((w.out / "live.json").read_text())
    out = RP.text(live, live, members, (RP.of_alignment(doc), "x"))
    assert "could not be read (why)" in RP.text(live, live, members, (None, "why"))[-1]
    assert "6 of 6 subnets equal" in "\n".join(out) and out[-1].endswith("no difference") and not [x for x in out if x.startswith("SN")]


def test_waits_for_a_newer_block_of_the_site():
    docs, slept = [{"block": 5}, {"block": 5}, {"block": 9}], []
    assert RP.next_block("https://x", 5, lambda _u: docs.pop(0), slept.append, say=lambda _t: None)["block"] == 9 and slept == [60, 60]
    with pytest.raises(ReadError, match="does not get past"):
        RP.next_block("https://x", 5, lambda _u: {"block": 5}, slept.append, tries=2, say=lambda _t: None)


K = {c: "5" + c * 47 for c in "abcdefghnrz"}                                    # wallets with the form of a real address


def test_every_link_that_differs_is_named():
    sid = SubnetId(1, REG)
    m = lambda c, cls, lo, **k: Member(sid, K[c], cls, lo, **k)  # noqa: E731
    ours = {1: [m("a", Cls.OWNER_KEY, 1), m("b", Cls.CONTROLLED, 5, sign="first_tao"), m("c", Cls.PAID, 5), m("c", Cls.CONTROLLED, 6, sign="router"),
                m("d", Cls.CONTROLLED, 200, sign="first_tao"), m("e", Cls.PAID, 5), m("f", Cls.PAID, 5, to_block=9), m("g", Cls.PENDING, 5)], 2: []}
    doc = {"snapshot": {"block": 100}, "subnets": {"1": {"views": {"on_180d": {"wallets": [{"coldkey": K[k], "group": g} for k, g in (
        ("a", "Owner's wallets"), ("b", "Paid by owner"), ("c", "Controlled by owner"), ("f", "Paid by owner"), ("h", "Large holders"))]}}}}}
    head, *rows = RP.links(ours, RP.of_alignment(doc), scored=100)
    assert "2 wallets equal" in head and "younger than the site's file: 1" in head and "paid wallet the file does not list: 1" in head
    assert "block 100;" in head and head.endswith("not compared, not all wallets named on the site now: SN2")
    assert rows == [f"SN1 {K['b']}: here controlled by first_tao since 5; site paid (another class)", f"SN1 {K['f']}: here not linked; site paid (only on the site)"]
    head, *rows = RP.links(ours, RP.of_alignment(doc), scored=99)                      # the site has seen one block more than we have
    assert head.endswith("the site's file is newer than block 99: SN1") and [x.endswith(", whose file is newer)") for x in rows] == [True, True]


def subnet(block=90, no=()):
    """one file of the site; no: checks without a value, which have no rows then"""
    rows = {("L30", "lock"): "a owner_key, z backer", ("L30", "rug"): "h large_holder, b paid", ("L30", "flow"): "b controlled", ("L180", "rug"): "a owner_key", ("L180", "cut"): "r router",
            ("L180", "flow"): "c passed_on", ("K30", "flow"): "n paid"}
    views = {v: {c: {"value": None if c in no else 1.0, "rows": [] if c in no else [{"coldkey": None, "group": "gamma_out"}, *({"coldkey": K[x.split()[0]], "group": x.split()[1]} for x in rows.get((v, c), "").split(", ") if x)]}
                 for c in ("lock", "rug", "cut", "flow")} for v in ("L30", "L180", "K30", "K180")}
    return {"block": block, "views": views}


ALL = {K["a"]: "owner", K["b"]: "controlled", K["r"]: "controlled", K["c"]: "paid"}


def put(folder, alignment, *files):
    """the site's files in a folder: live.json with prices.json and a pack of each of these beside it, and alignment.json"""
    (folder / "sn").mkdir(parents=True)
    for k, f in enumerate(files):
        (folder / f"sn/99-{k}.bin").write_bytes(f if isinstance(f, bytes) else pack(99, "t", {n: File("v", d["block"], "t", gzip.compress(json.dumps(d).encode())) for n, d in f.items()}))
    (folder / "prices.json").write_text(json.dumps({"block": 99, "packs": {"block": 99, "n": len(files)}}))
    (folder / "alignment.json").write_text(json.dumps(alignment))
    return str(folder / "live.json"), str(folder / "alignment.json")


OLD = {"snapshot": {"block": 50}, "subnets": {"1": {"views": {"on_180d": {"wallets": [{"coldkey": K["a"], "group": "Owner's wallets"}]}}}}}
OF_OLD = ({1: {K["a"]: "owner"}}, {1: 50}), "data/alignment.json"
NEW = [{"description": "the fields only"}, {"snapshot": {"block": 50}, "subnets": {"1": {"views": {"on_180d": {"wallets": []}}}}}, {"snapshot": {"block": 50}, "subnets": {"1": {"netuid": 1}}}, [], None, 5]


@pytest.mark.parametrize("alignment", [OLD, *NEW])
def test_the_wallets_come_from_the_live_files_with_and_without_values_in_alignment_json(tmp_path, alignment):
    assert RP.of_site(*put(tmp_path, alignment, {2: {"block": 99, "views": {}}}, {1: subnet()})) == (({1: ALL}, {1: 90}), "live subnet files")


@pytest.mark.parametrize("no", [("flow",), ("rug",), ("flow", "cut")])
def test_a_subnet_with_a_pending_check_is_not_compared(tmp_path, no):
    """it names no wallets for this check, and all of ours would be called "only here" """
    (wallets, _blocks), _source = found = RP.of_site(*put(tmp_path, OLD, {1: subnet(), 2: subnet(no=no)}))
    assert wallets == {1: ALL}
    head, *rows = RP.links({2: [Member(SubnetId(2, REG), K["d"], Cls.CONTROLLED, 5)]}, *found)
    assert "not all wallets named on the site now: SN2" in head and not [x for x in rows if x.startswith("SN2")]


def test_a_check_that_has_no_say_in_the_wallets_may_be_pending(tmp_path):
    assert RP.of_site(*put(tmp_path, OLD, {1: subnet(no=("lock",))}))[0][0][1].keys() == ALL.keys()


GOOD = pack(99, "t", {1: File("v", 90, "t", gzip.compress(json.dumps(subnet()).encode()))})
BOMB = pack(99, "t", {1: File("v", 90, "t", gzip.compress(bytes(K_MOST + 1)))})
NOT_JSON = pack(99, "t", {1: File("v", 90, "t", gzip.compress(b"<html>"))})
A_LIST = pack(99, "t", {1: File("v", 90, "t", gzip.compress(b'{"views": [1]}'))})


@pytest.mark.parametrize("bad", [b"", GOOD[:-20], GOOD[:2100], GOOD[:2048] + b"\x1f\x8b" + GOOD[2050:2060] + b"x" * 400, b'{"schema": "dtao-pack/1", "block": 1e999, "at": {"1": [0, 5, "v"]}}', BOMB, NOT_JSON, A_LIST])
def test_damaged_files_never_end_the_report(tmp_path, bad):
    assert RP.of_site(*put(tmp_path / "a", OLD, bad)) == OF_OLD
    found, why = RP.of_site(*put(tmp_path / "b", None, bad))
    assert found is None and "live subnet files: " in why and "data/alignment.json: " in why
    doc = {"block": 1, "subnets": {}}
    assert "0 of 0 subnets equal" in RP.text(doc, doc, {}, (found, why))[2] and "not compared" in RP.text(doc, doc, {}, (found, why))[-1]


@pytest.mark.parametrize("error", [EOFError(), zlib.error("x"), AttributeError("x"), http.client.IncompleteRead(b""), OverflowError("x"), RecursionError(), OSError("\x1b[31mred\nline")])
def test_no_error_of_the_connection_ends_the_report(monkeypatch, tmp_path, error):
    monkeypatch.setattr(RP, "of_packs", lambda _live: (_ for _ in ()).throw(error))
    assert RP.of_site(*put(tmp_path / "a", OLD)) == OF_OLD
    why = RP.of_site(*put(tmp_path / "b", None))[1]
    assert type(error).__name__ in why and why.isprintable()


def test_only_an_address_is_printed_as_a_wallet(tmp_path):
    odd = ["\x1b[2J" + K["a"], K["a"] + "\nSN9 all fine", 5, None, ["x"], "5" + "0" * 47, K["a"][:-1]]
    doc = subnet()
    doc["views"]["L180"]["flow"]["rows"] += [{"coldkey": x, "group": "paid"} for x in odd]
    assert RP.of_site(*put(tmp_path, OLD, {1: doc}))[0][0] == {1: ALL}
    wallets = OLD["subnets"]["1"]["views"]["on_180d"]["wallets"]
    assert RP.of_alignment({**OLD, "subnets": {"1": {"views": {"on_180d": {"wallets": [*wallets, *({"coldkey": x, "group": "Paid by owner"} for x in odd)]}}}}}) == OF_OLD[0]


@pytest.mark.parametrize("error", [http.client.IncompleteRead(b""), AttributeError("x"), TypeError("x"), ReadError("no block")])
def test_a_live_json_that_cannot_be_used_is_one_line(monkeypatch, capsys, error):
    monkeypatch.setattr(RP, "make", lambda *_a: (_ for _ in ()).throw(error))
    assert RP.main(["--config", "x"]) == 1 and capsys.readouterr().out.startswith(f"STOP: {type(error).__name__}")
