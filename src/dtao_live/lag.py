"""How old the numbers on the site were, hour by hour, for 90 days: for the graph on the private status page.

Age: the time that had passed since the block of the file that was online, prices.json for the prices and live.json for the scores. It grows until the next file goes up. So every moment of an hour
counts, and a standstill shows, also one in which the service was off. (latency.py is another thing: how old a file is at the moment it goes up.)
It is worked out from the log of the uploads (publish_log) and the times of the blocks, after the end of each hour. Nothing is measured for it and no node is asked. The log keeps
62 days, so the first hours made are those of before this release, as far back as it goes. An hour whose block times are not known has no value (NULL): a gap in the graph, never a 0."""
from __future__ import annotations

import html
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from .publish import LIVE, PRICES

FILES = {"prices": PRICES, "scores": LIVE}
KEEP_DAYS, HOUR = 90, timedelta(hours=1)
AT_ONCE = 24                                     # hours made in one step: the past of 62 days takes an hour of steps, each of them a moment
SEE_S = 5                                        # the median is that of the age every 5 seconds
NEAR, BLOCK_S = 50, 12                           # the time of a block that is missing is told from the last one before it, at most so many blocks away, at 12 seconds a block
PATIENCE = timedelta(hours=6)                    # so long an hour waits for the blocks of its files; then it is not known
Event = tuple[float, float | None]               # when the file went up, the time of its block


