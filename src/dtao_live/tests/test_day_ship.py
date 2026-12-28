"""Old days that the release brings for new links (day_ship.py): used only where they are needed and fit, never a loss, and the same scores as with days that were read."""
import hashlib
import json
import random
import zipfile
from dataclasses import replace

import pytest

from dtao_live import cut_days as CD
from dtao_live import day_ship as DS
from dtao_live.class_change import WAS, WAS_LOCK
from dtao_live.cut_gone import MARK
from dtao_live.cut_live import DbEvents, differences
from dtao_live.model import DayPart, SubnetId, View
from dtao_live.tests.pgtest import BOTH, connect, near
from dtao_live.tests.test_cut_days import OWNER, A, B
from dtao_live.tests.test_cut_days import SID as DAY_SID
from dtao_live.tests.test_cut_days_links import HISTORIES, WS, about, links, now, world
from dtao_live.tests.test_cut_hourly import ACTIVE, DAY, HOUR, SID, D, HourWorld, W, link
from dtao_live.tests.test_cut_hourly import OWNER as PAYER
from dtao_live.tests.test_detect import key

LATE = D + 3 * HOUR
X, Y, Z = WS[:3]


def no_archive(w):
    """our own node alone: it has the state from just before D on, and nothing older"""
    w.node.keep_blocks, w.node.has_state = 1, lambda b: D - 400 <= b <= w.chain.head


def timeline(w, archive=True, linked=True):
    """the same life of a host: the first day, an hour, then a new controlled wallet and a later hour"""
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    if not archive:
        no_archive(w)
    if linked:
        link(w)
    w.to(LATE + 3)
    w.step(blocks=2)
    assert w.points.hour_cursor() == LATE, w.svc.hourly.note
    return w


def values(w):
    """view -> (block, value, grade, parts) of the last hour, both checks"""
    return {(name, v): (b, x.value, x.grade, x.parts, c) for name in ("cut", "core_flow") for v, (b, x, c) in w.points.kept_checks(SID, name, 2**31 - 1).items()}


@pytest.fixture
def pair(tmp_path, monkeypatch):
    """(the rehearsal with an archive, whose days went into the file; a function that makes a host)"""
    monkeypatch.setattr(DS, "PACKED", tmp_path / "day_parts.zip")
    for name in "ab":
        (tmp_path / name).mkdir()
    first = timeline(HourWorld(connect("duck"), tmp_path / "a"))
    DS.pack(DS.PACKED, [(SID, first.points.day_parts(SID, 0, D), {(1, PAYER, 5): True})])
    return first, lambda kind="duck": HourWorld(connect(kind), tmp_path / "b")


@pytest.mark.parametrize("kind", BOTH)
def test_a_score_with_a_shipped_day_is_the_one_with_the_day_read_by_the_service(pair, kind):
    first, host = pair
    w = timeline(host(kind), archive=False)
    assert w.points.day_parts(SID, 0, D) == first.points.day_parts(SID, 0, D) and w.svc.hourly.gaps == {} == w.svc.hourly.waits
    assert values(w) == values(first) and values(w)["cut", View.L30][1] is not None and W in values(w)["cut", View.L30][4]["side"]
    assert w.points.miner_reads(1).get(f"1|{PAYER}|5") is True and w.cut() == first.cut()


def test_without_the_link_nothing_is_touched_and_a_second_start_changes_nothing(pair):
    _first, host = pair
    w = timeline(host(), linked=False)
    days = w.points.day_parts(SID, 0, D)
    assert f"covers:{W}" not in days[0].parts and w.svc.hourly.looked == {} and w.points.miner_reads(1) == {}
    link(w)
    w.hour(LATE + HOUR)
    made = w.points.day_parts(SID, 0, D)
    assert made[0].parts[f"covers:{W}"] == 1
    w.svc.hourly.looked.clear()                                              # a new process
    w.hour(LATE + 2 * HOUR)
    assert w.points.day_parts(SID, 0, D) == made


