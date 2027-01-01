"""No scored subnet loses its score because of something we did not read or decide: the last settled score stays, and the owner is told.

A result without a grade is replaced for the public file by the last stored one with a grade, whole, so that its numbers belong together; price and market
cap stay live. A result with a grade that lacks one check gets that check from the last one that had it. live.json names every such view (doc()). Nothing
stored is changed: the database keeps what was worked out, with its reason.

Not held:
  the rules give no score            a new subnet, no trading yet, the owner changed inside the window
  a check we do know got worse       its grade is below the held score: the new checks are shown and the score says "pending". (A check that is at 0 for
                                     certain already makes the score 0 in score.py.) For a subnet that is out its new checks are in doubt: all "pending"
  the pool was not read              there is no price either; the next cycle reads it again
  a check that has a grade           it is known, also without a value: nothing is due yet, or nothing was kept (RULES 10.14)
  a new subnet's check               it has no score, but its last values of the last two hours stay in place of a check that could not be read

There is no time limit: the last settled score stays, with the date it is from, until there is a new one. Only Owner cut lock of the rules before 8.1 is
never shown again (regrade.py): a score that needs it does not stand.
Its grades follow the limits in force (regrade.py), so that a value, its grade and the hint beside it always agree. When such a score needs a check it does not have, it does not stand any more."""
from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol

from . import held_words, past
from .model import CheckValue, PoolPoint, Result, SubnetId, View
from .regrade import graded_now
from .score import RULES, null_results

CHECKS = ("lock", "rug", "cut", "flow")
COLUMN = {View.L30: "L", View.K30: "K", View.L180: "L180", View.K180: "K180"}          # the views as live.json calls them
BY_RULE = (past.WHY, "former owner", "-day window start", "window has no blocks yet", "never started", "no new alpha in the window")
YOUNG_MAX = 600                      # blocks (2 h) a check of a subnet without a score is held
NAMES = {View.L30: "30 days", View.L180: "180 days", View.K30: "30 days, Tracing off", View.K180: "180 days, Tracing off"}


class Store(Protocol):
    def last_with(self, sid: SubnetId, view: View, before: int, need: str, young: bool = False) -> Result | None: ...


@dataclass(frozen=True)
class Held:
    what: tuple[str, ...]                                          # ("score",) = the whole view, else the checks that are older
    block: int                                                     # of the lowest one
    why: str


@dataclass
class Shown:
    results: list[Result]
    withheld: dict[SubnetId, str]                                  # those that stay "pending"
    held: dict[tuple[SubnetId, View], Held] = field(default_factory=dict)
    used: set[int] = field(default_factory=set)                                          # every score block something held comes from: the clean-up leaves it
    fell: dict[tuple[SubnetId, View], str] = field(default_factory=dict)                 # a check got worse: "pending" now; why there is no new score
    regraded: set[tuple[SubnetId, View]] = field(default_factory=set)                    # of those: no check got worse, but with the limits of now its last score needs one it does not have
    raw: dict[tuple[SubnetId, View], str] = field(default_factory=dict)                  # the code's own reason of a held or fallen view: for the owner's message, never public

    def problems(self, skip: Collection[SubnetId] = ()) -> dict[str, tuple[str, int | None]]:
        """for the owner: alert key -> (what is missing in plain words, the block of the last settled score). One key for each subnet; the worst one when its views differ"""
        out: dict[str, tuple[str, int | None]] = {}
        for sid in {s for s, _v in self.fell} - set(skip):
            views = [v for s, v in self.fell if s == sid]
            raw = self.raw.get((sid, views[0]))
            why = "its last score does not stand with the limits of now" if all((sid, v) in self.regraded for v in views) else "another check got worse meanwhile"
            out[f"fell:{sid.netuid}"] = f"{why}, and {held_words.missing(('score',), raw)}{held_words.which(views)}", None
        for sid in {s for s, _v in self.held} - {s for s, _v in self.fell} - set(skip):
            of = {v: h for (s, v), h in self.held.items() if s == sid}
            views = [v for v, h in of.items() if h.what == ("score",)] or list(of)
            h = of[views[0]]
            out[f"held:{sid.netuid}"] = held_words.missing(h.what, self.raw.get((sid, views[0]), h.why)) + held_words.which(views), min(x.block for x in of.values())
        return out

    def doc(self, time: Callable[[int], datetime]) -> dict[int, dict[str, dict[str, Any]]]:
        """netuid -> view -> what is older, for live.json (the form a page reads)"""
        out: dict[int, dict[str, dict[str, Any]]] = {}
        for (sid, view), h in self.held.items():
            out.setdefault(sid.netuid, {})[COLUMN[view]] = {"what": h.what[0] if len(h.what) == 1 else list(h.what), "block": h.block, "time": stamp(time(h.block)), "why": h.why}
        return out

    def hourly(self, time: Callable[[int], datetime]) -> dict[str, Any] | None:
        """the last hourly update behind the Owner cut lock and Core flow that are shown as current, the oldest when they differ. `newest`: what the page judges
        the file by, so that one subnet that stands still does not switch off the others"""
        old = [c.as_of for r in self.results if ("score",) != getattr(self.held.get((r.sid, r.view)), "what", None) for c in (r.cut, r.core_flow) if c.value is not None and c.as_of]
        return {"block": min(old), "time": stamp(time(min(old))), "newest": {"block": max(old), "time": stamp(time(max(old)))}} if old else None

    def hourly_blocks(self) -> dict[int, int]:
        """netuid -> the oldest hourly value it shows in any view, also in one whose whole score is held"""
        out: dict[int, int] = {}
        for r in self.results:
            for c in (r.cut, r.core_flow):
                if c.value is not None and c.as_of:
                    out[r.sid.netuid] = min(c.as_of, out.get(r.sid.netuid, c.as_of))
        return out

    def words(self, skip: Collection[SubnetId] = ()) -> str:
        """for the owner's message: subnets, the views, the reason of the first; "" = none"""
        by: dict[SubnetId, list[View]] = {}
        for sid, view in self.held:
            if sid not in skip:
                by.setdefault(sid, []).append(view)
        if not by:
            return ""
        parts = [f"SN{sid.netuid} ({'all views' if len(vs) == len(View) else '; '.join(NAMES[v] for v in vs)}: {self.held[sid, vs[0]].why}; from block {min(self.held[sid, v].block for v in vs)})"
                 for sid, vs in by.items()]
        return f"{len(by)} subnet(s) show their last settled score: " + ", ".join(parts[:8]) + (f" and {len(parts) - 8} more" if len(parts) > 8 else "")


