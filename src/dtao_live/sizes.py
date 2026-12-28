"""Once a day: how large the tables of the database are and how much of that is waste. One line on the status page, and one quiet message when a table needs twice as
much room for a row as it did, or when the autovacuum of Postgres does not keep up with one.

The number is bytes for a living row, with indexes and long values, from the catalog of Postgres: no table is read. What a table should need is not known, so it is compared with the
lowest value of the last KEEP days, kept in a file beside the data."""
from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger("dtao.sizes")
FILE = "table_sizes.json"                    # {table: [[day, bytes for a row], ...]}
EVERY_S, KEEP = 86_400, 30
WORSE = 2.0
LEAST_MB, LEAST_ROWS = 50, 1_000              # smaller ones may do what they like
DEAD = 0.5                                   # dead rows for each living one
QUERY = r"""SELECT regexp_replace(c.relname, '_\d+$', '') AS t, sum(greatest(c.reltuples, 0))::bigint, sum(pg_total_relation_size(c.oid))::bigint, sum(pg_stat_get_dead_tuples(c.oid))::bigint
            FROM pg_class c WHERE c.relkind = 'r' AND c.relnamespace = 'public'::regnamespace GROUP BY 1"""


class Sizes:
    def __init__(self, folder: str, clock: Callable[[], float] = time.time):
        self.path, self.clock, self.next, self.note = Path(folder) / FILE, clock, 0.0, "not looked at yet"

    def _past(self) -> dict[str, list[list[float]]]:
        try:
            return {str(t): [[float(d), float(x)] for d, x in rows] for t, rows in json.loads(self.path.read_text()).items()}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}

    def step(self, conn: Any, alert: Callable[[str, str | None], Any]) -> None:
        """asked in every round, works once a day; a fault here stops nothing"""
        now = self.clock()
        if now < self.next:
            return
        self.next = now + EVERY_S
        try:
            rows = [(str(t), int(n), int(size), int(dead)) for t, n, size, dead in conn.execute(QUERY).fetchall()]
            self._judge(rows, now, alert)
        except Exception as e:  # noqa: BLE001 - only information
            self.note = f"could not be looked at: {type(e).__name__}"
            log.warning("sizes of the tables: %s", type(e).__name__)

    def _judge(self, rows: list[tuple[str, int, int, int]], now: float, alert: Callable[[str, str | None], Any]) -> None:
        day, past, bad = now // EVERY_S, self._past(), list[str]()
        for t, n, size, dead in rows:
            if size < LEAST_MB * 1e6 or n < LEAST_ROWS:
                past.pop(t, None)
                continue
            each, seen = size / n, [x for x in past.get(t, []) if day - KEEP < x[0] < day]
            best = min((x[1] for x in seen), default=each)
            if each > WORSE * best:
                bad.append(f"{t} needs {each:,.0f} bytes for a row, {best:,.0f} before")
            elif dead > DEAD * n:
                bad.append(f"{t} has {dead:,} dead rows beside {n:,}")
            past[t] = [*seen, [day, each]]
        self._write({t: past[t] for t, *_ in rows if t in past})
        total, top = sum(r[2] for r in rows), sorted(rows, key=lambda r: -r[2])[:5]
        self.note = f"{total / 1e9:.1f} GB; " + ", ".join(f"{t} {size / 1e9:.1f} GB" for t, _n, size, _d in top) + ("; " + "; ".join(bad) if bad else "; no waste")
        alert("tables", "; ".join(bad[:5]) if bad else None)                      # facts only: alert_texts.py puts the sentence around them

    def _write(self, past: dict[str, list[list[float]]]) -> None:
        tmp = self.path.with_name(FILE + ".tmp")
        tmp.write_text(json.dumps(past))
        os.replace(tmp, self.path)