def test_a_stop_while_the_days_are_stored_leaves_the_old_ones_and_the_next_pass_goes_on(pair, monkeypatch):
    first, host = pair
    w, keep, stops = host(), type(first.points).add_day_parts, [1]

    def stop(self, parts):
        keep(self, parts)
        if stops and any(p.parts.get(f"covers:{W}") and p.to_block == D for p in parts):
            stops.pop()
            raise RuntimeError("killed")
    monkeypatch.setattr(type(first.points), "add_day_parts", stop)
    w.begin()
    w.emissions(D + 40)
    w.hour(D + HOUR)
    no_archive(w)
    link(w)
    w.to(LATE + 3)
    while stops:
        w.step(blocks=2)
    old = w.points.day_parts(SID, 0, D)
    assert not stops and f"covers:{W}" not in old[0].parts and w.points.miner_reads(1) == {}
    for _ in range(3):
        w.step(blocks=2)
    assert w.points.hour_cursor() == LATE and values(w) == values(first)


@pytest.mark.parametrize("raw", [None, b"", b"PK\3\4 no zip", "cut", "json", "reg", "shape", "wallet"])
def test_a_missing_or_broken_file_is_as_no_file(pair, raw, caplog):
    first, host = pair
    whole = DS.PACKED.read_bytes()
    if raw is None:
        DS.PACKED.unlink()
    elif isinstance(raw, bytes):
        DS.PACKED.write_bytes(raw)
    elif raw == "cut":
        DS.PACKED.write_bytes(whole[:400] + bytes(60) + whole[460:])
    else:
        with zipfile.ZipFile(DS.PACKED, "w") as z:
            z.writestr("1.json", {"json": "{", "reg": '{"reg":1,"days":[],"miners":[]}', "shape": '{"reg":%d,"days":[[1]],"miners":[]}' % SID.reg_block,
                                 "wallet": '{"reg":%d,"days":[],"miners":[["5abc",1,1]]}' % SID.reg_block}[raw])
    w = timeline(host(), archive=False)
    cut = values(w)["cut", View.L30]
    assert cut[1] is None and f"covers:{W}" not in w.points.day_parts(SID, 0, D)[0].parts
    assert ("cannot be used" in caplog.text) == (raw not in (None, "reg"))
    assert first.cut().value is not None


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-1e999", "1" + "0" * 400, '"7"', "true", "[1]", "{}"])
def test_a_bad_value_costs_its_own_day_and_no_other(tmp_path, bad, caplog):
    path = tmp_path / "x.zip"
    good, next_ = (json.dumps([a, a + 7200, {"mined": 5, "take": None, f"covers:{X}": 1}]) for a in (SID.reg_block, SID.reg_block + 7200))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("1.json", '{"reg":%d,"miners":[],"days":[%s,%s]}' % (SID.reg_block, good.replace("5,", bad + ",", 1), next_))
    days, _miners = DS.shipped(SID, path)
    assert [a for a, _b in days] == [SID.reg_block + 7200] and caplog.text.count("1 shipped days of SN1 cannot be used") == 1
    with pytest.raises((ValueError, OverflowError)):
        DS.contents(path)


def test_a_lock_event_of_another_form_costs_its_own_day_too(tmp_path):
    path = tmp_path / "x.zip"
    DS.pack(path, [(SID, [DayPart(SID, SID.reg_block, A, {"lock_ev:9:x": 1}), DayPart(SID, A, B, {"mined": 1})], {})])
    assert list(DS.shipped(SID, path)[0]) == [(A, B)]


def test_the_build_sees_what_the_file_has(tmp_path):
    path = tmp_path / "x.zip"
    first, last = (replace(day([X, *more]), sid=SID, from_block=a, to_block=a + 7200) for a, more in ((A, [Y]), (A + 7200, [])))
    DS.pack(path, [(SID, [first, last], {(1, key(1), 9): False})], {7: {"OH|a": None}, 9: {}})
    got = DS.contents(path)
    assert got == ({1: (A, A + 14_400, 2, frozenset({OWNER, X}))}, hashlib.sha256(path.read_bytes()).hexdigest(), (7, 9, 2))
    DS.pack(path, [(SID, [first, replace(last, from_block=A + 7300)], {})])
    with pytest.raises(ValueError, match="hole"):
        DS.contents(path)
    with pytest.raises(FileNotFoundError):
        DS.contents(tmp_path / "none.zip")


