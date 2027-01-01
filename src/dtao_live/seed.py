"""One-time start values from the snapshot at block F: wallet classes, the chain reads of F, exact miner reads, 180 days of day parts for the Owner cut lock
and Core flow (the first daily run works out both checks at F again from them).

    python -m dtao_live.seed --config FILE FOLDER          FOLDER = a folder with a snapshot (NEEDED below)

A fresh installation does not use this: bootstrap.py makes the start values from the chain.

After the archive load, before the first start of the service. All of it in one transaction: refused when wallet classes are already there, when a file is not
the one its START.json names, and when block F scored from our tables does not give the published values."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import pool_grid, pool_path, router_ends
from .redact import safe_output
from .bundles import member
from .cut_live import both_checks
from .db.points import Points
from .db.store import EventStore
from .model import Cls, DayPart, LockPoint, Member, PoolPoint, Result, SubnetId, WalletPoint
from .pgsource import PgSource
from .reads import State, Subnet
from .regrade import doc_now
from .score import score


def state_of(doc: Mapping[str, Any]) -> State:
    """reads.to_json backwards"""
    def sid(d: Mapping[str, Any]) -> SubnetId:
        return SubnetId(int(d["netuid"]), int(d["reg_block"]))

    def pool(d: Mapping[str, Any] | None) -> PoolPoint | None:
        return None if d is None else PoolPoint(**{**d, "sid": sid(d["sid"])})

    def wallet(d: Mapping[str, Any] | None) -> WalletPoint | None:
        return None if d is None else WalletPoint(sid(d["sid"]), d["block"], d["coldkey"], d["alpha"], tuple(LockPoint(**x) for x in d["locks"]), d["collateral"], d.get("borrowed_tao", 0), d.get("lent_alpha", 0), d.get("miner_deposit"))

    def keyed(d: Mapping[str, Any], fn: Any) -> dict[int, Any]:
        return {int(k): fn(v) for k, v in d.items()}
    same = lambda x: x  # noqa: E731
    return State(
        block=int(doc["block"]), block_hash=doc["block_hash"], subnets=keyed(doc["subnets"], lambda d: Subnet(**{**{k: v for k, v in d.items() if k != "trading"}, "sid": sid(d["sid"])})),
        pools=keyed(doc["pools"], pool), starts=keyed(doc["starts"], lambda d: keyed(d, same)), pool_starts=keyed(doc["pool_starts"], lambda d: keyed(d, pool)),
        wallets={(int(k.split("|")[0]), k.split("|")[1]): wallet(v) for k, v in doc["wallets"].items()},
        locks_on_owner=keyed(doc["locks_on_owner"], lambda v: None if v is None else [LockPoint(**x) for x in v]),
        near=keyed(doc["near"], same), near_proof=keyed(doc["near_proof"], same), missing=dict(doc["missing"]), calls=dict(doc["calls"]),
        idle_prices=keyed(doc.get("idle_prices") or {}, same), idle_starts=keyed(doc.get("idle_starts") or {}, lambda d: keyed(d, same)),
        auto_lock=keyed(doc.get("auto_lock") or {}, same))


def rows_of(doc: Mapping[str, Any]) -> list[Member]:
    """{"members": [row]} or {"members": {netuid: [row]}}"""
    rows = doc.get("members", doc)
    return [member(r) for r in (rows if isinstance(rows, list) else [r for per in rows.values() for r in per])]


def miner_reads_of(docs: Iterable[Mapping[str, Any]]) -> dict[tuple[int, str, int], bool]:
    """'netuid|coldkey|block' -> bool; an unread one (null) is left out: the service asks the chain"""
    out = {}
    for doc in docs:
        for k, v in doc.items():
            n, ck, b = k.split("|")
            if v is not None:
                out[int(n), ck, int(b)] = bool(v)
    return out


def day_parts_of(path: str) -> list[DayPart]:
    """lines [netuid, reg_block, from_block, to_block, parts]"""
    with gzip.open(path, "rt") as fh:
        return [DayPart(SubnetId(n, reg), a, b, parts) for n, reg, a, b, parts in map(json.loads, fh)]


def seed(points: Points, st: State, members: list[Member], miners: Mapping[tuple[int, str, int], bool], days: list[DayPart]) -> dict[str, int]:
    done = {"members": 0, "miner reads": len(miners), "day parts": len(days)}
    if any(m.from_block > st.block for m in members):
        raise SystemExit(f"STOP: a member row begins after block {st.block}")
    if days and max(d.to_block for d in days) != st.block:
        raise SystemExit(f"STOP: the day parts end at block {max(d.to_block for d in days)}, the reads are of {st.block}")
    with points.conn.transaction():
        done["members"] = points.seed_members(members, st.block)
        points.save_state(st, "snapshot")
        points.add_miner_reads(miners)
        points.add_day_parts(days)
        if days:
            points.set_cut_cursor(st.block)
    return done


# ---- the start folder
NEEDED = ("members.json", "reads.json", "miner_reads_a.json", "miner_reads_b.json", "day_parts.jsonl.gz", "results.json")
VALUES = ("lock", "rug", "cut", "flow", "core_flow")


def checked(folder: Path) -> dict[str, Any]:
    """START.json of the folder. Stops when a file is missing or is not the one it was written with: values of two snapshots are never mixed."""
    try:
        made = json.loads((folder / "START.json").read_text())
    except OSError:
        raise SystemExit(f"STOP: {folder}/START.json is missing: this is not a complete start folder") from None
    if lost := [n for n in NEEDED if n not in made["files"]]:
        raise SystemExit(f"STOP: START.json does not name {lost}")
    for name, sha in made["files"].items():
        p = folder / name
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != sha:
            raise SystemExit(f"STOP: {name} is not the file this start folder was made with (made {made['made_at']}). Copy the whole folder again.")
    return made


def differences(source: PgSource, block: int, want: Mapping[str, Any], keep: list[Result] | None = None) -> tuple[int, list[str]]:
    """the snapshot's block scored again from our tables alone, against the published results: (values compared, those that differ). `keep` gets the results"""
    n, out = 0, []
    for sid in source.subnets(block):
        b = source.bundle(sid, block, days=True)
        cut, core = both_checks(b)
        got, open_ = score(b, cut, core), any(m.cls is Cls.PENDING for m in b.members)
        if keep is not None:
            keep += got.values()
        for view, r in got.items():
            w = doc_now(want[str(sid.netuid)][view.value])                # the folder can be of a release with other limits
            pairs = [(k, w[k]["value"], getattr(r, k).value) for k in VALUES] + ([] if open_ else [("grade", w["grade"], r.grade)])
            for name, x, y in pairs:
                n += 1
                if not (x == y or (x is not None and y is not None and math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-9))):
                    out.append(f"SN{sid.netuid} {view.value} {name}: published {x}, from our tables {y}")
    return n, out


