"""Are my scores those of the site? Makes a score block at the very block of the site's live.json and lists every difference, as text to paste.

    python -m dtao_live.report --config FILE [--live ADDRESS] [--site ADDRESS] [--out report.txt]

The service must not run meanwhile (one writer). The chain blocks are stored up to the site's block and no further, so both sides have seen the same chain. The linked wallets
are compared with the wallets in the site's live subnet files, which lie beside its live.json and are a few minutes old at most (packs.py; prices.json names the newest). When these
can't be read, with data/alignment.json, as long as that file has wallets; it is made with the pages and so of an older block. A link that is younger than the site's file is named so."""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from . import past
from .limits import mark
from .model import Cls, Member, Result
from .held import COLUMN
from .packs import unpack
from .recompute import VIEWS, compare, fetch, load
from .redact import clean, safe_output
from .reads import ReadError

LIVE = "https://ddgmsocpclclmaxq.public.blob.vercel-storage.com/live.json"                  # both are named in https://dtao.today/agents.md, section 1
LINKS = "https://dtao.today/data/alignment.json"
GROUP = {Cls.OWNER_KEY: "owner", Cls.CONTROLLED: "controlled", Cls.ROUTER: "controlled", Cls.PAID: "paid", Cls.PASSED_ON: "paid"}
THEIRS = {"Owner's wallets": "owner", "Owner's keys": "owner", "Controlled by owner": "controlled", "Paid by owner": "paid"}
ROWS = {"owner_key": "owner", "controlled": "controlled", "router": "controlled", "paid": "paid", "passed_on": "paid"}      # `group` of a row in a subnet file
COLDKEY = re.compile(r"5[1-9A-HJ-NP-Za-km-z]{47}")              # nothing else of a file is printed as a wallet
SITE = tuple[dict[int, dict[str, str]], dict[int, int]]            # netuid -> wallet -> owner | controlled | paid; netuid -> the block this was true at
MOST = 60                                                         # lines of one kind in the report


def capped(svc: Any, block: int) -> None:
    """the nodes seem to end at `block`: the service stores up to it and scores it"""
    poll = svc.nodes.poll

    def until() -> int:
        poll()
        svc.nodes.head = min(svc.nodes.head, block)
        return int(svc.nodes.head)
    svc.nodes.poll = until


def score_at(svc: Any, block: int, sleep: Callable[[float], None] = time.sleep, tries: int = 60, say: Callable[[str], None] = print) -> bool:
    capped(svc, block)
    svc.follower.start()
    for k in range(tries):
        svc.last_cycle = 0.0
        svc.pass_once(deep=False)
        if svc.outcome is not None and svc.outcome.block == block:
            return True
        cursor = (svc.source.store.cursor() or (0, None))[0]
        say(f"  blocks stored to {cursor:,} of {block:,}, {svc.outcome and f'scored {svc.outcome.block:,}' or 'nothing scored yet'}")
        if k > 3:
            sleep(10)
    return False


def next_block(live: str, after: int, get: Callable[[str], dict[str, Any]] = fetch, sleep: Callable[[float], None] = time.sleep, tries: int = 40, say: Callable[[str], None] = print) -> dict[str, Any]:
    """the site's live.json, as soon as its block is newer than the blocks stored here"""
    for _ in range(tries):
        doc = get(live)
        if doc["block"] > after:
            return doc
        say(f"  the site is at block {doc['block']:,}, this database at {after:,}: waiting for the site")
        sleep(60)
    raise ReadError(f"the site's live.json does not get past block {after:,}")


def is_coldkey(x: Any) -> bool:
    return isinstance(x, str) and COLDKEY.fullmatch(x) is not None


def of_alignment(doc: Mapping[str, Any]) -> SITE:
    """the wallets of alignment.json; a file without them (then it only describes the fields) is an error"""
    site = {int(n): {w["coldkey"]: g for w in s["views"]["on_180d"]["wallets"] if (g := THEIRS.get(str(w.get("group")))) and is_coldkey(w.get("coldkey"))} for n, s in doc["subnets"].items()}
    if not any(site.values()):
        raise ValueError("no wallets in it")
    return site, dict.fromkeys(site, int(doc["snapshot"]["block"]))