def test_the_open_day_of_the_release_is_used_only_when_nothing_of_it_is_missing(tmp_path, monkeypatch):
    """a host that installs more than about 23 hours after the export: some blocks are neither in the file nor on its node any more"""
    monkeypatch.setattr(DS, "PACKED", tmp_path / "day_parts.zip")
    w = HourWorld(connect("duck"), tmp_path)
    late, keeps = w.svc.checks, [0]
    w.node.keep_blocks, w.node.has_state, w.node.head = 1, None, D + DAY
    monkeypatch.setattr("dtao_live.cut_live.gone", lambda _nodes, b: b < keeps[0])
    world = CD.World(late.points.cut_values(), DbEvents(w.source, D + DAY), {}, {})
    points = {*world.points(1, D, D + DAY), *range(D, D + DAY, 1800)}
    day_, half = (SID, D, D + DAY), D + 3600

    def file(blocks):
        DS.PACKED.unlink(missing_ok=True)
        DS.pack(DS.PACKED, [], {b: {f"OH|{W}": None} for b in blocks})
        DS._blocks.cache_clear()
    file(b for b in points if b < half)
    for keeps[0], want in ((D - 400, False), (half - 100, True), (max(b for b in points if b < half) + 1, True), (min(b for b in points if b >= half) + 1, False), (D + DAY, False)):
        assert late._brought(world, day_, {W}) is want, keeps
    keeps[0] = half - 100
    assert late._brought(world, day_, {W, key(3)}) is False                                      # a wallet that the release does not know
    file(b for b in points if D < b < half)
    assert late._brought(world, day_, {W}) is False
    DS.PACKED.unlink()
    assert late._brought(world, day_, {W}) is False


def test_a_host_that_gets_the_release_a_day_later_needs_no_archive_either(tmp_path, monkeypatch):
    """the file ends inside a day. The host installs in the next one: the whole day between was made without the new wallet, and its node has lost the start of it"""
    monkeypatch.setattr(DS, "PACKED", tmp_path / "day_parts.zip")
    made, start = {}, D + 4 * HOUR
    for name in "ab":
        (tmp_path / name).mkdir()
        w = made[name] = HourWorld(connect("duck"), tmp_path / name)
        w.begin()
        w.emissions(D + 40)
        w.emissions(D + 6000)
        w.hour(D + HOUR)
        if name == "a":
            link(w)
            w.hour(start)
            DS.pack(DS.PACKED, [(SID, w.points.day_parts(SID, 0, D), {})], w.points.hour_values().by)
        w.to(D + DAY + 3)
        for _ in range(3):
            w.step(blocks=2)
        assert w.points.cut_cursor() == D + DAY, w.svc.checks.note
        if name == "b":
            assert f"covers:{W}" not in w.points.day_parts(SID, D, D + DAY)[0].parts
            w.node.keep_blocks, w.node.has_state = 1, lambda b, w=w: start - 60 <= b <= w.chain.head
            link(w)
        w.hour(D + DAY + 2 * HOUR)
        w.step(blocks=2)
    a, b = made["a"], made["b"]
    assert b.svc.hourly.waits == {} and [p.from_block for p in b.points.day_parts(SID, 0, D + DAY)] == [ACTIVE, D]
    for x, y in zip(a.points.day_parts(SID, 0, D + DAY), b.points.day_parts(SID, 0, D + DAY), strict=True):
        diff = [k for k in differences(x, y) if not k.startswith("lock_start_")]                  # a day made again knows them only where a window begins: from our lock maps
        assert y.parts[f"covers:{W}"] == 1 and MARK not in y.parts and diff == []
    one, two = values(a), values(b)
    assert one.keys() == two.keys() and all(near(one[k][1:3], two[k][1:3], 1e-6) for k in two)


# ---- which day takes the place of which
def who(side=(), paid=()):
    s = frozenset({OWNER, *side})
    return CD.Who(frozenset({OWNER}), s, frozenset(), s | frozenset(paid))


def day(side=(), paid=(), **more):
    return DayPart(DAY_SID, A, B, {"new_alpha": 7200, "owner_slot": 1296.0, "validator_slot": 2952.0, "mined": 2952.0, "mined_unknown": 100.0, "take": 5.0, "locks": 1, "pieces": 1}
                   | {f"covers:{x}": 1 for x in (OWNER, *side)} | {f"covers_lock:{x}": 1 for x in (OWNER, *side, *paid)} | more)




