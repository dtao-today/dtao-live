"""One subnet's score once more, with chain values read afresh from a public archive node.

    python -m dtao_live.recompute 51 --config FILE                      after the bootstrap: the subnet at the last score block, all four checks and the score. The wallets, their
                                                                        trades, the trail of the owner's alpha and the parts of the days come from the database, holdings, locks and
                                                                        pools afresh from the node
    python -m dtao_live.recompute 51 --node wss://... [--wallets FILE] [--block N]
                                                                        without a database: Owner alpha lock and Rug risk, the two checks that need the state of one block alone.
                                                                        FILE: JSON [["<coldkey>", "owner_key" | "controlled" | "router" | "other"], ...]. owner_key = a further key of the
                                                                        owner: the two the chain names at the block, of the subnet and of its owner hotkey, are read and need no line;
                                                                        controlled = a wallet of the owner side with Tracing on, a payout contract too; router = the subnet's payment
                                                                        router, which is owner side as well; other = any other wallet: it counts in Rug risk alone, when it holds more
                                                                        than 10% of circulating. A wallet the owner's alpha went to is no class: it is an "other" one.
                                                                        It takes about 350 requests to the node, for 35 to 70 wallets, and one to two minutes
    python -m dtao_live.recompute --compare MINE THEIRS                 two live.json files (a path or an https address): every value that differs

The rules are in RULES_FINAL_7_0.md, the formulas in score.py and cut.py."""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .bundles import Reads
from .model import RAO, Bundle, CheckValue, Cls, Member, Result, SubnetId, View
from .nodes import connector
from .reads import Link, ReadError, State, pin, pin_older, read_state, to_json
from .redact import clean, safe_output
from .score import lock_check, rug_check

VIEWS = {"L": "30", "K": "30k", "L180": "180", "K180": "180k"}      # live.json: the score is show.v.<view>.al[0], the numbers are show.s.<key>, of which the first is the place in the list
SORT = ("place", "Owner flow", "Rug risk", "Owner alpha lock", "Mcap", "Owner cut lock", "Core flow", "price change")           # the numbers of live.json, show.s
KINDS = {"owner_key": Cls.OWNER_KEY, "controlled": Cls.CONTROLLED, "router": Cls.ROUTER, "other": None}               # of the list of wallets
PART, SMALL = 0.005, 0.002                                        # two values are equal when they differ by less than this part or this much: prices move between two blocks


def fresh(bundle: Bundle, st: State) -> Bundle:
    """the bundle with the chain values of `st` (same block) in place of the stored ones"""
    n = bundle.sid.netuid
    if (st.block, st.block_hash) != (bundle.block, bundle.block_hash):
        raise ReadError(f"block {bundle.block} is stored with another hash than the node has")
    lost = [ck for ck in bundle.wallets if st.wallets.get((n, ck)) is None]
    if lost or st.pools.get(n) is None or st.locks_on_owner.get(n) is None:
        raise ReadError(f"not read: {next((why for k, why in st.missing.items() if f':{n}' in k), lost[:1])}")
    return dataclasses.replace(bundle, pool=st.pools[n], pool_start={d: per.get(n) for d, per in st.pool_starts.items()}, locks_on_owner=st.locks_on_owner[n] or [],
                               wallets={ck: w for (m, ck), w in st.wallets.items() if m == n and w is not None})


def from_state(st: State, netuid: int, wallets: Iterable[tuple[str, str]]) -> Bundle:
    """the bundle of one block alone: no trades and no days. Holders near 10% are looked for among `wallets` only"""
    sub = st.subnets.get(netuid)
    if sub is None:
        raise SystemExit(f"STOP: there was no SN{netuid} at block {st.block}")
    keys = {ck for ck in (sub.owner_coldkey, sub.hotkey_coldkey) if ck}
    rows = [Member(sub.sid, ck, Cls.OWNER_KEY, sub.sid.reg_block) for ck in sorted(keys)]
    rows += [Member(sub.sid, ck, cls, sub.sid.reg_block) for ck, kind in wallets if ck not in keys and (cls := KINDS[kind]) is not None]
    st.near[netuid] = [ck for ck, _ in wallets]
    return Reads(json.loads(json.dumps(to_json(st)))).bundle(sub.sid, rows, (), lambda *_a: [])


