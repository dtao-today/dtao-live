"""The live subnet pages in the service: the input folder, the builder as a process of its own, the files and what live.json says about them."""
from __future__ import annotations

import json
import sys
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from dtao_live import page_parts as PP
from dtao_live import status_page
from dtao_live.db.codec import Row
from dtao_live.model import Cls, Member, SubnetId
from dtao_live.pages import inputs
from dtao_live.reads import key_netuid
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_service import REG, World, pay

KIT = {"base": 9_716_609, "auto": {"block": 9_760_000, "map": {"1": False, "2": True}, "at": {}}}
BUILDER = """
import json, sys, pathlib
folder, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
res = json.loads((folder / "results.json").read_text())
out.mkdir(exist_ok=True)
html = {n: f"<div>SN{n} grade {v['L30']['grade']} lock {v['L30']['lock']['value']}</div>" for n, v in res["results"].items()}
faults = {"5": html.pop("5") and "SN5 page: a test"}
(out / "parts.json").write_text(json.dumps({"block": res["block"], "html": html, "faults": faults}))
"""


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    world = World(connect(request.param), tmp_path)
    kit = tmp_path / "kit"
    kit.mkdir()
    (kit / "facts.json").write_text(json.dumps(KIT))
    (tmp_path / "builder.py").write_text(BUILDER)
    world.svc.parts = PP.PageParts(world.source, world.nodes, tmp_path / "parts", kit, [sys.executable, str(tmp_path / "builder.py")], lambda: world.now)
    world.svc.publisher.detail_min_s = 300                                         # as settings.py has it
    table = world.state.table
    world.state.table = lambda b: table(b) | {key_netuid("SubtensorModule", "OwnerCutAutoLockEnabled", 2): b"\x01"}
    return world


def finish(w):
    """what the loop does every few seconds"""
    end = time.monotonic() + 20
    while w.svc.parts.running() and time.monotonic() < end:
        time.sleep(0.02)
    w.svc.finish_parts()


def file(w, n):
    return json.loads((w.out / f"sn/{n}.json").read_text())


# ---- the input folder
def test_the_folder_is_one_the_page_builder_reads(w):
    w.step(deep=True)
    snap = inputs.load(w.svc.parts.folder / "in")
    assert snap.block == w.chain.head and snap.netuids == [1, 2, 3, 4, 5, 6] and snap.hours == {}
    assert snap.extra["auto_lock"] == {"1": False, "2": True, "3": False, "4": False, "5": False, "6": False}
    assert snap.extra["gamma_blocks"] == {} and isinstance(snap.extra["timestamp_ms"], int)


def test_every_act_behind_a_link_is_in_the_folder(w):
    pay(w, 1, 1001, 555, 20_000, w.chain.head + 3)
    w.step(deep=True)
    snap = inputs.load(w.svc.parts.folder / "in")
    m = next(m for m in snap.members["1"] if m["coldkey"] == TR.ck(555))
    (block, idx), = m["evidence"]
    assert snap.acts[f"{block}:{idx}"] == {"src": TR.ck(1001), "dst": TR.ck(555), "event": "SubtensorModule.StakeTransferred", "extrinsic_index": 2, "alpha": 20_000 * TR.RAO}
    assert json.loads((w.svc.parts.folder / "in/members.json").read_text())["acts_alpha"] == "legs"


def rows_of(*events, block=5_395_566, xt=9):
    """(name, from, to, netuid, netuid2, TAO, alpha) as the store reads them; a leg has its wallet in `from`"""
    k = lambda n: None if n is None else TR.raw(n)  # noqa: E731
    return [Row(block, i, xt, "SubtensorModule." + e[0], ck=k(e[1]), ck2=k(e[2]), hk=k(3000), netuid=e[3], netuid2=e[4], amount=e[5], amount2=e[6]) for i, e in enumerate(events)]


def alphas(*events):
    rows = rows_of(*events)
    return [PP.act(r, rows)["alpha"] for r in rows if r.name in PP.IN_ALPHA]


def leg(name, who, netuid, tao, alpha):
    return ("Stake" + name, who, None, netuid, None, tao, alpha)


def moved(a, b, netuid, netuid2, tao, name="StakeTransferred"):
    return (name, a, b, netuid, netuid2, tao, None)