def of_hour(events: Sequence[Event], start: float) -> tuple[int, int] | None:
    """(median, longest) age in the hour that begins at `start`, in seconds. events: in order, the last one before the hour too; None = not known for the whole hour"""
    at = [t for t, _b in events]
    first = bisect_right(at, start) - 1
    mine = [e for e in events[max(first, 0):] if e[0] < start + 3600]
    if first < 0 or any(b is None for _t, b in mine):
        return None
    ends = [*(t for t, _b in mine[1:]), start + 3600]
    longest = max(end - (b or 0.0) for (_t, b), end in zip(mine, ends, strict=True))
    i, seen = 0, []
    for k in range(3600 // SEE_S):
        t = start + (k + .5) * SEE_S
        while t >= ends[i]:
            i += 1
        seen.append(t - (mine[i][1] or 0.0))
    return max(0, round(median(seen))), max(0, round(longest))


@dataclass
class Lag:
    """one step in every round of the service"""
    clock: Callable[[], float]
    graph: str = ""
    last_day: dict[str, Any] = field(default_factory=dict)
    _shown: datetime | None = None

    def step(self, conn: Any, mode: str) -> int:
        """makes the hours that are over and not made yet, the oldest first; how many"""
        end, n = datetime.fromtimestamp(self.clock() // 3600 * 3600, UTC), 0
        for kind, path in FILES.items():
            n += self._hours(conn, mode, kind, path, end)
        if n or self._shown != end:
            conn.execute("DELETE FROM lag_hour WHERE hour < %s", (end - timedelta(days=KEEP_DAYS),))
            rows = {kind: [(h.astimezone(UTC), m, x) for h, m, x in conn.execute("SELECT hour, median_s, max_s FROM lag_hour WHERE kind = %s ORDER BY hour", (kind,)).fetchall()] for kind in FILES}
            self.graph, self._shown = page(rows, end), end
            self.last_day = {kind: [f"{h:%d %b %H:%M} " + ("not known" if m is None else f"median {m} s, longest {x} s") for h, m, x in all_ if h >= end - timedelta(days=1)] for kind, all_ in rows.items()}
        return n

    @staticmethod
    def _hours(conn: Any, mode: str, kind: str, path: str, end: datetime) -> int:
        had = conn.execute("SELECT max(hour) FROM lag_hour WHERE kind = %s", (kind,)).fetchone()[0]
        if had is not None:
            start = had.astimezone(UTC) + HOUR
        else:
            first = conn.execute("SELECT ts FROM publish_log WHERE path = %s AND mode = %s ORDER BY id LIMIT 1", (path, mode)).fetchone()
            if first is None:
                return 0
            start = first[0].astimezone(UTC).replace(minute=0, second=0, microsecond=0) + HOUR                  # the first whole hour
        start = max(start, end - timedelta(days=KEEP_DAYS))
        stop = min(end, start + AT_ONCE * HOUR)
        if start >= stop:
            return 0
        before = conn.execute("SELECT ts FROM publish_log WHERE path = %s AND mode = %s AND ts <= %s ORDER BY id DESC LIMIT 1", (path, mode, start)).fetchone()
        rows = conn.execute("SELECT p.ts, p.block, max(b.number), max(b.ts) FROM publish_log p LEFT JOIN block b ON b.number <= p.block AND b.number > p.block - %s "
                            "WHERE p.mode = %s AND p.path = %s AND p.ts >= %s AND p.ts < %s GROUP BY p.id, p.ts, p.block ORDER BY p.ts, p.id", (NEAR, mode, path, before[0] if before else start, stop)).fetchall()
        have = conn.execute("SELECT max(number) FROM block").fetchone()[0] or 0                                                   # the files can be ahead of the stored blocks, for minutes or longer
        if (ahead := next((t for t, block, *_x in rows if block > have), None)) is not None:                                      # that hour and those behind it: by a later round, each as long as it is not too old
            stop = min(stop, max(ahead.astimezone(UTC).replace(minute=0, second=0, microsecond=0), end - PATIENCE))
        events: list[Event] = [(t.timestamp(), None if b is None or block > have else b.timestamp() + BLOCK_S * (block - near)) for t, block, near, b in rows]
        hours = [start + k * HOUR for k in range(int((stop - start) / HOUR))]
        made = [(kind, h, *(of_hour(events, h.timestamp()) or (None, None)), sum(h.timestamp() <= t < h.timestamp() + 3600 for t, _b in events)) for h in hours]
        for row in made:
            conn.execute("INSERT INTO lag_hour (kind, hour, median_s, max_s, uploads) VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING", row)
        return len(made)


# ---------------------------------------------------------------- the graph
W, H, LEFT, RIGHT, TOP, FOOT, BIN = 900, 150, 52, 22, 10, 22, 6                     # px; hours in one step of the graph
LEAST_DAYS = 7                                                                      # the graph is never narrower in time
INK, DEEP, PALE, LINES = "#555", "#1d4e89", "#a9c5e4", "#e4e4e4"                    # one colour for one thing: dark = the median, light = the longest
Row = tuple[datetime, int | None, int | None]
TITLES = {"prices": "Prices", "scores": "Scores"}


def length(s: float) -> str:
    return f"{s:.0f} s" if s < 90 else f"{s / 60:.0f} min" if s < 5400 else f"{s / 3600:.1f} h"


def bins(rows: Sequence[Row], start: datetime) -> dict[int, tuple[float, int]]:
    """place on the axis -> (median of the medians, longest); a place without a known hour is not there"""
    per: dict[int, list[tuple[int, int]]] = {}
    for h, m, x in rows:
        if m is not None and x is not None and h >= start:
            per.setdefault(int((h - start) / HOUR) // BIN, []).append((m, x))
    return {i: (median(m for m, _x in v), max(x for _m, x in v)) for i, v in per.items()}


def top_of(longest: Sequence[int]) -> int:
    """where the axis ends, in whole minutes: nearly all of the longest ages fit, and a standstill of hours does not press the rest to the ground"""
    x = sorted(longest)
    return max(2, -(-int(1.25 * x[int(.95 * (len(x) - 1))]) // 60))


def axis(rows: Mapping[str, Sequence[Row]], end: datetime) -> int:
    """steps of both graphs: from the first known hour on, at least LEAST_DAYS, at most KEEP_DAYS"""
    first = min((h for per in rows.values() for h, m, _x in per if m is not None), default=end)
    return max(LEAST_DAYS * 24 // BIN, min(KEEP_DAYS * 24 // BIN, -(-int((end - first) / HOUR) // BIN)))


def panel(kind: str, rows: Sequence[Row], end: datetime, n: int) -> str:
    start = end - timedelta(hours=n * BIN)
    got = bins(rows, start)
    if not got:
        return f"<h3>{TITLES[kind]}</h3><p>no hour is worked out yet</p>"
    top, step = top_of([x for _m, x in got.values()]), (W - LEFT - RIGHT) / n

    def y(s: float) -> float:
        return TOP + (H - TOP - FOOT) * (1 - min(s, top * 60) / (top * 60))
    out = [f'<line x1="{LEFT}" x2="{W - RIGHT}" y1="{y(t * 60):.1f}" y2="{y(t * 60):.1f}" stroke="{LINES}"/><text x="{LEFT - 6}" y="{y(t * 60) + 4:.1f}" text-anchor="end">{t:g} min</text>' for t in (0, top / 2, top)]
    day = (start + timedelta(days=1)).replace(hour=0)
    every = next(d for d in (1, 2, 4, 7, 14) if n * BIN / 24 <= 12 * d)                 # at most 12 dates
    while day < end:
        if day.toordinal() % every == 0:
            px = LEFT + (day - start) / HOUR / BIN * step
            out.append(f'<line x1="{px:.1f}" x2="{px:.1f}" y1="{H - FOOT}" y2="{H - FOOT + 4}" stroke="{INK}"/><text x="{px:.1f}" y="{H - 5}" text-anchor="middle">{day:%d %b}</text>')
        day += timedelta(days=1)
    line, last = "", -2
    for i, (m, x) in sorted(got.items()):
        a = LEFT + i * step
        tip = f"{start + i * BIN * HOUR:%d %b %H:%M} to {start + (i + 1) * BIN * HOUR:%H:%M} UTC: median {length(m)}, longest {length(x)}"
        out.append(f'<g><title>{tip}</title><rect x="{a:.1f}" y="{TOP}" width="{step:.2f}" height="{H - TOP - FOOT}" fill="transparent"/>'
                   f'<rect x="{a:.1f}" y="{y(x):.1f}" width="{step * .8:.2f}" height="{H - FOOT - y(x):.1f}" fill="{PALE}"/>'
                   + (f'<path d="M{a + step * .4 - 3.5:.1f} {TOP + 1}l3.5 -7 3.5 7z" fill="{INK}"/>' if x > top * 60 else "") + "</g>")
        line += f"{'L' if i == last + 1 else 'M'}{a + step * .4:.1f} {y(m):.1f}" + ("" if i == last + 1 else "h.1")
        last = i
    known = [(h, m, x) for h, m, x in rows if m is not None and x is not None]
    at, _m, most = max(known, key=lambda r: r[2])
    words = f"median {length(median(m for _h, m, _x in known))}, longest {length(most)} ({at:%d %b %H:%M} UTC)" + (f"; {gone} hours are not known" if (gone := len(rows) - len(known)) else "")
    return (f'<h3>{TITLES[kind]}</h3><p>{words}</p><svg viewBox="0 0 {W} {H}" role="img" aria-label="{html.escape(f"{TITLES[kind]}: age of what was online, from {start:%d %b} on: {words}")}" '
            f'style="width:100%;font:11px system-ui" fill="{INK}">{"".join(out)}<path d="{line}" fill="none" stroke="{DEEP}" stroke-width="2" stroke-linecap="round" pointer-events="none"/></svg>')


def page(rows: Mapping[str, Sequence[Row]], end: datetime) -> str:
    """for the status page: what the age is, from when on it is known, a legend and one panel for each kind"""
    first = min((r[0][0] for r in rows.values() if r), default=None)
    if first is None:
        return "<p>no hour is worked out yet</p>"
    key = f'<span style="display:inline-block;width:1.2em;height:.2em;vertical-align:middle;background:{DEEP}"></span> line: median &nbsp; ' \
          f'<span style="display:inline-block;width:.8em;height:.8em;vertical-align:middle;background:{PALE}"></span> bars: longest &nbsp; ▲ longer than the axis'
    return (f"<p>How old the numbers on the site were: the time since the block of the file that was online, in every moment of the hour. One step is {BIN} hours. "
            f"Worked out from the log of the uploads, from {first:%d %b %Y} on; before that, and where nothing is drawn, it is not known.</p><p>{key}</p>"
            + "".join(panel(kind, rows[kind], end, axis(rows, end)) for kind in FILES))
