"""The inputs of live.json at one block; as files: a folder with results.json, reads.json, members.json, extra.json.

results.json  {"block", "block_hash", "results": {"<netuid>": {"L30" | "L180" | "K30" | "K180": asdict(Result)}}}
              "limits": those of the grades when they are not the built-in ones (limits.py). Results with others are graded again
reads.json    reads.py to_json at the same block: subnets, pools, pool_starts, starts, wallets, locks_on_owner
members.json  {"members": [asdict(Member)], "acts": {"<block>:<event_idx>": {"src", "dst", "alpha" | "tao", "event", ...}},
               "acts_alpha": "legs" when the alpha of an act is that of its StakeAdded leg. Without it "alpha" is the amount the transfer event names, which is TAO: a site is never built from that (site.py),
               "uploads": {"<contract>": {"by", "from", "block"}}}  (contract_values.uploads)
pools_not_started.json (optional)  {"<netuid>": {"SubnetTAO", "SubnetAlphaIn", "SubnetAlphaOut", "SubnetProtocolAlpha"}} rao at the block
extra.json    {"timestamp_ms", "prices": {"<block>": {"<netuid>": price_rao}}, "block_ms": {"<block>": ms}, "names": {...}}

Owner cut lock and Core flow exist only at daily blocks. When the score block is no daily block, their `as_of` names the daily one, D. Then load() needs the
folder of D as `day`: its reads.json has the windows and pools of D, and every such value must equal the one of its results.json.

The live service works them out every hour, and a subnet whose last hour failed keeps the one before. Its folder has instead
hours.json {"<block>": {"starts", "pool_starts"}}: the same two parts of the stored reads of every such block.

A missing file or a wrong block stops the build. A missing value inside stays None and shows as "pending"."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any

from .. import limits
from ..model import RAO, Result, View, circulating_of
from ..regrade import doc_now
from . import amounts, older_rule

Doc = dict[str, Any]
CHECKS = ("lock", "rug", "cut", "flow", "core_flow")
DAILY = ("cut", "core_flow")
VIEW_OF = {"on_30d": View.L30, "off_30d": View.K30, "on_180d": View.L180, "off_180d": View.K180}


def circulating(pool: Mapping[str, Any]) -> int:
    """rao of alpha that wallets hold: outside the pool, without what was burned, what the chain bought, and what the open longs took out of the pool and owe it, or
    must sell to pay back, by model.circulating_of. A part that is not known counts as 0 here, so that shares can be made; `known` says when none of them may be shown"""
    return circulating_of({**pool, **{k: pool.get(k) or 0 for k in ("lent_alpha", "repay_alpha")}}) or 0


def known(pool: Mapping[str, Any] | None) -> bool:
    """False = the alpha of the longs was not read: no Mcap, and no text with a share of circulating alpha"""
    return not pool or circulating_of(pool) is not None


def supply(pool: Mapping[str, Any] | None) -> list[str] | None:
    """the texts of the Mcap hint; None = the pool was not read, or nothing circulates, or the alpha lent to longs is not known"""
    if not pool or not known(pool) or circulating(pool) <= 0:
        return None
    a = {k: (pool.get(k) or 0) / RAO for k in ("alpha_in", "alpha_out", "alpha_burned", "protocol_alpha", "lent_alpha", "repay_alpha")}
    return amounts.supply(a["alpha_in"] + a["alpha_out"], a["alpha_in"], a["alpha_burned"], a["protocol_alpha"], a["lent_alpha"], a["repay_alpha"])


class BadInput(Exception):
    """the input folder cannot be used; the text says why"""


def write_results(path: Path | str, block: int, block_hash: str, results: Mapping[int, Mapping[View, Result]]) -> None:
    doc = {"block": block, "block_hash": block_hash,
           "results": {str(n): {View(v).value: asdict(r) if is_dataclass(r) else r for v, r in views.items()} for n, views in results.items()}}
    Path(path).write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")


@dataclass(frozen=True, slots=True)
class Day:
    """windows and pools of the values of an earlier block; for a folder of a daily block also the hash of its results.json"""
    block: int
    starts: Doc                    # days -> netuid -> last block before the window
    pool_starts: Doc               # days -> netuid -> PoolPoint
    results_sha256: str | None = None


@dataclass(slots=True)
class Snap:
    block: int
    block_hash: str
    results: dict[str, dict[str, Doc]]
    reads: Doc
    members: dict[str, list[Doc]] = field(default_factory=dict)       # netuid -> rows valid at the block
    acts: dict[str, Doc] = field(default_factory=dict)
    extra: Doc = field(default_factory=dict)
    day: Day | None = None                    # only when the daily values are of an earlier block
    results_sha256: str | None = None         # of the file; None = made in memory
    hours: dict[int, Day] | None = None       # the live service: every block such a value is of
    uploads: dict[str, Doc] = field(default_factory=dict)              # contract of an owner side -> contract_values.uploads
    alpha_of_legs: bool = False               # members.json: "acts_alpha"
    broken: dict[int, str] = field(default_factory=dict)               # subnets with a score that can't be used, and why: it counts as missing

    def __post_init__(self) -> None:
        out: dict[str, dict[str, Doc]] = {}
        self.broken = dict(self.broken)
        for n, views in self.results.items():
            out[n] = {}
            for v, r in views.items():
                try:
                    why = older_rule.damage(r)
                    out[n][v] = older_rule.nothing(r) if why else doc_now(older_rule.of_today(r))
                except Exception as e:                    # noqa: BLE001 - whatever is wrong with one stored score, the other subnets go on
                    why, out[n][v] = f"{type(e).__name__}: {e}", older_rule.nothing(r)
                if why:
                    self.broken.setdefault(int(n), f"SN{n} {v} {why}"[:200])
        self.results = out
        if 10 * len(self.broken) > len(out):              # not one damaged score but a fault in the code: nothing is made of it
            raise BadInput(f"{len(self.broken)} of {len(out)} subnets have a score that can't be used: " + "; ".join(list(self.broken.values())[:5]))

    def unfit(self, rules: str) -> list[str]:
        """why no site may be made from this folder: an amount of a transfer that is not alpha, or values of other rules than the texts describe"""
        old = {r.get("rules") for views in self.results.values() for r in views.values()} - {rules}
        return [*([] if self.alpha_of_legs or not self.acts else ["members.json: the alpha of the transfers is not from their legs"]), *([f"results.json: made with rules {sorted(map(str, old))}, the site describes {rules}"] if old else [])]

    @property
    def netuids(self) -> list[int]:
        return sorted(int(n) for n in self.results)

    @property
    def older(self) -> dict[int, Day]:
        """block -> windows and pools, for every value that is not of the score block"""
        return self.hours if self.hours is not None else {self.day.block: self.day} if self.day else {}

    def pool(self, netuid: int | str, days: int | None = None) -> Doc | None:
        pools = self.reads["pools"] if days is None else self.reads["pool_starts"][str(days)]
        return pools.get(str(netuid))

    def trading(self, netuid: int | str) -> str | None:
        """"open" (pool read, circulating alpha above 0), "not_started" (proven) or None = not known. reads.py writes it; for inputs from before
        that key it is worked out here from the same facts. Not known is never taken for "not started": no 0% and no "no price yet"."""
        sub, pool, missing = self.subnet(netuid), self.pool(netuid), self.reads.get("missing") or {}
        if "trading" in sub:
            return sub["trading"]
        if pool and pool["alpha_out"]:
            return "open" if circulating(pool) > 0 else None
        proven = pool or re.search(r"alpha_out\b.* zero or absent", missing.get(f"pool:{netuid}") or "")
        return "not_started" if proven and sub.get("activation") is None and f"subnet:{netuid}" not in missing else None

    def result(self, netuid: int | str, view: str) -> Doc:
        """the Result of one view ("L30" ...). Without a known pool no check stands: every value is null, also one that did not need the pool."""
        r = self.results[str(netuid)][view]
        if self.trading(netuid) is not None:
            return r
        why = "pool not read at the block"
        return r | {"grade": None, "why_unrated": why} | {k: {"value": None, "grade": None, "why_null": why, "rows": [], "parts": {}, "as_of": None} for k in CHECKS}

    def price(self, netuid: int | str) -> int | None:
        """rao per alpha at the block: from the pool, for a subnet before trading from extra.json's prices of the same block"""
        if self.trading(netuid) is None:
            return None
        p = (self.pool(netuid) or {}).get("price_rao")
        return p or ((self.extra.get("prices") or {}).get(str(self.block)) or {}).get(str(netuid)) or None

    def subnet(self, netuid: int | str) -> Doc:
        return self.reads["subnets"][str(netuid)]

    def start(self, netuid: int | str, days: int) -> int | None:
        return self.reads["starts"][str(days)].get(str(netuid))


