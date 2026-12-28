"""The daily look at the tables: quiet while they keep their size, one message when a row needs twice the room"""
from __future__ import annotations

from dtao_live import sizes as Z
from dtao_live.tests.pgtest import SKIP, connect

GB = 10**9


class World:
    def __init__(self, folder):
        self.now, self.rows, self.said = 1_798_000_000.0, [("score", 1_000_000, GB, 0), ("block", 10, 8192, 0)], []
        self.z = Z.Sizes(str(folder), lambda: self.now)

    def execute(self, _q):
        if isinstance(self.rows, Exception):
            raise self.rows
        return self

    def fetchall(self):
        return self.rows

    def day(self, *rows):
        self.rows = list(rows) or self.rows
        self.now += Z.EVERY_S
        self.z.step(self, lambda k, t: self.said.append((k, t)))
        return self.said[-1][1] if self.said else None


def test_once_a_day_and_quiet_while_a_table_grows_with_its_rows(tmp_path):
    w = World(tmp_path)
    for i in range(1, 60):
        assert w.day(("score", i * 1_000_000, i * GB, 1000)) is None
    n = len(w.said)
    w.z.step(w, lambda *a: w.said.append(a))
    assert len(w.said) == n and "59.0 GB" in w.z.note and "no waste" in w.z.note


def test_twice_the_room_for_a_row_is_told_also_after_a_restart(tmp_path):
    w = World(tmp_path)
    w.day()
    w.z = Z.Sizes(str(tmp_path), lambda: w.now)
    assert w.day(("score", 1_000_000, int(1.9 * GB), 0)) is None
    said = w.day(("score", 1_000_000, int(2.1 * GB), 0))
    assert "score needs 2,100 bytes for a row, 1,000 before" in said and w.day(("score", 1_000_000, GB, 0)) is None


def test_slow_growth_and_dead_rows(tmp_path):
    w, x = World(tmp_path), 1.0
    said = []
    for _ in range(40):
        x *= 1.03                                                  # 3% a day: over a month it is twice as much
        said.append(w.day(("score", 1_000_000, int(x * GB), 0)))
    assert said[10] is None and said[-1] is not None
    assert "dead rows" in World(tmp_path / "..").day(("wallet_point", 1_000_000, GB, 600_000))


def test_small_tables_and_faults_say_nothing(tmp_path):
    w = World(tmp_path)
    assert w.day(("alert", 5, 40_000_000, 900)) is None
    (tmp_path / Z.FILE).write_text("[1")
    assert w.day() is None
    w.rows = OSError("secret words")
    w.now += Z.EVERY_S
    w.z.step(w, lambda *a: w.said.append(a))
    assert w.z.note == "could not be looked at: OSError"


@SKIP
def test_the_question_works_for_the_role_of_the_service(tmp_path):
    z, said = Z.Sizes(str(tmp_path)), []
    z.step(connect("postgres"), lambda *a: said.append(a))
    assert said == [("tables", None)] and "GB" in z.note