def start(store: EventStore, folder: Path, strict: bool = True) -> tuple[int, list[str]]:
    """everything in one transaction: when the proof fails, nothing is stored"""
    made, points = checked(folder), Points(store)

    def doc(name: str) -> Any:
        return json.loads((folder / name).read_text())
    st, results, cur = state_of(doc("reads.json")), doc("results.json"), store.cursor()
    if results["block"] != st.block or results["block_hash"] != st.block_hash:
        raise SystemExit(f"STOP: results.json is of block {results['block']}, reads.json of {st.block}")
    if cur is None or cur[0] < st.block:
        raise SystemExit(f"STOP: the events are loaded to {cur and cur[0]}, the snapshot is at {st.block}: load them first")
    with store.conn.transaction():
        print("start values of block", st.block, "made", made["made_at"])
        print(seed(points, st, rows_of(doc("members.json")), miner_reads_of([doc("miner_reads_a.json"), doc("miner_reads_b.json")]), day_parts_of(str(folder / "day_parts.jsonl.gz"))))
        print(pool_grid.bring(points), "pools,", pool_path.bring(points), "days and trades on them,", router_ends.bring(points), "days with router stakes")
        print("scoring this block again from the tables (a few minutes) ...", flush=True)
        mine: list[Result] = []
        n, bad = differences(PgSource(store), st.block, results["results"], mine)
        points.save_results(mine)
        for x in bad[:30]:
            print("  DIFFERENT", x)
        if bad and strict:
            raise SystemExit(f"STOP: {len(bad)} of {n} values differ from the published snapshot. Nothing was stored. Open an issue with this output.")
    print(f"START VALUES ARE IN: {n - len(bad)} of {n} values equal the published snapshot")
    return n, bad


def main(argv: list[str] | None = None) -> int:
    from .service import open_store
    from .settings import load
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("folder", type=Path)
    a = ap.parse_args(argv)
    start(open_store(load(a.config)), a.folder)
    return 0


if __name__ == "__main__":
    safe_output()
    sys.exit(main())