def of_file(doc: Mapping[str, Any]) -> dict[str, str] | None:
    """the wallets behind the numbers of one subnet file, with tracing. None = not all of them are in it: a check without a value has no rows, Rug risk names the owner side, Owner flow
    those who were paid"""
    if any(((doc.get("views") or {}).get("L180") or {}).get(check, {}).get("value") is None for check in ("rug", "flow")):
        return None
    found: dict[str, set[str]] = {}
    for view in ("L30", "L180"):
        for check in ("lock", "rug", "cut", "flow"):
            for r in (doc["views"].get(view) or {}).get(check, {}).get("rows", ()):
                if r.get("group") in ROWS and is_coldkey(r.get("coldkey")):
                    found.setdefault(r["coldkey"], set()).add(ROWS[r["group"]])
    return {ck: next(g for g in ("owner", "controlled", "paid") if g in got) for ck, got in found.items()}


def of_packs(live: str, get: Callable[[str], bytes] = load) -> SITE:
    """the wallets of the live subnet files beside live.json. A subnet whose wallets are not all named there now is left out"""
    site, blocks = dict[int, dict[str, str]](), dict[int, int]()
    now = json.loads(get(urljoin(live, "prices.json")))["packs"]
    for k in range(int(now["n"])):
        for n, (_v, block, body) in unpack(get(urljoin(live, f"sn/{int(now['block'])}-{k}.bin")))[1].items():
            if (wallets := of_file(json.loads(body))) is not None:
                site[n], blocks[n] = wallets, int(block)
    if not any(site.values()):
        raise ValueError("no wallets in them")
    return site, blocks


def of_site(live: str, alignment: str) -> tuple[SITE | None, str]:
    """(the site's wallets, where they come from or why there are none)"""
    why = []
    for name, read in (("live subnet files", lambda: of_packs(live)), ("data/alignment.json", lambda: of_alignment(fetch(alignment)))):
        try:
            return read(), name
        except Exception as e:  # noqa: BLE001 - whatever is wrong with these files, the scores are compared
            why.append(f"{name}: {type(e).__name__} {ascii(clean(str(e))[:80])}")
    return None, "; ".join(why)


def links(ours: Mapping[int, Iterable[Member]], found: SITE, source: str = "the site's file", scored: int | None = None) -> list[str]:
    """scored: the block both sides were scored at; a file of the site can be newer, and then it can name what happened after it"""
    site, blocks = found
    equal, out, kinds = 0, list[str](), Counter[str]()
    newer = [n for n in sorted(site) if scored is not None and blocks[n] > scored]
    for n in sorted(site):
        at = blocks[n]
        mine: dict[str, Member] = {}
        for m in sorted(ours.get(n, ()), key=lambda m: list(GROUP).index(m.cls) if m.cls in GROUP else 9, reverse=True):
            if m.to_block is None and m.cls in GROUP:
                mine[m.coldkey] = m
        for ck in sorted(mine.keys() | site.get(n, {}).keys()):
            a, b = mine.get(ck), site.get(n, {}).get(ck)
            if a is not None and GROUP[a.cls] == b:
                equal += 1
                continue
            what = f"{a.cls.value} by {a.sign or 'the chain'} since {a.from_block:,}" if a else "not linked"
            if a is not None and a.from_block > at:
                why = "younger than the site's file"
            elif a is not None and b is None:
                why = "only here" if a.cls in (Cls.OWNER_KEY, Cls.CONTROLLED, Cls.ROUTER) else "paid wallet the file does not list"          # the file has the wallets a check counts
            else:
                why = "only on the site" if a is None else "another class"
            if n in newer and b is not None:
                why += ", whose file is newer"
            kinds[why] += 1
            if why not in ("paid wallet the file does not list", "younger than the site's file"):
                out.append(f"SN{n} {ck}: here {what}; site {b or 'not listed'} ({why})")
    lo, hi = min(blocks.values()), max(blocks.values())
    missing = f"; not compared, not all wallets named on the site now: {', '.join(f'SN{n}' for n in left)}" if (left := sorted(ours.keys() - site.keys())) else ""
    head = f"links: {source}, block {lo:,}{f' to {hi:,}' if hi > lo else ''}; {equal} wallets equal; " + (", ".join(f"{k}: {v}" for k, v in kinds.most_common()) or "no difference") + missing
    if newer:
        head += f"; the site's file is newer than block {scored:,}: {', '.join(f'SN{n}' for n in newer)}"
    return [head, *some(out)]


def some(lines: list[str]) -> list[str]:
    return lines if len(lines) <= MOST else [*lines[:MOST], f"... and {len(lines) - MOST} more"]


def text(mine: Mapping[str, Any], site: Mapping[str, Any], members: Mapping[int, Iterable[Member]], wallets: tuple[SITE | None, str], notes: Iterable[str] = ()) -> list[str]:
    head, *diff, last = compare(mine, site)
    return [f"dtao-live report, rules {mark()}", *notes, f"scores: {head}", *some(diff), last, *(links(members, *wallets, scored=int(site["block"])) if wallets[0] else [f"links: not compared, the site's wallets could not be read ({wallets[1]})"])]