def test_the_amount_of_a_transfer_is_its_alpha_not_the_tao_the_event_names():
    """SN75, 5395566:5: 974.48 was shown for 20,000 alpha"""
    tao, alpha = 974_479_190_553, 19_999_999_050_922
    assert alphas(leg("Removed", 1, 75, tao, alpha), leg("Added", 2, 75, tao, alpha), moved(1, 2, 75, 75, tao)) == [alpha]
    assert alphas(leg("Removed", 1, 75, tao, alpha), leg("Added", 2, 75, tao, alpha), moved(1, 2, 75, 75, tao, "StakeAndHotkeyTransferred")) == [alpha]
    # to another subnet: what the receiver got there. With locked alpha the chain says so between the leg and the transfer
    assert alphas(leg("Removed", 1, 75, 90, 5_000), leg("Added", 2, 8, 89, 700), moved(1, 2, 75, 8, 90)) == [700]
    assert alphas(leg("Removed", 1, 75, 9, 50), leg("Added", 2, 75, 9, 50), ("LockMoved", 1, 2, 75, None, 40, None), moved(1, 2, 75, 75, 9)) == [50]


def test_several_transfers_of_one_extrinsic_keep_their_own_amounts():
    pair = lambda a, b, x: (leg("Removed", a, 75, x, 10 * x), leg("Added", b, 75, x, 10 * x), moved(a, b, 75, 75, x))  # noqa: E731
    assert alphas(*pair(1, 2, 5), *pair(1, 2, 7), *pair(1, 3, 9)) == [50, 70, 90]


def test_a_transfer_without_its_leg_has_no_amount():
    """none is better than a wrong one: not that of the transfer before, of another wallet or of another subnet"""
    first = (leg("Removed", 1, 75, 5, 50), leg("Added", 2, 75, 5, 50), moved(1, 2, 75, 75, 5))
    assert alphas(*first, moved(1, 2, 75, 75, 7)) == [50, None]
    assert alphas(leg("Added", 3, 75, 5, 50), moved(1, 2, 75, 75, 5)) == alphas(leg("Added", 2, 8, 5, 50), moved(1, 2, 75, 75, 5)) == [None]
    assert alphas(moved(1, 2, 75, 75, 5), leg("Added", 2, 75, 5, 50)) == [None]
    assert PP.act(rows_of(moved(1, 2, 75, 75, 5))[0])["alpha"] is None


def test_an_unread_wallet_is_not_in_the_folder(w):
    w.step(deep=True)
    sid, at = SubnetId(1, REG), w.chain.head
    w.source.points.apply_detection([Member(sid, TR.ck(777), Cls.PENDING, at, None, "undecided_control", ((at, 1),))], [], at)
    w.step(seconds=400)
    text = "".join(p.read_text() for p in (w.svc.parts.folder / "in").iterdir())
    assert TR.ck(777) not in text and '"pending"' not in text


def test_reasons_are_the_public_ones():
    r = {"grade": None, "why_unrated": "a possible link is not settled: 5" + "A" * 47, "lock": {"why_null": "nothing kept"}, "cut": {"why_null": None}, "rug": {"why_null": "ConnectionError at 10.0.0.1"},
         "flow": {"why_null": None}, "core_flow": {"why_null": None}}
    out = PP.public(r)
    assert "5AAA" not in json.dumps(out) and "10.0.0.1" not in json.dumps(out) and out["cut"]["why_null"] is None
    from dtao_live.score import RULES
    for keep in (RULES.NEW_VIEW_REASON, RULES.NOTHING_KEPT_REASON):
        assert PP.public(r | {"why_unrated": keep})["why_unrated"] == keep


def test_lock_changes_come_from_the_database(w):
    who = "0x" + TR.raw(1001).hex()
    w.chain.events[w.chain.head + 2] = [{"extrinsic_idx": 1, "event": {"module_id": "SubtensorModule", "event_id": "PerpetualLockUpdated",
                                                                       "attributes": {"coldkey": who, "netuid": 1, "enabled": False}}}]
    block = w.chain.head + 2
    w.step(deep=True)
    snap = inputs.load(w.svc.parts.folder / "in")
    assert snap.extra["lock_events"] == [[block, 1, "event", "SubtensorModule.PerpetualLockUpdated", {"coldkey": who, "netuid": 1, "enabled": False}]]
    assert snap.extra["block_ms"][str(block)] and snap.extra["auto_lock_at"] == {str(block): {"1": False}}          # off at the read before and after


# ---- auto-lock at an earlier block
def test_auto_lock_is_known_between_two_equal_reads_only():
    a = PP.AutoLock.of({"block": 100, "map": {"1": False, "2": True}, "at": {"90": {"1": True}}})
    a.read(200, {1: False, 2: False, 3: True})
    a.read(300, {1: False, 2: False, 3: True})
    assert [a.at(1, b) for b in (90, 95, 150, 300, 301)] == [True, None, False, False, None]
    assert [a.at(2, b) for b in (100, 150, 250)] == [True, None, False] and a.at(3, 150) is None and a.at(3, 200) is True
    assert PP.AutoLock.of(json.loads(json.dumps(a.doc()))).at(2, 250) is False


