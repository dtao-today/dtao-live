"""The owner side's longs and shorts in the subnet files: what is in them, and that nothing else ever waits for them (owner_positions.py)"""
from __future__ import annotations

import json
import sys

import pytest

from dtao_live import owner_positions as OP
from dtao_live import page_parts as PP
from dtao_live import positions as X
from dtao_live import settings, status_page
from dtao_live.model import Cls, Member, SubnetId
from dtao_live.reads import ReadError
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_page_parts import KIT
from dtao_live.tests.test_service import RAO, REG, START, World, acc

OWN, CTL, PAID = TR.ck(1003), TR.ck(777), TR.ck(778)
BUILDER = """
import json, sys, pathlib
folder, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
res = json.loads((folder / "results.json").read_text())
out.mkdir(exist_ok=True)
(out / "parts.json").write_text(json.dumps({"block": res["block"], "html": {n: json.dumps(v["L30"].get("positions", "off")) for n, v in res["results"].items()}, "faults": {}}))
"""


@pytest.fixture(params=BOTH)
def w(request, tmp_path, monkeypatch):
    x = World(connect(request.param), tmp_path)
    x.svc.publisher.detail_min_s = 300
    x.svc.positions, x.open, x.asked = OP.OwnerPositions(x.source, x.nodes), [], []
    x.source.points.apply_detection([Member(SubnetId(3, REG), CTL, Cls.CONTROLLED, REG, None, "first_tao", ((REG, 1),), "made"), Member(SubnetId(3, REG), PAID, Cls.PAID, REG, None, "direct_payment", ((REG, 2),), "live")],
                                    [], x.source.points.detect_cursor())

    def read(r):
        x.asked.append(r.pin.block)
        if isinstance(x.open, Exception):
            raise x.open
        return x.open
    monkeypatch.setattr(X, "read", read)
    return x


def long_(who, tao, opened, kind=X.BUY_LONG, alpha=2000):
    return X.Position(3, who, kind, tao * RAO, alpha * RAO, opened=opened)


def shown(w, n=3, view="L30"):
    return json.loads((w.out / f"sn/{n}.json").read_text())["views"][view].get("positions", "off")


def lend(w, block, name, **x):
    w.chain.events.setdefault(block, []).append({"extrinsic_idx": 5, "event": {"module_id": "Lending", "event_id": name, "attributes": x}})


def test_the_owner_side_is_in_the_file_and_nobody_else(w):
    w.open = [long_(OWN, 100, START - 50), long_(CTL, 40, START - 60, X.LONG), long_(PAID, 7, START - 70), long_(TR.ck(9), 8, START - 70), X.Position(3, OWN, X.SHORT, 30 * RAO, 600 * RAO, 25 * RAO, opened=START - 80)]
    w.step(deep=True)
    on, off = shown(w), shown(w, view="K180")
    assert [(r["coldkey"], r["group"], r["kind"], r["tao"], r["alpha"], r["opened"]) for r in on["rows"]] == [
        (OWN, "owner_key", "long", 100, 2000, START - 50), (CTL, "controlled", "long", 40, 2000, START - 60), (OWN, "owner_key", "short", 25, 600, START - 80)]
    assert (on["longs_tao"], on["shorts_tao"], on["net_tao"]) == (140, 25, 115) and (off["longs_tao"], off["shorts_tao"], off["net_tao"], len(off["rows"])) == (100, 25, 75, 2)
    assert shown(w, 4) == {"longs_tao": 0, "shorts_tao": 0, "net_tao": 0, "rows": []}                    # nothing open is no gap
    assert len({r["id"] for r in on["rows"]}) == 3 and on["rows"][0]["time"].endswith("Z") and on["rows"][0]["close_pct"] < 0
    assert "5 open positions, 3 of them of an owner side" in status_page.collect(w.svc)["owner_positions"]


def test_the_opening_comes_from_the_event_or_from_our_own_pool(w):
    lend(w, w.chain.head + 3, "BuyLongOpened", who=acc(1003), netuid=3, lifted_tao=100 * RAO, lifted_alpha=2000 * RAO, collateral_locked=5000 * RAO, alpha_bought=1900 * RAO)
    w.open = [long_(OWN, 100, w.chain.head + 3), long_(CTL, 40, START - 20 * 7200)]
    w.step(deep=True)
    new, old = shown(w)["rows"]
    assert new["open_pct"] == pytest.approx(100 * ((2000 * (1 - X.FEE) / 1900) ** 2 - 1)) and new["about"] is False and new["tx"] == f"{new['opened']}-5"
    pool = w.svc.outcome.state.pools[3].tao_in / RAO
    assert old["open_pct"] == pytest.approx(100 * ((1 - 40 / pool) ** -2 - 1), rel=1e-6) and old["about"] is True and old["tx"] is None


