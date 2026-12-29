"""Do the chain values we read still have the name and the form this release knows? The chain describes itself (metadata): every map with its keys and values, every runtime call with its answer.

Asked at the start and at every new chain version, BEFORE the first score of that version (service.pass_once). chain_forms.json has the forms of the values in USED as they were when the
release was made (`python -m dtao_live.chain_form --config FILE` writes it anew). A value that is gone or has another form is refused from then on (reads.REFUSED): nobody takes "nothing there"
for 0. What that means depends on who needs it:
  score    no new score: the last ones stay with their time, prices go on
  hour     the hourly update waits: the last Owner cut lock and Core flow stay
  price    the price is worked out from the pool instead (the same number but for 0.0002%)
  aside    one part of the page or of the wallet search waits
In each case a message names the value. What the description cannot show, a map that keeps its name and is empty from one day to the next, is found where it is read (reads.guard)."""
from __future__ import annotations

import argparse
import json
import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from . import reads
from .cut_reads import KINDS, SM
from .reads import POOL, Pin, ReadError

log = logging.getLogger("dtao.form")
FORMS = Path(__file__).with_name("chain_forms.json")
SCORE, HOUR, PRICE, ASIDE = "score", "hour", "price", "aside"
TRIES = 5                                     # looks at one version that may fail before the scores go on without
AGAIN_S, LATER_S = 1200.0, 3600.0             # the next look while something is refused, and after TRIES without an answer


class Use(NamedTuple):
    who: str
    fields: tuple[str, ...] = ()              # of the value, when the library decodes it by name: only these have to be as before. () = read raw, all of it
    whether: bool = False                     # only whether there is one counts, so the value may have any form


def _used() -> dict[str, Use]:
    out = {f"{SM}.{item}": Use(HOUR) for item, _o, _h in KINDS.values()}
    out |= {f"{p}.{i}": Use(SCORE) for p, i, _h in POOL.values()}
    out |= {f"{SM}.{i}": Use(SCORE) for i in ("NetworksAdded", "NetworkRegisteredAt", "SubnetOwner", "SubnetOwnerHotkey", "FirstEmissionBlockNumber", "Owner", "DecayingLock", "UnlockRate", "HotkeyLock",
                                              "DecayingHotkeyLock", "ColdkeyMinerCollateral", "MinerCollateral", "TotalStake", "SubnetworkN", "Keys", "TotalHotkeyAlpha", "StakingHotkeys", "TotalAlphaStaked")}
    out[f"{SM}.Lock"] = Use(SCORE, ("locked_mass", "last_update"))
    out |= {f"Lending.{i}": Use(SCORE, ("lifted_tao", "lifted_alpha", "collateral")) for i in ("LongPositions", "BuyLongPositions")}
    out |= {f"Lending.{i}": Use(SCORE) for i in ("LongLiftTotal", "LongCollateralTotal", "TotalPositions", "BuyLongLockedCollateral")}
    out["Lending.Positions"] = Use(ASIDE, ("lifted_tao", "q", "proceeds", "kind", "opened_at"))
    out |= {"System.Number": Use(SCORE), "Timestamp.Now": Use(SCORE)}
    out |= {f"{SM}.{i}": Use(ASIDE) for i in ("OwnerCutAutoLockEnabled", "SubnetMovingPrice", "TaoUsdPrice")}
    out |= {n: Use(ASIDE) for n in (f"{SM}.SubnetIdentitiesV3", "Contracts.ContractInfoOf", "Contracts.CodeInfoOf", "System.Account", "Swap.FeeRate")} | {"Proxy.Proxies": Use(ASIDE, whether=True)}
    out |= {"api:StakeInfoRuntimeApi.get_stake_info_for_coldkeys": Use(SCORE, ("netuid", "hotkey", "stake")), "api:DelegateInfoRuntimeApi.get_delegate": Use(SCORE, ("nominators",)),
            "api:SwapRuntimeApi.current_alpha_price_all": Use(PRICE, ("netuid", "price")), "api:SwapRuntimeApi.current_alpha_price": Use(PRICE)}
    return out


USED = _used()