# ---- the files
def test_files_come_after_the_builder_and_live_json_names_them_next(w):
    w.step(deep=True)
    first = w.chain.head
    assert not (w.out / "sn").exists() and "file" not in w.live()["subnets"]["1"]
    finish(w)
    assert file(w, 1)["html"] == "<div>SN1 grade 0 lock 5.0</div>" and file(w, 1)["block"] == first and file(w, 1)["reg"] == REG and file(w, 1)["views"]["L30"]
    w.step()
    f = w.live()["subnets"]["1"]["file"]
    assert f["block"] == first and len(f["v"]) == 12 and f["time"].endswith("Z")
    assert "file" not in w.live()["subnets"]["5"]                                   # its page could not be made
    assert "SN5 page: a test" in w.svc.alerts.memory.all()["parts:some"].text


def test_the_builder_runs_once_per_interval(w):
    w.step(deep=True)
    finish(w)
    at = w.svc.parts.block
    w.step(seconds=120)
    assert w.svc.parts.block == at
    w.step(seconds=180)
    assert w.svc.parts.block == w.chain.head > at
    finish(w)
    w.step(seconds=120)
    assert w.live()["subnets"]["1"]["file"]["block"] == w.chain.head - 10            # unchanged content: looked at again, no upload
    assert file(w, 1)["block"] == at


def test_near_the_limit_every_fifteen_minutes_and_at_the_limit_not_at_all(w):
    w.step(deep=True)
    finish(w)
    w.svc.publisher.month_s, w.svc.publisher.puts_left = lambda: 86400.0, lambda: 1440 + 6 * 98 - 1
    at = w.svc.parts.block
    w.step(seconds=400)
    assert w.svc.parts.block == at
    w.step(seconds=500)
    assert w.svc.parts.block == w.chain.head
    finish(w)
    w.svc.publisher.puts_left = lambda: 1400
    at = w.svc.parts.block
    w.step(seconds=4000)
    assert w.svc.parts.block == at and w.live()["block"] == w.chain.head            # the table goes on


class Acted:
    """stands for the hourly update: subnet -> block of the last act of its owner side"""
    failed, note, gaps, first_state, of_older_rules = False, "", {}, 0, set

    def __init__(self):
        self.acted = {}

    def step(self, *_a):
        return False

    def due(self, _b):
        return None

    def cut_settings(self):
        return {}

    def acts_now(self, _b, cut, core):
        return cut, core


def test_the_file_of_a_subnet_whose_owner_acted_goes_up_with_the_score(w, tmp_path):
    (tmp_path / "builder.py").write_text(BUILDER + "import os\nopen(out / 'args', 'a').write(' '.join(sys.argv[3:]) + '\\n')\n")
    w.svc.hourly = Acted()
    w.step(deep=True)
    finish(w)
    first, begun = w.chain.head, w.svc.parts.started
    w.svc.hourly.acted = {1: first - 5, 2: first + 4, 5: first + 4}                       # SN1: in its file already. SN5 has no page
    w.svc.parts.left_out = {5: "SN5 page: a test"}
    w.step(blocks=10, seconds=60)
    finish(w)
    args = (w.svc.parts.run_in / "out/args").read_text().splitlines()
    assert args[-1].endswith("--only 2") and "--only" not in args[0] and w.svc.parts.started == begun and w.svc.parts.left_out == {5: "SN5 page: a test"}
    assert w.svc.publisher.pointers()[2].block == first + 10 and w.svc.publisher.pointers()[1].block == first
    w.step(blocks=10, seconds=60)
    assert w.svc.parts.block == first + 10                                               # nothing new: no run
    w.svc.hourly.acted[2] = w.chain.head + 3
    w.svc.publisher.puts_left = lambda: 10
    w.step(blocks=10, seconds=60)
    assert w.svc.parts.block == first + 10                                               # no uploads left for subnet files


def test_a_held_subnet_keeps_its_last_file_and_live_json_says_so(w):
    w.step(deep=True)
    finish(w)
    from dtao_live.held import Held
    from dtao_live.model import View
    real = w.svc.cycle.run

    def run(pin, deep):
        out = real(pin, deep)
        return out
    w.svc.cycle.run = run
    import dtao_live.service as SV
    made = SV.shown

    def shown(*a, **k):
        s = made(*a, **k)
        s.held[SubnetId(2, REG), View.L30] = Held(("score",), w.start, "a wallet is still being checked")
        return s
    SV.shown = shown
    try:
        at = file(w, 2)["block"]
        w.step(seconds=400)
        finish(w)
        w.step()
    finally:
        SV.shown = made
    f = w.live()["subnets"]["2"]["file"]
    assert f["held"] == 1 and f["block"] == at and file(w, 2)["block"] == at and "held" not in w.live()["subnets"]["1"]["file"]