def use(old, new, w=None):
    """without the mark that each of them has: the payouts are worked out again (paid_miners.py)"""
    got = DS.better([old], {(new.from_block, new.to_block): new}, w or who([X]))
    assert all(p.parts[CD.AGAIN] == 1 for p in got)
    return [replace(p, parts={k: v for k, v in p.parts.items() if k != CD.AGAIN}) for p in got]


def test_only_the_same_day_with_more_of_what_is_needed_is_used():
    old, new = day(), day([X])
    assert use(old, new) == [new]
    assert use(old, new, who()) == [] == use(new, new) == use(old, day([Y]))                      # nobody needs it; it is there; it does not help
    assert use(old, replace(new, from_block=A + 1)) == [] == use(old, replace(new, to_block=B - 1))
    assert use(old, new, who([X, Y])) == [new]                                                    # one wallet less to ask an archive for


@pytest.mark.parametrize("change", [{"new_alpha": 7300}, {"owner_slot": 1300.0}, {"mined": 2900.0}, {"take": None}, {"mined": None}, {MARK: 3}])
def test_a_day_with_other_or_missing_facts_stays_out(change):
    assert use(day(), day([X], **change)) == []


def test_what_the_stored_day_has_is_never_lost():
    new = day([X])
    assert use(day([Y]), new, who([X, Y])) == [] == use(day(**{WAS + Y: 1}), new, who([X, Y]))    # an owner-side wallet, also one that is out for a while
    add = f"lock_ev:{A + 5}:7:add:{Z}"
    old = day(paid=[Z], **{f"mined:{Z}": 60.0, f"inc:{Z}": .02, f"inc:{Z}@1": .03, f"lock_start_perm:{Z}": 9, f"lock:{Z}": 12, add: 3})
    got, = use(old, new, who([X], [Z]))
    assert got.parts == new.parts | {WAS_LOCK + Z: 1, f"mined:{Z}": 60.0, f"inc:{Z}": .02, f"inc:{Z}@1": .03, f"lock_start_perm:{Z}": 9, f"lock:{Z}": 12, add: 3, "mined_unknown": 40.0}
    assert CD.outdated(got, who([X], [Z])) and CD.uncovered(got, who([X], [Z])) == (frozenset(), frozenset())                 # made again from our events, no chain read
    clash = day([X], **{f"lock_ev:{A + 5}:7:add:{OWNER}": 3})
    assert use(old, clash, who([X], [Z])) == []


def test_a_wallet_whose_link_has_ended_does_not_keep_the_stored_day():
    """SN10, 34, 46, 65, 69 and 72 had wallets on the owner side that the new rules let go, and asked an archive for all their days"""
    new, gone = day([X]), day([Y], **{f"mined:{Y}": 9.0, f"lock_start_perm:{Y}": 4})
    assert use(gone, new) == [new] == use(day(**{WAS + Y: 1}), new) == use(day(**{WAS_LOCK + Y: 1}), new)
    unsettled = replace(who([X]), maybe=frozenset({Y}))
    assert use(gone, new, who([X, Y])) == [] == use(gone, new, unsettled)                         # still, or perhaps, on the owner side: nobody else has its values
    got, = use(gone, new, who([X], [Y]))                                                          # now only paid: its locks come along
    assert got.parts[WAS_LOCK + Y] == 1 and got.parts[f"lock_start_perm:{Y}"] == 4 and f"covers:{Y}" not in got.parts
    assert use(gone, day([X], **{f"mined:{X}": 1.0, "mined": 2900.0}), who([X])) == []            # the facts of the subnet are looked at as before