def test_a_coldkey_swap_moves_the_position_and_keeps_its_opening(w):
    b = w.chain.head + 3
    lend(w, b, "BuyLongOpened", who=acc(1003), netuid=3, lifted_tao=100 * RAO, lifted_alpha=2000 * RAO, collateral_locked=5000 * RAO, alpha_bought=1900 * RAO)
    lend(w, b + 2, "PositionRekeyed", old=acc(1003), new=acc(777), netuid=3)
    w.open = [long_(CTL, 100, b)]
    w.step(deep=True)
    row, = shown(w)["rows"]
    assert (row["coldkey"], row["group"], row["opened"], row["tx"], row["about"]) == (CTL, "controlled", b, f"{b}-5", False) and row["open_pct"] > 10


@pytest.mark.parametrize("fault", [ReadError("no answer"), KeyError("opened_at")])
def test_when_it_cannot_be_read_scores_and_files_go_on_and_say_so(w, fault):
    w.open = fault
    w.step(deep=True)
    got = shown(w)
    assert got == {"longs_tao": None, "shorts_tao": None, "net_tao": None, "rows": [], "why": "not available at this block"}
    assert w.states.not_ok() == {} and w.svc.outcome.withheld == {} and w.view(3)[1] is not None and w.node.fails == 0
    assert "not known" in w.svc.positions.note and w.svc.published.failed == {}
    w.open = [long_(OWN, 100, START - 50)]
    w.step(seconds=700)
    assert shown(w)["longs_tao"] == 100


def test_after_a_good_read_the_card_keeps_its_values_and_names_their_block(w):
    """the last values, "as of block", as long as nothing newer can be read; without an earlier read there is no card"""
    w.open = [long_(OWN, 100, START - 50)]
    w.step(deep=True)
    good, other, block = shown(w), shown(w, 4), w.svc.outcome.block
    assert good["longs_tao"] == 100 and good["rows"] and "as_of" not in good and "as_of" not in other
    w.open = ReadError("no answer")
    for _ in range(2):
        w.step(seconds=700)
        assert w.svc.outcome.block > block and shown(w) == good | {"as_of": block} and shown(w, 4) == other | {"as_of": block}
    assert f"The cards show block {block}" in w.svc.positions.note
    sid, rows = w.svc.positions._last[1][3]
    w.svc.positions._last[1][3] = SubnetId(3, sid.reg_block - 1), rows                    # the number belonged to another subnet then
    w.step(seconds=700)
    assert shown(w) == OP.NOT_READ
    w.open = [long_(OWN, 70, START - 50)]
    w.step(seconds=700)
    assert shown(w)["longs_tao"] == 70 and "as_of" not in shown(w)


def test_switched_off_there_is_no_read_and_no_field(w):
    w.svc.positions = None
    w.open = [long_(OWN, 100, START - 50)]
    w.step(deep=True)
    assert shown(w) == "off" and w.asked == [] and status_page.collect(w.svc)["owner_positions"] == "off" and settings.Settings.owner_positions is False


def test_the_page_builder_gets_the_same(w, tmp_path):
    kit = tmp_path / "kit"
    kit.mkdir()
    (kit / "facts.json").write_text(json.dumps(KIT))
    (tmp_path / "builder.py").write_text(BUILDER)
    w.svc.parts = PP.PageParts(w.source, w.nodes, tmp_path / "parts", kit, [sys.executable, str(tmp_path / "builder.py")], lambda: w.now)
    w.open = [long_(OWN, 100, START - 50)]
    w.step(deep=True)
    w.svc.parts._run[0].wait()
    assert json.loads(w.svc.parts.ready().html[3])["longs_tao"] == 100


def test_the_opening_is_worked_out_once(w, monkeypatch):
    calls = []
    real = X.with_openings
    monkeypatch.setattr(X, "with_openings", lambda *a: calls.append(1) or real(*a))
    w.open = [long_(OWN, 100, START - 20 * 7200)]
    w.step(deep=True)
    for _ in range(3):
        w.step(seconds=700)
    assert len(calls) == 1 and len(w.asked) == 4 and shown(w)["rows"][0]["open_pct"] > 0


class Maps:
    def __init__(self, count):
        self.count = count

    def map(self, _pallet, item):
        return [((3, OWN), {"lifted_tao": 5, "lifted_alpha": 7, "opened_at": 9})] if item == "BuyLongPositions" else []

    def storage(self, keys):
        return {k: self.count.to_bytes(4, "little") for k in keys}


def test_a_map_that_is_not_complete_is_an_error():
    assert [p.opened for p in X.read(Maps(1))] == [9]
    with pytest.raises(ReadError, match="the chain counts 2"):
        X.read(Maps(2))


def test_a_subnet_that_was_not_looked_at_is_not_read_instead_of_empty():
    docs = {3: {"views": {"L30": {}}}, 4: {"views": {"L30": {}}}, 5: {"views": {}}}
    OP.add(docs, {3: []})
    assert docs[3]["views"]["L30"]["positions"]["longs_tao"] == 0 and docs[4]["views"]["L30"]["positions"] == OP.NOT_READ and docs[5] == {"views": {}}