def _load(folder: Path, name: str) -> Doc:
    p = folder / name
    if not p.is_file():
        raise BadInput(f"{p} is missing")
    return json.loads(p.read_text(encoding="utf-8"))


def _alive(m: Doc, block: int) -> bool:
    return m["from_block"] <= block and (m.get("to_block") is None or m["to_block"] > block)


def _faults(res: Doc, reads: Doc, extra: Doc) -> list[str]:
    block, out = res["block"], []
    if reads.get("block") != block or reads.get("block_hash") != res.get("block_hash"):
        out.append(f"reads.json is of block {reads.get('block')} {reads.get('block_hash')}, results.json of {block} {res.get('block_hash')}")
    want, have = set(reads["subnets"]), set(res["results"])
    if want != have:
        out.append(f"subnets differ: only in reads {sorted(want - have, key=int)}, only in results {sorted(have - want, key=int)}")
    for n, views in res["results"].items():
        if set(views) != {v.value for v in View}:
            out.append(f"SN{n}: views {sorted(views)}")
        out += [f"SN{n} {v}: result of block {r['block']}" for v, r in views.items() if r["block"] != block]
    if not isinstance(extra.get("timestamp_ms"), int):
        out.append("extra.json has no timestamp_ms")
    return out


def daily_blocks(res: Doc) -> set[int]:
    """the blocks of the daily values, where that is not the block of the results"""
    return {r[k]["as_of"] for views in res["results"].values() for r in views.values() for k in DAILY if r[k].get("as_of") not in (None, res["block"])}