def owner_keys(st: State, netuid: int, wallets: Sequence[tuple[str, str]]) -> list[str]:
    """whose keys were taken as the owner's: a further one that is not in the list would otherwise be missing without a word"""
    sub = st.subnets[netuid]
    named = sorted({ck for ck in (sub.owner_coldkey, sub.hotkey_coldkey) if ck})
    further = sorted({ck for ck, kind in wallets if kind == "owner_key"} - set(named))
    return [f"owner's wallets: {', '.join(named) or 'none'} (the chain names them), {', '.join(further) or 'none'} (from the list)",
            "CHECK: an earlier key of the owner is not named by the chain. If the subnet's page on the site shows another one under Owner's wallets, add it to the list as owner_key, or the values are off"]


def listed(rows: Iterable[Sequence[str]]) -> list[tuple[str, str]]:
    """the list of wallets; a class these rules don't have stops it, instead of counting for nothing"""
    out = [(str(ck), str(kind)) for ck, kind in rows]
    if bad := sorted({kind for _ck, kind in out} - KINDS.keys()):
        raise ValueError(f"no such class of a wallet: {', '.join(bad)}. It is one of {', '.join(KINDS)}")
    return out


def amount(check: str, part: str, x: float) -> str:
    """a part of a check in words: with its unit. The parts of Owner alpha lock are kept in rao, all others in whole alpha or TAO"""
    if part in ("nothing_kept", "nothing_due"):
        return "yes"
    if part.startswith("grade_"):
        return f"{x:.0f}"
    if part.endswith(("days", "_pct")):
        return f"{x:,.2f} {'%' if part.endswith('_pct') else 'days'}"
    if check in ("Owner flow", "Core flow") or part in ("tao", "tao_in", "borrowed_tao"):
        return f"{x:,.4f} TAO"
    return f"{x / RAO if check == 'Owner alpha lock' else x:,.4f} alpha"


def lines(name: str, c: CheckValue) -> list[str]:
    head = f"  {name:17} {'not known: ' + str(c.why_null) if c.value is None else f'{c.value:,.4f} %'}{'' if c.grade is None else f'   grade {c.grade}'}"
    return [head, *(f"      {k} = {amount(name, k, x)}" for k, x in c.parts.items() if x)]


def show(results: Mapping[View, Result], also: Mapping[View, Result]) -> list[str]:
    out = []
    for v in View:
        r = results[v]
        out.append(f"{v.value}: score {r.grade if r.grade is not None else f'none ({r.why_unrated})'}")
        for name, k in (("Owner alpha lock", "lock"), ("Rug risk", "rug"), ("Owner cut lock", "cut"), ("Owner flow", "flow"), ("Core flow", "core_flow")):
            out += lines(name, getattr(r, k))
            if not same(a := getattr(r, k).value, b := getattr(also[v], k).value):
                out.append(f"      DIFFERS from the stored value: {b} % (afresh {a} %)")
        if r.grade != also[v].grade:
            out.append(f"  DIFFERS from the stored score {also[v].grade}")
    return out


def same(a: float | None, b: float | None) -> bool:
    return a == b or (a is not None and b is not None and abs(a - b) <= 1e-9 * max(abs(a), abs(b)))


def with_database(netuid: int, config: str) -> list[str]:
    from .bootstrap import Boot, finished, service
    from .settings import load
    b = finished(Boot(load(config)))
    svc = service(b)
    block = svc.points.last_state_block()
    sid = next((s for s in svc.points.current_subnets() if s.netuid == netuid), None)
    if block is None or sid is None:
        raise SystemExit(f"STOP: SN{netuid} has no score block yet")
    return shown(b, svc, sid, block)


def shown(b: Any, svc: Any, sid: SubnetId, block: int) -> list[str]:
    bundle = svc.source.bundle(sid, block)
    if bundle.members and not bundle.wallets:
        raise SystemExit(f"STOP: no wallet of SN{sid.netuid} was read at block {block}")
    pairs = [(sid.netuid, ck) for ck in bundle.wallets]
    st = b.ask(block, "the state of the block", lambda link: read_state(link, block, pairs, near="off", at=pin_older(link, block)))
    return [f"SN{sid.netuid} at block {block} ({sum(st.calls.values())} requests)", *show(svc.cycle.score_one(fresh(bundle, st)), svc.cycle.score_one(bundle))]


