"""day_rows.py: the days before those of the host, which Owner cut lock needs since rules 8.1"""
from __future__ import annotations

import json
import lzma

import pytest

from dtao_live import day_rows, owner_trail
from dtao_live.cut import LOCKS_SINCE, period_start
from dtao_live.cut_days import Who, outdated
from dtao_live.cut_reads import DAY, day_point
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.former_days import joined
from dtao_live.model import DayPart, SubnetId
from dtao_live.tests.pgtest import BOTH, connect

A, B = SubnetId(1, 100), SubnetId(2, 8_500_000)
END = day_point(9_800_000)


@pytest.fixture(params=BOTH)
def points(request):
    p = Points(EventStore(connect(request.param)))
    p.conn.execute("INSERT INTO score_read (block, hash, source, calls) VALUES (%s, %s, 'x', 0)", (END, b"\1" * 32))
    for s in (A, B):
        p.conn.execute("INSERT INTO subnet_read (netuid, reg_block, block, near, locks_read) VALUES (%s, %s, %s, %s, true)", (s.netuid, s.reg_block, END, []))
        p.add_day_parts([DayPart(s, END - (i + 1) * DAY, END - i * DAY, {"mined": 1.0}) for i in range(3)])
    return p


def packed(path, rows, to=END, former=()):
    path.write_bytes(lzma.compress("".join(json.dumps(x) + "\n" for x in ({"schema": day_rows.SCHEMA, "to": to, "former": list(former)}, *rows)).encode()))
    day_rows.head.cache_clear()
    return path


@pytest.fixture(autouse=True)
def _fresh():
    yield
    day_rows.head.cache_clear()
    day_rows.former.cache_clear()


def test_only_missing_days_come_and_none_twice(points, tmp_path):
    day = lambda s, i, x=2.0: [s.netuid, s.reg_block, END - (i + 1) * DAY, END - i * DAY, {"mined": x, "take": None}]  # noqa: E731
    f = packed(tmp_path / "x", [day(A, 4), day(A, 3), day(A, 2), day(SubnetId(1, 999), 4), day(A, 300), day(SubnetId(77, 5), 4)])
    assert day_rows.bring(points, f) == 2 and day_rows.bring(points, f) == 0
    got = points.day_parts(A, 0, END)
    assert [d.parts["mined"] for d in got] == [2.0, 2.0, 1.0, 1.0, 1.0] and got[0].parts["take"] is None, "a day of the host stays, another registration, a day no window reaches and a subnet that is gone do not come"
    assert len(points.day_parts(B, 0, END)) == 3
    points.conn.execute("DELETE FROM day_part WHERE to_block <= %s", (END - 3 * DAY,))
    assert day_rows.bring(points, f) == 2, "an older release has deleted them: they come again"


def test_the_days_go_back_to_an_older_value_that_is_to_be_made_too(points, tmp_path):
    """1 Jan: 29 to 31 Dec had no Owner cut lock on the host, because only the days of the last score had come"""
    n = (END - period_start(END)) // DAY
    f = packed(tmp_path / "x", [[A.netuid, A.reg_block, END - (i + 1) * DAY, END - i * DAY, {"mined": 2.0}] for i in range(3, n + 5)])
    assert day_rows.bring(points, f) == n - 3 and points.day_parts(A, 0, END)[0].from_block == period_start(END)
    assert day_rows.bring(points, f, since=period_start(END) - 2 * DAY) == 2 and points.day_parts(A, 0, END)[0].from_block == period_start(END) - 2 * DAY
    assert day_rows.bring(points, f, since=END) == 0 == day_rows.bring(points, f), "a later one takes nothing away from the last score"


def test_a_part_of_a_day_that_is_there_is_not_doubled(points, tmp_path):
    f = packed(tmp_path / "x", [[1, 100, END - 4 * DAY, END - 3 * DAY + 100, {"mined": 2.0}]])
    assert day_rows.bring(points, f) == 0


def rows():
    return list(day_rows._packed(day_rows.PACKED))


def of(row, mark):
    return {k[len(mark):] for k in row[4] if k.startswith(mark)}