def _of_day(check: str, value: Doc) -> Doc:
    """what a daily value took from its own block. The Owner flow in Core flow is that of the score, and the % is made with the pool of the score block: these differ. The gate of
    the finished site works the % out again (flow_cards.faults)"""
    if check != "core_flow" or value["value"] is None:
        return value
    mine = {"owner", "total", "window_pct", "pool_now"}
    return {k: v for k, v in value.items() if k not in ("value", "parts")} | {"parts": {k: v for k, v in value["parts"].items() if k not in mine}}


def _day(folder: Path | None, res: Doc) -> Day | None:
    """the folder of D, checked against the results; None when every value is of the score block"""
    found = daily_blocks(res)
    if not found:
        if folder is not None:
            raise BadInput(f"every value is of block {res['block']}: no folder of a daily block belongs to it")
        return None
    if len(found) > 1:
        raise BadInput(f"daily values of more than one block: {sorted(found)}")
    at, = found
    if folder is None:
        raise BadInput(f"Owner cut lock and Core flow are of block {at}: the folder of that block is needed (--day)")
    own, reads = _load(folder, "results.json"), _load(folder, "reads.json")
    if own["block"] != at or reads.get("block") != at or own["block_hash"] != reads.get("block_hash"):
        raise BadInput(f"{folder} has results of block {own['block']} and reads of {reads.get('block')}, the daily values are of {at}")
    bad = []
    for n, views in res["results"].items():
        for v, r in views.items():
            mine = (own["results"].get(n) or {}).get(v)
            for k in DAILY:
                if mine is None or r[k].get("as_of") != at or mine["sid"] != r["sid"] or _of_day(k, mine[k] | {"as_of": at}) != _of_day(k, r[k]):
                    bad.append(f"SN{n} {v} {k}")
    if bad:
        raise BadInput(f"{len(bad)} daily values are not those of {folder}: {', '.join(bad[:8])}")
    return Day(at, reads["starts"], reads["pool_starts"], hashlib.sha256((folder / "results.json").read_bytes()).hexdigest())


def _hours(folder: Path, res: Doc) -> dict[int, Day] | None:
    if not (folder / "hours.json").is_file():
        return None
    out = {int(b): Day(int(b), x["starts"], x["pool_starts"]) for b, x in _load(folder, "hours.json").items()}
    if missing := daily_blocks(res) - out.keys():
        raise BadInput(f"hours.json has no windows of block {sorted(missing)}")
    return out


def load(folder: Path | str, day: Path | str | None = None) -> Snap:
    folder = Path(folder)
    res, reads, mem, extra = (_load(folder, n) for n in ("results.json", "reads.json", "members.json", "extra.json"))
    if (folder / "pools_not_started.json").is_file():           # pool reads of subnets that do not trade yet: shown in a hint, never scored
        extra["pools_not_started"] = _load(folder, "pools_not_started.json")
    if bad := _faults(res, reads, extra):
        raise BadInput("; ".join(bad[:20]))
    try:
        limits.use(res.get("limits"))
    except limits.Bad as e:
        raise BadInput(f"results.json: {e}") from None
    members: dict[str, list[Doc]] = {}
    for m in mem["members"]:
        if _alive(m, res["block"]):
            members.setdefault(str(m["sid"]["netuid"]), []).append(m)
    hours = _hours(folder, res)
    return Snap(res["block"], res["block_hash"], res["results"], reads, members, mem.get("acts") or {}, extra,
                None if hours is not None else _day(None if day is None else Path(day), res), hashlib.sha256((folder / "results.json").read_bytes()).hexdigest(), hours, mem.get("uploads") or {}, mem.get("acts_alpha") == "legs")