def short_test(mine: Mapping[str, Any], site: Mapping[str, Any], results: Iterable[Result]) -> tuple[dict[str, Any], dict[str, Any], set[int], list[str]]:
    """(mine, the site's, subnets whose wallets are not all known, notes): what a short test does not know is taken out of both files and named, so that every difference that is left is one"""
    a, b = ({str(n): x for n, x in doc["subnets"].items()} for doc in (mine, site))
    unknown: dict[str, set[str]] = {}
    for r in results:
        if past.WHY in (r.why_unrated or ""):
            unknown.setdefault(str(r.sid.netuid), set()).add(COLUMN[r.view])
    notes = [f"{past.words(len(a))}."]
    for n, views in sorted(unknown.items(), key=lambda x: int(x[0])):
        notes.append(f"  SN{n}: {'nothing' if len(views) == len(VIEWS) else 'nothing with Tracing on'} is compared, a wallet of the owner is older than block {past.first():,}")
        for side in (a, b):
            if len(views) == len(VIEWS):
                side.pop(n, None)
            elif n in side:
                show = side[n]["show"]
                side[n] = side[n] | {"show": show | {"v": {k: x for k, x in (show.get("v") or {}).items() if k not in views}, "s": {k: x for k, x in (show.get("s") or {}).items() if k not in {VIEWS[v] for v in views}}}}
    left = len(b.keys() - a.keys() - unknown.keys())
    notes.append(f"  {left} older subnets of the site are left out")
    return dict(mine) | {"subnets": a}, dict(site) | {"subnets": {n: x for n, x in b.items() if n in a}}, {int(n) for n in unknown}, notes


def only(wallets: tuple[SITE | None, str], netuids: Collection[int]) -> tuple[SITE | None, str]:
    """the site's wallets of these subnets"""
    if wallets[0] is None:
        return wallets
    found, blocks = ({n: x for n, x in per.items() if n in netuids} for per in wallets[0])
    return ((found, blocks), wallets[1]) if found else (None, f"{wallets[1]}: not all wallets of these subnets are named there now")          # type: ignore[return-value]


def make(config: str, live: str, alignment: str) -> list[str]:
    from .bootstrap import Boot, finished, service
    from .settings import load
    s = load(config)
    svc = service(finished(Boot(s)))
    t0 = time.monotonic()
    theirs_live = next_block(live, (svc.source.store.cursor() or (0, None))[0])
    wallets = of_site(live, alignment)                          # now, because the site deletes these files after a quarter of an hour
    if not score_at(svc, int(theirs_live["block"])):
        raise ReadError(f"block {theirs_live['block']:,} could not be scored: {clean(str({k: x.text for k, x in svc.alerts.open().items()}))[:300]}")
    mine = json.loads((Path(s.publish_dir) / "live.json").read_text())
    if mine["block"] != theirs_live["block"]:
        raise ReadError(f"live.json in {s.publish_dir} is of block {mine['block']:,}: is publish_mode \"dry\"?")
    points = svc.points
    members = {sid.netuid: points.members(sid) for sid in points.current_subnets()}
    events = svc.source.store.conn.execute("SELECT sum(events) FROM archive_range").fetchone()[0]
    size = svc.source.store.conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
    notes = [f"history {events or 0:,} events, database {size / 1e9:.1f} GB, this comparison took {time.monotonic() - t0:.0f} s, withheld here: {len(svc.outcome.withheld)} subnets",
             *(f"  SN{sid.netuid}: {why}" for sid, why in sorted(svc.outcome.withheld.items(), key=lambda x: x[0].netuid)[:10])]
    if past.short():
        mine, theirs_live, unknown, more = short_test(mine, theirs_live, svc.outcome.results)
        members = {n: rows for n, rows in members.items() if n not in unknown}
        wallets = only(wallets, members)
        notes = [*more, *notes]
    return text(mine, theirs_live, members, wallets, notes)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--live", default=LIVE, help="the live.json to compare with")
    ap.add_argument("--site", default=LINKS, help="the alignment.json to compare the linked wallets with when the live files beside --live can't be read")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    try:
        out = "\n".join(make(a.config, a.live, a.site))
    except Exception as e:  # noqa: BLE001 - a cut or wrongly formed live.json as well: one line, no traceback
        print(f"STOP: {type(e).__name__}: {clean(str(e))[:400]}")
        return 1
    print(out)
    if a.out:
        a.out.write_text(out + "\n")
    return 0


if __name__ == "__main__":
    safe_output()
    sys.exit(main())