def test_a_withheld_subnet_has_a_file_without_a_page(w):
    """the table says "pending": an older page beside it would say something else as if it were live"""
    w.step(deep=True)
    finish(w)
    assert file(w, 2)["html"]
    w.states.problem(SubnetId(2, REG), "layout", "x")
    w.step(seconds=400)
    finish(w)
    if SubnetId(2, REG) in w.svc.shown.withheld:
        assert file(w, 2)["html"] is None
    else:
        assert file(w, 2)["html"]                                                  # held: the last settled one stays


def test_a_builder_that_fails_or_hangs_is_told_and_the_table_goes_on(w):
    (w.svc.parts.folder.parent / "builder.py").write_text("import sys; print('REFUSED: no such thing', file=sys.stderr); sys.exit(2)")
    w.step(deep=True)
    finish(w)
    assert "no such thing" in w.svc.alerts.memory.all()["parts"].text and not (w.out / "sn").exists()
    (w.svc.parts.folder.parent / "builder.py").write_text("import time; time.sleep(60)")
    w.step(seconds=400)
    assert w.svc.parts.running() and w.live()["block"] == w.chain.head
    w.now += PP.LIMIT_S + 1
    w.svc.finish_parts()
    assert not w.svc.parts.running() and "longer than" in w.svc.alerts.memory.all()["parts"].text


def test_scores_off_no_file_is_named(w):
    w.step(deep=True)
    finish(w)
    w.source.points.hold("scores", "a test", w.chain.head)
    w.step(seconds=400)
    assert "file" not in w.live()["subnets"]["1"]


def test_the_files_of_a_run_are_not_on_the_disk(w, tmp_path):
    w.svc.parts.run_in = tmp_path / "run"
    w.step(deep=True)
    finish(w)
    assert file(w, 1)["html"] and sorted(p.name for p in (tmp_path / "parts").iterdir()) == ["auto_lock.json"]


def test_a_single_run_waits_for_its_pages(w):
    w.step(deep=True)
    assert not (w.out / "sn").exists()
    w.svc.wait_for_parts()
    assert file(w, 1)["html"] and "sn/1.json" in w.svc.published.sent


def test_stopping_the_service_ends_the_builder(w):
    (w.svc.parts.folder.parent / "builder.py").write_text("import time; time.sleep(60)")
    w.step(deep=True)
    assert w.svc.parts.running()
    w.svc.stopping = True
    w.svc.run(lambda _s: None)
    assert not w.svc.parts.running()


def test_switched_off_no_builder(w):
    w.svc.settings = replace(w.settings, publish_details=False)
    w.step(deep=True)
    assert not w.svc.parts.running() and w.svc.parts.block is None


def test_the_status_page_counts_the_uploads(w):
    w.step(deep=True)
    finish(w)
    p = status_page.collect(w.svc)["publishing"]
    assert p["uploads_this_month"] == 6 and p["limit_a_month"] == w.settings.blob_puts_month and p["subnet_pages"]["every_minutes"] == 5
    assert p["subnet_pages"]["block"] == w.chain.head and p["subnet_pages"]["left_out"] == {"5": "SN5 page: a test"} and isinstance(p["subnet_pages"]["seconds"], float)
    assert "uploads_this_month" in status_page.render(status_page.collect(w.svc))



def test_the_earlier_keys_of_an_owner_go_back_swap_by_swap() -> None:
    from dtao_live.detect import Swap
    swaps = [Swap(10, 1, "a", "b"), Swap(20, 1, "x", "y"), Swap(30, 2, "b", "c")]
    assert PP.keys_of("c", swaps) == [("a", 10), ("b", 30), ("c", None)] and PP.keys_of("z", swaps) == [("z", None)]


def test_the_price_at_the_start_of_a_window_goes_along_for_a_subnet_that_does_not_trade_yet():
    """SN109: without it the page said "no price yet" beside a price"""
    subnets = {n: SimpleNamespace(sid=SubnetId(n, reg)) for n, reg in ((7, 5), (109, 9_000_000), (142, 9_790_000), (143, 9_800_000))}
    out = SimpleNamespace(block=9_800_000, state=SimpleNamespace(subnets=subnets, idle_starts={30: {109: 41, 7: 99, 142: 6, 143: 3}, 180: {109: 40, 142: 6}}))
    assert PP.PageParts._idle_prices(out, {109: 44, 142: 5, 143: 3}) == {"9800000": {"109": 44, "142": 5, "143": 3}, "9584000": {"109": 41}, "9000000": {"109": 40}, "9790000": {"142": 6}}, \
        "SN7 trades by now; SN142 is younger than both windows, the page looks at its registration"