# ================================================================ the chain's description
def forms(meta: Any) -> dict[str, Any]:
    """name -> its form, of everything in USED that this description has. meta: the metadata as the library gives it (version 15: maps and runtime calls)"""
    v = next(iter(meta[1].values()))
    types = {t["id"]: t["type"] for t in v["types"]["types"]}

    def form(i: int, seen: tuple[int, ...] = ()) -> Any:
        if i in seen:
            return "itself"
        t, seen = types[i], (*seen, i)
        kind, d = next(iter(t["def"].items()))
        if kind == "primitive":
            return d
        if (t.get("path") or [""])[-1] == "AccountId32":
            return "account"
        if kind == "composite":
            f = d["fields"]
            if len(f) == 1 and not f[0]["name"]:
                return form(f[0]["type"], seen)
            return {x["name"]: form(x["type"], seen) for x in f} if f and all(x["name"] for x in f) else [form(x["type"], seen) for x in f]
        if kind == "variant":
            return {"one of": {x["name"]: [form(y["type"], seen) for y in x["fields"]] for x in d["variants"]}}
        if kind == "tuple":
            return [form(x, seen) for x in d]
        if kind == "array":
            return ["array", d["len"], form(d["type"], seen)]
        return [kind, form(d["type"], seen)] if "type" in d else kind

    out: dict[str, Any] = {}
    for p in v["pallets"]:
        for e in (p.get("storage") or {}).get("entries", ()):
            if (name := f"{p['name']}.{e['name']}") in USED:
                kind, t = next(iter(e["type"].items()))
                out[name] = {"value": form(t)} if kind == "Plain" else {"hashers": list(t["hashers"]), "key": form(t["key"]), "value": form(t["value"])}
    for a in v.get("apis") or ():
        for m in a["methods"]:
            if (name := f"api:{a['name']}.{m['name']}") in USED:
                out[name] = {"asked": [form(x["ty"]) for x in m["inputs"]], "value": form(m["output"])}
    return out


def _fields(x: Any, want: tuple[str, ...]) -> dict[str, Any]:
    """name -> form of these fields, wherever they stand in the value"""
    got: dict[str, Any] = {}
    if isinstance(x, Mapping):
        got |= {k: v for k, v in x.items() if k in want}
        x = list(x.values())
    for y in x if isinstance(x, list) else ():
        got = _fields(y, want) | got
    return got


def differs(name: str, was: Any, now: Any) -> str | None:
    if now is None:
        return "it is not there any more"
    fields = USED[name].fields
    for part in was.keys() - ({"value"} if USED[name].whether else set()):
        a, b = (_fields(x.get(part), fields) if part == "value" and fields else x.get(part) for x in (was, now))
        if a != b:
            what = {"value": "its value", "key": "its key", "hashers": "its key", "asked": "its question"}[part]
            lost = sorted(k for k in a if a[k] != b.get(k)) if part == "value" and fields else []
            return f"{what} has another form" + (f": {', '.join(lost)}" if lost else "")
    return None


