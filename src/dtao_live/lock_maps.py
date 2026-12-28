"""Every lock of the chain at the day points of the last 181 days. The windows of Owner cut lock begin with the locks of a day 30 and 180 days ago, and a wallet linked today may
have had one then. The release brings the maps of the days before it, later ones are kept as the service reads them (cut_live.py). So no window start asks an archive for locks."""
from __future__ import annotations

import hashlib
import json
import lzma
from pathlib import Path
from typing import TYPE_CHECKING

from .cut_reads import LOCKS, day_point

if TYPE_CHECKING:
    from .db.points import Points

PACKED = Path(__file__).with_name("lock_maps.json.xz")          # {block: read_lock_map}
MARK = "lock_maps"


def bring(points: Points) -> int:
    """puts into the database what it lacks: the maps of the release, once, and at every start those that the version before read and still has (after a time back on 0.2.8 too; the day
    points it did not keep are read by the daily check, cut_live._old_maps). What is there stays"""
    have, maps, sha = points.lock_map_blocks(), dict[int, bytes](), None
    if PACKED.exists():
        raw = PACKED.read_bytes()
        sha, had = hashlib.sha256(raw).hexdigest(), points.mark(MARK)
        if had is None or had[1] != sha:
            maps = {int(b): json.dumps(doc).encode() for b, doc in json.loads(lzma.decompress(raw)).items()}
        else:
            sha = None
    for values in (points.hour_values(), points.cut_values()):
        maps |= {b: body for b, per in values.by.items() if b == day_point(b) and (body := per.get(LOCKS))}
    new = {b: body for b, body in maps.items() if b not in have}
    with points.conn.transaction():
        for b, body in new.items():
            points.keep_lock_map(b, body)
        if sha is not None:
            points.set_mark(MARK, max(maps), sha)
    return len(new)