def without_database(netuid: int, node: str, block: str, wallets: Sequence[tuple[str, str]]) -> list[str]:
    def read() -> State:
        link = Link(connector(node))
        at = pin(link, "finalized") if block == "finalized" else pin_older(link, int(block))
        return read_state(link, at.block, [(netuid, ck) for ck, _ in wallets], near="off", at=at)
    print(f"SN{netuid}: about 350 requests to the node, one to two minutes", file=sys.stderr, flush=True)
    return of_block(patient(read), netuid, wallets)


def patient(read: Callable[[], State], sleep: Callable[[float], None] = time.sleep) -> State:
    """a public node refuses connections for a minute when there were too many (HTTP 429)"""
    for wait in (20, 60):
        try:
            return read()
        except ReadError as e:
            print(f"{clean(str(e))[:200]}; again in {wait} s", file=sys.stderr, flush=True)
            sleep(wait)
    return read()


def of_block(st: State, netuid: int, wallets: Sequence[tuple[str, str]]) -> list[str]:
    bundle = from_state(st, netuid, wallets)
    out = [f"SN{netuid} at block {st.block}, {len(bundle.members)} wallets of the owner side", *owner_keys(st, netuid, wallets)]
    for tracing, name in ((True, "Tracing on, the whole owner side"), (False, "Tracing off, the owner's keys alone")):
        out += [f"{name}:", *lines("Owner alpha lock", lock_check(bundle, tracing)), *lines("Rug risk", rug_check(bundle, tracing))]
    if bundle.pool is not None:
        out.append(f"price {bundle.pool.price_rao / RAO:.6f} TAO. Large holders that are not in the list are not looked for: they can raise Rug risk")
    return out


# ---------------------------------------------------------------- two live.json files
def compare(mine: Mapping[str, Any], theirs: Mapping[str, Any]) -> list[str]:
    out = [f"block {mine['block']} and block {theirs['block']}, rules {mine.get('rules')} and {theirs.get('rules')}"]
    a, b = mine["subnets"], theirs["subnets"]
    out += [f"SN{n}: only in {'mine' if n in a else 'theirs'}" for n in sorted(a.keys() ^ b.keys(), key=int)]
    equal = 0
    for n in sorted(a.keys() & b.keys(), key=int):
        x, y = a[n]["show"], b[n]["show"]
        if not x.get("s") or not y.get("s"):
            out.append(f"SN{n}: no values in {'mine' if not x.get('s') else 'theirs'}")
            continue
        bad = []
        for v, key in VIEWS.items():
            pairs = [("score", *(z["v"].get(v, {}).get("al", [None])[0] for z in (x, y))), *list(zip(SORT, x["s"].get(key) or [None] * 8, y["s"].get(key) or [None] * 8, strict=True))[1:]]
            bad += [f"{key} {name}: {p} / {q}" for name, p, q in pairs if not (p == q if name == "score" else near(p, q))]
        equal += not bad
        out += [f"SN{n} {t}" for t in bad]
    return [*out, f"{equal} of {len(a.keys() & b.keys())} subnets equal. A value may differ because the two blocks are not the same; make both files at nearly the same time"]


def near(p: float | None, q: float | None) -> bool:
    return p is q if p is None or q is None else abs(p - q) <= max(SMALL, PART * max(abs(p), abs(q)))


def load(where: str) -> bytes:
    if not where.startswith("https://"):
        return Path(where).read_bytes()
    with urllib.request.urlopen(urllib.request.Request(where, headers={"user-agent": "dtao-live"}), timeout=30) as r:  # noqa: S310
        return bytes(r.read(64 << 20))


def fetch(where: str) -> dict[str, Any]:
    return dict(json.loads(load(where)))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("netuid", type=int, nargs="?")
    ap.add_argument("--config")
    ap.add_argument("--node", help="wss://... address of an archive node")
    ap.add_argument("--wallets", type=Path)
    ap.add_argument("--block", default="finalized")
    ap.add_argument("--compare", nargs=2, metavar=("MINE", "THEIRS"))
    a = ap.parse_args(argv)
    try:
        if a.compare:
            out = compare(*map(fetch, a.compare))
        elif a.netuid and a.config:
            out = with_database(a.netuid, a.config)
        elif a.netuid and a.node:
            out = without_database(a.netuid, a.node, a.block, listed(json.loads(a.wallets.read_text())) if a.wallets else [])
        else:
            ap.error("a subnet with --config or --node, or --compare")
    except (ReadError, OSError, ValueError) as e:
        print(f"STOP: {clean(str(e))[:400]}")
        return 1
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    safe_output()
    sys.exit(main())