# ================================================================ the look
class ChainForm:
    def __init__(self, known: Mapping[str, Any] | None = None, clock: Callable[[], float] = time.time):
        self.clock = clock
        self.known = known if known is not None else json.loads(FORMS.read_text())["forms"] if FORMS.is_file() else {}
        self.spec: int | None = None                       # the chain version of the last look
        self.changed: dict[str, str] = {}                  # name -> what is different
        self.tries: tuple[int | None, int] = (None, 0)
        self.next: float | None = None                     # when to look again at the same version; None = all is as we know it
        self.unseen: str | None = None                     # this version was not looked at, and the scores go on
        self.note = "not looked at yet"

    def _look(self, at: Pin, ask: Callable[..., Any], other: bool = False) -> dict[str, str]:
        """name -> what is different, by one node (other: by another one than the first)"""
        now = forms(ask(lambda link: link.do("the chain's description of itself", lambda sub: described(sub, at.hash), lambda v: None if v else "empty"), other))
        if not now:
            raise ReadError("a description without any value we know")
        calls = any(n.startswith("api:") for n in now)     # an older kind of description (version 14) has no runtime calls: nothing is said about them
        return {n: why for n, was in self.known.items() if n in USED and (calls or not n.startswith("api:")) and (why := differs(n, was, now.get(n))) is not None}

    def step(self, spec: int | None, at: Pin, ask: Callable[..., Any], since: int | None = None) -> None:
        """before a score. ask(fn, other): fn on the first node that answers, or on another one than that. since: the first block of this chain version, from which on a value is refused: the hour or
        the day before `at` is read later. Raises ReadError when the description cannot be had: then this score waits, TRIES times at most"""
        again = spec == self.spec
        if spec is None or not self.known or again and (self.next is None or self.clock() < self.next):
            return
        found: dict[str, str] | None
        try:
            found = self._look(at, ask)
            if any(USED[n].who == SCORE for n in found):   # before all scores stop, a second node has to say the same
                try:
                    second = self._look(at, ask, other=True)
                    found = {n: why for n, why in found.items() if n in second}
                except Exception as e:  # noqa: BLE001 - no other node: the one we have counts
                    log.info("no second look at chain version %s: %s", spec, str(e)[:200])
        except Exception as e:
            if again:                                      # what was found before stays
                self.next = self.clock() + AGAIN_S
                return
            n = self.tries[1] + 1 if self.tries[0] == spec else 1
            self.tries = spec, n
            self.note = f"chain version {spec} was not looked at: {type(e).__name__}: {str(e)[:200]}"
            log.warning(self.note)
            if n < TRIES:
                raise ReadError(self.note) from e
            found = None                                   # the description itself has another form: what is read still says what it is, and reads.guard looks for what is empty
        self.spec, first = spec, min(at.block, at.block if since is None else since)
        self.changed = found or {}
        self.next = self.clock() + LATER_S if found is None else self.clock() + AGAIN_S if found else None
        self.unseen = f"{self.note} ({n} times)" if found is None else None
        reads.REFUSED.clear()
        reads.REFUSED.update({n: (first, f"{n} since chain version {spec}: {why}") for n, why in self.changed.items()})
        reads.GUARD_FROM[0] = first
        if found is not None:
            self.note = f"chain version {spec}: " + (f"{len(self.changed)} of {len(self.known)} values have another form" if self.changed else f"all {len(self.known)} values as we know them")
        (log.warning if self.changed else log.info)(self.note)

    def stops(self) -> str | None:
        """why there can be no new score"""
        bad = [n for n in self.changed if USED[n].who == SCORE]
        return "; ".join(reads.REFUSED[n][1] for n in sorted(bad)[:5]) if bad else None

    def problem(self) -> str | None:
        """for the message: what changed, and what is empty all at once (reads.guard)"""
        said = [f"{n.removeprefix('api:')} ({EFFECT[USED[n].who]}): {why}" for n, why in sorted(self.changed.items())]
        if reads.FROM_POOL and not any(USED[n].who == PRICE for n in self.changed):
            said.append(f"the chain's prices ({EFFECT[PRICE]}): {reads.FROM_POOL['why']}")
        said += [f"{n} ({EFFECT[USED[n].who if n in USED else SCORE]}): empty for all subnets at once, block {b}" for n, b in sorted(reads.EMPTY.items())]
        return "; ".join(said) or None


EFFECT = {SCORE: "no new scores", HOUR: "Owner cut lock and Core flow keep their last value", PRICE: "worked out from the pools instead", ASIDE: "a small part of the pages waits"}


def described(sub: Any, block_hash: str) -> Any:
    runtime = sub.init_runtime(block_hash=block_hash)
    meta = getattr(runtime, "metadata_v15", None) or runtime.metadata.value
    return getattr(meta, "value", meta)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="writes chain_forms.json: the forms of all chain values this release reads, at the newest block of the first node")
    ap.add_argument("--config", required=True)
    a = ap.parse_args(argv)
    from .settings import load, make_nodes
    nodes = make_nodes(load(a.config))
    nodes.poll()
    assert nodes.active is not None
    link = nodes.active.link()
    at = reads.pin(link, "finalized")
    got = forms(link.do("the chain's description of itself", lambda sub: described(sub, at.hash)))
    if lost := sorted(USED.keys() - got.keys()):
        raise SystemExit(f"STOP: the chain has no {', '.join(lost)}")
    FORMS.write_text(json.dumps({"block": at.block, "forms": got}, indent=0, sort_keys=True) + "\n")
    print(f"{len(got)} forms of block {at.block} in {FORMS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