def test_no_day_names_a_wallet_that_only_a_former_owner_had():
    """SN3, 18, 20, 24, 39, 72, 74, 81: a day that named the wallets of the former owner was made again without them, and the subnet had no Owner cut lock. A stored day names the owner side of
    now, his part is joined. SN24 and SN74 too after 30 June: the older release deletes one more of the host's own days every day, and those of the file come in their place"""
    trail, days, n = owner_trail.load().former, day_rows.former(), 0
    assert days.keys() == trail.keys() and len(days) == 8
    for s, his in trail.items():
        names = {k[7:] for d in his for k in d.parts if k.startswith("covers:")}
        mine = [r for r in rows() if (r[0], r[1]) == (s.netuid, s.reg_block)]
        assert max(d.to_block for d in days[s]) == min(d.from_block for d in his) and {k[7:] for k in his[0].parts if k.startswith("covers:")} <= {k[7:] for k in days[s][-1].parts if k.startswith("covers:")}
        for r in mine:
            assert not of(r, "covers:") & names
            who = Who(side=frozenset(of(r, "covers:")), linked=frozenset(of(mine[-1], "covers_lock:")))
            assert not outdated(DayPart(s, *r[2:]), who), (s, r[2])
            n += 1
        whole = joined([DayPart(s, *mine[0][2:])], [], day_rows.former()[s])[0]
        assert whole.parts == days[s][0].parts | mine[0][4]
    assert n == 8 * (len(mine))


def test_the_file_of_the_release():
    got, to = rows(), day_rows.head()["to"]
    assert len(got) == 9836 == len({(r[0], r[2]) for r in got}) and to == 8_953_409
    by: dict[int, list] = {}
    for n, _reg, a, b, parts in got:
        assert LOCKS_SINCE <= a < b <= to and all(v is None or isinstance(v, int | float) for v in parts.values()) and any(k.startswith("covers:") for k in parts)
        by.setdefault(n, []).append((a, b))
    assert all(x[1] == y[0] for days in by.values() for x, y in zip(sorted(days), sorted(days)[1:], strict=False)), "no hole"
    assert all(max(b for _a, b in days) == to for days in by.values()), "each up to the end: so the days of the host join"
    assert period_start(LOCKS_SINCE + 100) == LOCKS_SINCE


@pytest.mark.parametrize("gone", [4, 15, 60, 61])
def test_a_host_whose_first_days_are_deleted(points, gone):
    """the days of the older release begin on 30 June and one more is gone every day: the file fills them for 60 days, after that the update stops before it changes anything"""
    n, reg, first = 1, next(r[1] for r in rows() if r[0] == 1), 8_521_409
    s, at = SubnetId(n, reg), first + (gone + 181) * DAY
    points.conn.execute("DELETE FROM day_part"); points.conn.execute("DELETE FROM subnet_read"); points.conn.execute("DELETE FROM score_read")          # noqa: E702
    points.conn.execute("INSERT INTO score_read (block, hash, source, calls) VALUES (%s, %s, 'x', 0)", (at, b"\2" * 32))
    points.conn.execute("INSERT INTO subnet_read (netuid, reg_block, block, near, locks_read) VALUES (%s, %s, %s, %s, true)", (n, reg, at, []))
    points.add_day_parts([DayPart(s, first + i * DAY, first + (i + 1) * DAY, {"mined": 1.0}) for i in range(gone, gone + 181)])
    assert day_rows.hole(points) == ([1] if gone > 60 else [])
    day_rows.bring(points)
    days = points.day_parts(s, period_start(at), at)
    whole = days[0].from_block <= period_start(at) and all(x.to_block == y.from_block for x, y in zip(days, days[1:], strict=False))
    assert whole is (gone <= 60)


def test_a_day_stays_as_long_as_owner_cut_lock_needs_it(points):
    points.add_day_parts([DayPart(A, END - (i + 1) * DAY, END - i * DAY, {"mined": 1.0}) for i in range(3, 230)])
    points.drop_cut_values(END)
    first = min(d.from_block for d in points.day_parts(A, 0, END))
    assert first <= period_start(END) - DAY and first >= period_start(END) - 3 * DAY
