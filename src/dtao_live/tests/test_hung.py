"""A service that hangs ends itself and is started again, but not in a circle; and what the database still does for it ends too."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time

import pytest

from dtao_live import hung
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.nodes import Stop
from dtao_live.tests.pgtest import DSN, SKIP


class Life:
    def __init__(self, folder, **more):
        self.t, self.ended, self.cancelled = 1000.0, [], []
        self.g = hung.Guard(str(folder), lambda: self.cancelled.append(1), end=self.ended.append, clock=lambda: self.t, now=lambda: 1_800_000_000 + self.t, **more)

    def after(self, seconds):
        self.t += seconds
        self.g.look()
        return len(self.ended)


def test_it_watches_only_after_the_first_whole_round(tmp_path):
    w = Life(tmp_path)
    assert w.after(5 * hung.HUNG_S) == 0                          # a long start
    w.g._beat = w.t
    assert w.after(hung.HUNG_S - 1) == 0
    w.g.beat()
    assert w.after(hung.HUNG_S - 1) == 0 and w.after(2) == 1 and w.ended == [hung.EXIT] and w.cancelled == [1] and hung.EXIT != 3


def test_another_thread_is_no_sign_of_life_of_the_main_one(tmp_path):
    w = Life(tmp_path)
    w.g._beat = w.t
    w.t += hung.HUNG_S + 1
    t = threading.Thread(target=w.g.beat)
    t.start()
    t.join()
    assert w.after(0) == 1


def test_the_price_thread_counts_too(tmp_path):
    at = [None]
    w = Life(tmp_path, others={"prices.json": lambda: at[0]})
    w.g._beat = w.t
    for _ in range(5):
        w.g.beat()
        assert w.after(hung.HUNG_S - 1) == 0                       # not started: nothing to say
    at[0] = w.t
    w.t += hung.HUNG_S - 1
    w.g.beat()
    assert w.after(2) == 1 and hung.past(tmp_path)[0][1] == "prices.json"


def test_no_circle_of_restarts(tmp_path, caplog):
    got = []
    for i in range(6):                                             # six starts, each hangs again
        w = Life(tmp_path)
        w.t += i * 1000
        w.g._beat = w.t
        with caplog.at_level(logging.CRITICAL):
            got.append(w.after(hung.HUNG_S + 1))
    assert got == [1] * hung.MOST + [0] * (6 - hung.MOST) and len(hung.past(tmp_path)) == hung.MOST
    said = len(caplog.records)
    assert "stays as it is" in caplog.text and w.after(15) == 0 and len(caplog.records) == said          # said once
    w = Life(tmp_path)                                             # a day later it may again
    w.t += 2 * hung.DAY_S
    w.g._beat = w.t
    assert w.after(hung.HUNG_S + 1) == 1


def test_a_cancel_that_hangs_does_not_stop_the_end(tmp_path, monkeypatch):
    monkeypatch.setattr(hung, "CANCEL_S", 0.1)
    w = Life(tmp_path)
    w.g.cancel, w.g._beat = lambda: time.sleep(3), w.t
    t = time.monotonic()
    assert w.after(hung.HUNG_S + 1) == 1 and time.monotonic() - t < 2


def test_a_real_program_that_hangs_ends_and_says_where(tmp_path):
    code = ("import logging, sys, time\nfrom dtao_live import hung\nlogging.basicConfig()\nhung.HUNG_S, hung.LOOK_S = 1, 0.2\ng = hung.Guard(sys.argv[1])\n"
            "def stuck_here():\n    time.sleep(60)\ng.start()\nstuck_here()\n")
    r = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == hung.EXIT and "stuck_here" in r.stderr and "stuck_here" in hung.past(tmp_path)[0][2]


def test_a_file_that_is_broken_is_no_file(tmp_path):
    (tmp_path / hung.FILE).write_text("[[1")
    assert hung.past(tmp_path) == []


# ---------------------------------------------------------------- the lock of the one writer
NAME = "dtao-live test"                       # never the name of the real service: these tests end sessions


def _session(name, **other):
    import psycopg
    return psycopg.connect(DSN, autocommit=True, application_name=name, **other)


@SKIP
def test_what_is_left_of_a_dead_service_is_ended_by_the_next_start():
    dead, new = _session(NAME), _session(NAME)
    EventStore(dead).lock_writer()
    EventStore(new).lock_writer(10, NAME)
    with pytest.raises(Exception):  # noqa: B017, PT011
        dead.execute("SELECT 1")
    new.close()


@SKIP
def test_the_service_of_another_database_on_the_same_postgres_is_never_ended():
    """Postgres shows the locks and sessions of all databases, and two services have the same name and lock"""
    live, dead, new = _session(NAME, dbname="postgres"), _session(NAME), _session(NAME)
    EventStore(live).lock_writer()
    EventStore(dead).lock_writer()
    EventStore(new).lock_writer(10, NAME)
    assert live.execute("SELECT 1").fetchone() == (1,)
    with pytest.raises(Exception):  # noqa: B017, PT011
        dead.execute("SELECT 1")
    live.close()
    new.close()


@SKIP
def test_another_writer_is_never_ended():
    loader, new = _session("load"), _session(NAME)
    EventStore(loader).lock_writer()
    with pytest.raises(Stop):
        EventStore(new).lock_writer(1.5, NAME)
    assert loader.execute("SELECT 1").fetchone() == (1,)
    loader.close()
    EventStore(new).lock_writer(10, NAME)
    new.close()


@SKIP
def test_a_killed_service_leaves_no_statement_behind():
    from types import SimpleNamespace

    from dtao_live import service as SV
    code = ("import sys\nfrom types import SimpleNamespace\nfrom dtao_live import service as SV\nfrom dtao_live.db.store import EventStore\n"
            "c = SV.connect(SimpleNamespace(dsn=sys.argv[1]))\nEventStore(c).lock_writer()\nprint('go', flush=True)\nc.execute('SELECT pg_sleep(100)')\n")
    p = subprocess.Popen([sys.executable, "-c", code, DSN], stdout=subprocess.PIPE, text=True, env=dict(os.environ))
    assert p.stdout.readline() == "go\n"
    time.sleep(0.5)
    p.kill()
    p.wait()
    new = SV.connect(SimpleNamespace(dsn=DSN))
    EventStore(new).lock_writer(20)
    assert new.execute("SHOW statement_timeout").fetchone() == (f"{SV.STATEMENT_S // 60}min",)
    new.close()


# ---------------------------------------------------------------- the clean-up of old points
@SKIP
def test_the_clean_up_does_not_hang_when_the_list_of_points_does_not_fit_the_memory():
    """many points and little memory: one statement over all of them does not end here within a minute"""
    from dtao_live.tests.pgtest import as_owner, connect
    conn = connect("postgres")
    n, last = 600, 9_000
    with as_owner(conn):
        conn.execute("INSERT INTO score_read (block, hash, ts, source, calls) SELECT %s - 5 * i, decode(repeat('00', 32), 'hex'), now() - i * interval '63 s', 'own', 1 FROM generate_series(0, %s) i", (last, n - 1))
        conn.execute("INSERT INTO subnet_read (netuid, reg_block, block, start_30, start_180, locks_read) SELECT s, 1, %s - 5 * i, %s - 5 * i - 3000, %s - 5 * i - 6000 + 100, true "
                     "FROM generate_series(0, %s) i, generate_series(1, 144) s", (last, last, last, n - 1))
        for back in (0, 3000, 5900):
            conn.execute("INSERT INTO pool_point (netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao) "
                         "SELECT s, 1, %s - 5 * i - %s, 1000, 1000, 1000, 0, 0, 5 FROM generate_series(0, %s) i, generate_series(1, 144) s ON CONFLICT DO NOTHING", (last, back, n - 1))
        conn.execute("ANALYZE")
    conn.execute("SET work_mem = '1MB'")
    conn.execute("SET statement_timeout = '20s'")
    before = last - 1500
    want = conn.execute("SELECT count(*) FROM score_read WHERE block >= %s", (before,)).fetchone()[0]
    t = time.monotonic()
    steps = sum(1 for _ in Points(EventStore(conn)).prune_steps(before))
    assert time.monotonic() - t < 20 and steps > 10
    kept = conn.execute("SELECT count(*) FROM score_read WHERE keep AND block < %s", (before,)).fetchone()[0]
    assert conn.execute("SELECT count(*) FROM score_read").fetchone()[0] == want + kept and conn.execute("SELECT count(DISTINCT block) FROM subnet_read").fetchone()[0] == want + kept
    needed = "SELECT netuid, block AS b FROM subnet_read UNION SELECT netuid, start_30 FROM subnet_read UNION SELECT netuid, start_180 FROM subnet_read"
    assert conn.execute(f"SELECT count(*) FROM ({needed}) x").fetchone()[0] == conn.execute("SELECT count(*) FROM pool_point").fetchone()[0]          # no pool too many, none missing
    assert conn.execute(f"SELECT count(*) FROM (SELECT netuid, block FROM pool_point EXCEPT ({needed})) x").fetchone()[0] == 0