def test_the_numbers_are_those_of_an_archive_when_a_link_has_ended(tmp_path, monkeypatch):
    """the days of the host have a wallet of the old rules, whose link has ended, and lack the new one"""
    old, made = key(9), []
    for name, archive in (("a", True), ("b", False)):
        monkeypatch.setattr(DS, "PACKED", tmp_path / ("none.zip" if archive else "day_parts.zip"))
        (tmp_path / name).mkdir()
        w = HourWorld(connect("duck"), tmp_path / name)
        w.begin()
        w.emissions(D + 40)
        w.hour(D + HOUR)
        p, = w.points.day_parts(SID, 0, D)
        extra = {f"covers:{old}": 1, f"covers_lock:{old}": 1, f"mined:{old}": 12.0, f"inc:{old}": .25, f"lock_start_perm:{old}": 0, f"lock_start_rel:{old}": 0, f"payroll:{old}": 3.0}
        w.points.add_day_parts([replace(p, parts=dict(p.parts) | extra)])
        if archive:
            DS.pack(tmp_path / "day_parts.zip", [(SID, [replace(p, parts=dict(x.parts)) for x in timeline(HourWorld(connect("duck"), _dir(tmp_path / "c"))).points.day_parts(SID, 0, D)], {})])
        else:
            no_archive(w)
        link(w)
        w.to(LATE + 3)
        w.step(blocks=2)
        assert w.points.hour_cursor() == LATE and w.svc.hourly.waits == {}, w.svc.hourly.note
        made.append(w)
    (read,), (came,) = (w.points.day_parts(SID, 0, D) for w in made)
    assert not any(f"{x}{old}" in p.parts for x in ("covers:", WAS) for p in (read, came)) and came.parts[f"covers:{W}"] == read.parts[f"covers:{W}"] == 1
    assert values(made[0]) == values(made[1]) and values(made[1])["cut", View.L30][1] is not None


def _dir(path):
    path.mkdir()
    return path


def test_any_two_days_give_the_day_made_new_and_nothing_is_lost():
    used = 0
    for case in range(HISTORIES):
        r = random.Random(case)
        w, miners = world(r, False)
        stored, brought, wanted = (links(r, False) for _ in range(3))
        old, new = (CD.make_day(now(w, miners, x), DAY_SID, A, B) for x in (stored, brought))
        for got in DS.better([old], {(A, B): new}, wanted):
            used += 1
            for head, was, counts in (("covers:", WAS, wanted.read), ("covers_lock:", WAS_LOCK, wanted.everyone)):
                assert DS._of(old.parts, head, was) & counts <= DS._of(got.parts, head, was)
            if CD.outdated(got, wanted):
                got = CD.extend_day(now(w, miners, wanted), got)
            assert not CD.outdated(got, wanted) and about(got, wanted) == about(CD.make_day(now(w, miners, wanted), DAY_SID, A, B), wanted), case
    assert used > HISTORIES // 10


def test_a_shipped_day_needs_no_correction_at_the_start(pair):
    """slot_change and second_mech run at every start, over the shipped days too"""
    from dtao_live import second_mech, slot_change
    first, _host = pair
    days, _m = DS.shipped(SID)
    assert days and all(slot_change.repaired(p, slot_change.changes(first.source.store, D).get(1, []), lambda: []) is None for p in days.values())
    before = first.points.day_parts(SID, 0, D)
    slot_change.bring(first.points, first.source.store, D)
    second_mech.bring(first.points, first.source.store, D)
    assert first.points.day_parts(SID, 0, D) == before


def test_another_subnet_under_the_same_number_gets_nothing(tmp_path):
    path = tmp_path / "x.zip"
    DS.pack(path, [(SID, [replace(day([X]), sid=SID)], {(1, key(1), 9): False})])
    assert DS.shipped(SID, path) == ({(A, B): replace(day([X]), sid=SID)}, {(1, key(1), 9): False})
    assert DS.shipped(SubnetId(1, SID.reg_block + 1), path) == ({}, {}) == DS.shipped(SubnetId(2, 5), path)


def test_the_values_of_the_open_day_come_back_and_a_broken_file_has_none(tmp_path, caplog):
    path = tmp_path / "x.zip"
    DS.pack(path, [], {7: {"OH|a": None, "AO|1": b"\1\2"}})
    assert DS.values(7, path) == {"OH|a": None, "AO|1": b"\1\2"} and DS.values(8, path) == {} == DS.values(7, tmp_path / "none.zip")
    bad = tmp_path / "bad.zip"
    bad.write_bytes(path.read_bytes()[:50])
    assert DS.values(7, bad) == {} == DS.values(8, bad) and caplog.text.count("cannot be used") == 1