def stamp(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def by_rule(why: str | None) -> bool:
    return why is not None and (why == RULES.NEW_VIEW_REASON or any(x in why for x in BY_RULE))


def worse(new: Result, old: Result) -> bool:
    """is a check of the new result, as far as it is known, already below the old score?"""
    assert old.grade is not None
    return any(g is not None and g < old.grade for g in (getattr(new, k).grade for k in CHECKS))


def shown(block: int, results: Iterable[Result], withheld: Mapping[SubnetId, str], pools: Mapping[int, PoolPoint | None], store: Store, unread: Collection[SubnetId] = ()) -> Shown:
    """`unread`: subnets whose pool was not read at the block"""
    out, results = Shown([], dict(withheld)), list(results)
    for sid in withheld.keys() - {r.sid for r in results}:              # its scoring broke before there was a result
        p = pools.get(sid.netuid)
        now = (p.price_rao, p.mcap) if p and p.price_rao else (None, None)
        results += [replace(r, price_rao=now[0], mcap_rao=now[1]) for r in null_results(sid, block, f"withheld: {withheld[sid]}").values()]
    for r in results:
        if r.sid in unread:
            out.results.append(r)
        elif r.grade is None:
            out.results.append(_whole(out, block, r, withheld, store))
        else:
            out.results.append(_checks(out, block, r, store))
    return out


def _whole(out: Shown, block: int, r: Result, withheld: Mapping[SubnetId, str], store: Store) -> Result:
    old = None if by_rule(r.why_unrated) else store.last_with(r.sid, r.view, r.block, "grade")
    if old is not None:
        out.used.add(old.block)
        old = graded_now(old)
        if old.grade is None:
            out.regraded.add((r.sid, r.view))
    if old is not None and old.grade is not None and not worse(r, old):
        out.held[r.sid, r.view] = Held(("score",), old.block, public(r.why_unrated))
        out.raw[r.sid, r.view] = r.why_unrated or ""
        out.withheld.pop(r.sid, None)
        return replace(old, price_rao=r.price_rao, mcap_rao=r.mcap_rao)
    if old is not None:
        out.fell[r.sid, r.view] = public(r.why_unrated)
        out.raw[r.sid, r.view] = r.why_unrated or ""
    if r.sid not in withheld and young(r):
        return _checks(out, block, r, store, True)                       # it has no score by the rules, but a check it just had stays when this one could not be read
    if r.sid in withheld:                                                # nothing of the doubtful block is shown
        return replace(null_results(r.sid, r.block, r.why_unrated or "withheld")[r.view], price_rao=r.price_rao, mcap_rao=r.mcap_rao)
    return r


def young(r: Result) -> bool:
    """no score only because of the subnet's age; with another owner inside the window an older check is not its own"""
    return (r.why_unrated == RULES.NEW_VIEW_REASON or "-day window start" in (r.why_unrated or "")) and not any("former owner" in (getattr(r, k).why_null or "") for k in CHECKS)


def odd_states(made: Iterable[Result], see: Shown) -> list[Result]:
    """the results whose Owner cut lock is known and is shown as something else: a number against "not due" or "0% cut". A whole older score is another thing: it stands with its own numbers and its date"""
    now = {(r.sid, r.view): r.cut for r in see.results}
    return [r for r in made if r.cut.grade is not None and (c := now.get((r.sid, r.view))) is not None and c.grade is not None and (c.value is None) != (r.cut.value is None)
            and ("score",) != getattr(see.held.get((r.sid, r.view)), "what", None)]


def _checks(out: Shown, block: int, r: Result, store: Store, unrated: bool = False) -> Result:
    for k in CHECKS:
        c: CheckValue = getattr(r, k)
        if c.value is None and c.grade is None and not by_rule(c.why_null) and (old := store.last_with(r.sid, r.view, r.block, k, unrated)) is not None \
                and not (unrated and block - old.block > YOUNG_MAX) and getattr(now := graded_now(old), k).value is not None:               # Owner cut lock of older rules is none of today
            out.used.add(old.block)
            had = out.held.get((r.sid, r.view))
            out.held[r.sid, r.view] = Held((*(had.what if had else ()), k), min(old.block, had.block if had else old.block), had.why if had else public(c.why_null))
            out.raw.setdefault((r.sid, r.view), c.why_null or "")
            r = replace(r, **{k: getattr(now, k)})
    return r


def public(why: str | None) -> str:
    """a few words; the wallets whose link is not settled are named on the status page only"""
    from .publish import public_reason
    return public_reason(why) or "no value"
