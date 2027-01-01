"""The live subnet pages: what the page builder needs is written into a folder, the builder of the designed pages (not part of this repository) runs as a process of its own, its parts go into
sn/<netuid>.json. The loop never waits for it: start() begins a run, ready() is asked in every round.

The folder has what inputs.py describes, all of one score block and from our own tables. Only the pools of the subnets that do not trade yet are read from
the chain here, pinned to that block.

What a page may not show is not in the folder: a possible link that is not settled, and our own words for a missing value."""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import limits, owner_positions
from .contract_values import uploads
from .db.codec import Row, decode
from .events import TRANSFER_NAMES, address
from .model import BLOCKS_PER_DAY, Cls, Member, SubnetId, TaoTransfer, View
from .publish import public_reason, unnamed
from .reads import PinnedReader, Pin, ReadError, key_netuid, to_json, trading
from .redact import clean
from .score import RULES, null_results

if TYPE_CHECKING:
    from .cycle import Outcome
    from .detect import Swap
    from .nodes import Nodes
    from .pgsource import PgSource

log = logging.getLogger("dtao.parts")
S = "SubtensorModule."
LOCK_EVENTS = (S + "PerpetualLockUpdated", S + "ColdkeySwapped")
ANY_TRANSFER = frozenset(S + n for n in TRANSFER_NAMES)
IN_ALPHA = (S + "StakeTransferred", S + "StakeAndHotkeyTransferred")          # the acts a link can rest on, beside TAO transfers and key swaps
POOL = ("SubnetTAO", "SubnetAlphaIn", "SubnetAlphaOut", "SubnetProtocolAlpha")
CHECKS = ("lock", "rug", "cut", "flow", "core_flow")
KEEP_WORDS = (RULES.NEW_VIEW_REASON, RULES.NOTHING_KEPT_REASON, RULES.NOTHING_DUE_REASON)                # reasons of the rules, which the page builder knows by their words
LIMIT_S = 240                                                                  # a run takes about 20 seconds
KIT = Path(__file__).resolve().parents[2] / "page_kit"                         # the builder of the designed pages; not part of this repository
Act = dict[str, Any]


def public(r: Mapping[str, Any]) -> dict[str, Any]:
    """a result with the reasons a reader may see"""
    def why(text: str | None) -> str | None:
        return text if text in KEEP_WORDS else public_reason(text)
    return dict(r) | {"why_unrated": why(r["why_unrated"])} | {k: r[k] | {"why_null": why(r[k]["why_null"])} for k in CHECKS}


def received(r: Row, near: Iterable[Row]) -> int | None:
    """The alpha a transfer brought its receiver. The event itself names the TAO value; the alpha is in the receiver's StakeAdded just before it in the same extrinsic, behind the
    transfer before. None = there is no such leg: no amount is better than a wrong one"""
    first = max((x.idx for x in near if x.idx < r.idx and x.name in ANY_TRANSFER), default=-1)
    legs = [x for x in near if first < x.idx < r.idx and x.name == S + "StakeAdded" and (x.ck, x.netuid) == (r.ck2, r.netuid2)]
    return max(legs, key=lambda x: x.idx).amount2 if legs else None


def act(r: Row, near: Sequence[Row] = ()) -> Act | None:
    """one stored event as the page builder reads it. near: the stake events of its extrinsic"""
    if r.ck is None or r.ck2 is None:
        return None
    out: Act = {"src": address("0x" + r.ck.hex()), "dst": address("0x" + r.ck2.hex()), "event": r.name, "extrinsic_index": r.xt}
    return out | ({"alpha": received(r, near)} if r.name in IN_ALPHA else {"tao": r.amount} if r.name == "Balances.Transfer" else {})


def keys_of(owner: str, swaps: Iterable[Swap]) -> list[tuple[str, int | None]]:
    """every key the owner's account had by coldkey swaps, the oldest first: (key, block of the swap to the next one; None = the one of today)"""
    out, back = [(owner, None)], {x.new: x for x in swaps}
    while (x := back.get(out[0][0])) is not None and x.old not in {k for k, _b in out}:
        out.insert(0, (x.old, x.block))
    return out


@dataclass
class AutoLock:
    """is the owner cut of a subnet locked by itself? The chain has no event for every switch, so an earlier block is only known between two equal reads"""
    spans: dict[int, list[tuple[int, int, bool]]] = field(default_factory=dict)      # netuid -> (first, last read with this state, state), oldest first
    exact: dict[int, dict[int, bool]] = field(default_factory=dict)                  # netuid -> block -> read at exactly this block (from the release)

    @classmethod
    def of(cls, doc: Mapping[str, Any]) -> AutoLock:
        a = cls({int(n): [(b, e, bool(on)) for b, e, on in v] for n, v in (doc.get("spans") or {}).items()})
        for b, row in (doc.get("at") or {}).items():
            for n, on in row.items():
                a.exact.setdefault(int(n), {})[int(b)] = bool(on)
        if "map" in doc:
            a.read(int(doc["block"]), {int(n): bool(on) for n, on in doc["map"].items()})
        return a

    def read(self, block: int, now: Mapping[int, bool]) -> None:
        for n, on in now.items():
            rows = self.spans.setdefault(n, [])
            if rows and rows[-1][1] >= block:
                continue
            if rows and rows[-1][2] == on:
                rows[-1] = (rows[-1][0], block, on)
            else:
                rows.append((block, block, on))

    def at(self, netuid: int, block: int) -> bool | None:
        if (x := self.exact.get(netuid, {}).get(block)) is not None:
            return x
        return next((on for b, e, on in self.spans.get(netuid, ()) if b <= block <= e), None)

    def doc(self) -> dict[str, Any]:
        at: dict[str, dict[str, bool]] = {}
        for n, row in self.exact.items():
            for b, on in row.items():
                at.setdefault(str(b), {})[str(n)] = on
        return {"spans": {str(n): v for n, v in self.spans.items()}, "at": at}


@dataclass
class Made:
    """a finished run"""
    block: int
    at: datetime
    docs: dict[int, dict[str, Any]]                              # the data half of the files, as given to start()
    html: dict[int, str]
    left_out: dict[int, str]
    only: frozenset[int] | None = None                           # a run for these subnets alone


class PageParts:
    def __init__(self, source: PgSource, nodes: Nodes, folder: Path, kit: Path = KIT, command: Sequence[str] | None = None, clock: Callable[[], float] = time.time,
                 memory: Path | None = None, jobs: int = 1):
        """folder: what must be there after a restart (auto_lock.json). kit: from the release. memory: a folder that is not on a disk, for the files of a run (100 MB each)"""
        self.source, self.nodes, self.folder, self.kit, self.clock, self.run_in = source, nodes, folder, kit, clock, memory or folder
        self.command = list(command or [sys.executable, "-B", "-m", "dtao_live.pages.parts"])
        self.jobs = jobs                                         # processes of a run
        self.block: int | None = None                            # of the last run that was started
        self.started = float("-inf")
        self.seconds: float | None = None                        # how long the last finished run took
        self.left_out: dict[int, str] = {}
        self.note: str | None = None                             # why the last run gave nothing
        self._run: tuple[subprocess.Popen[bytes], datetime, dict[int, dict[str, Any]], frozenset[int] | None] | None = None
        self._ended: tuple[object, float] = None, 0.0            # (the process of a run, when it was first seen to have ended)
        self.took: float | None = None                           # seconds of the last run that has ended, of any kind
        self._began = float("-inf")                              # of the last run of any kind; `started` is that of the last one for all subnets
        self._acts: dict[tuple[int, int], Act] = {}              # facts of the past: read once
        self._first_tao: dict[str, TaoTransfer] = {}             # of the accounts that uploaded the code of a contract
        self._hours: dict[int, dict[str, Any]] = {}
        facts = json.loads((kit / "facts.json").read_text())
        self.base = int(facts["base"])                           # lock changes up to here are in the kit's own texts
        self.locks = AutoLock.of(facts["auto"])
        if (own := folder / "auto_lock.json").is_file():
            mine = AutoLock.of(json.loads(own.read_text()))
            self.locks.spans.update({n: v for n, v in mine.spans.items() if v and v[-1][1] >= self.locks.spans.get(n, [(0, 0, False)])[-1][1]})

    # ---- a run
    def running(self) -> bool:
        return self._run is not None and self._run[0].poll() is None

    def look(self) -> None:
        """asked every few seconds: when did the run end? ready() can be asked much later"""
        if (run := self._run) is not None and self._ended[0] is not run[0] and run[0].poll() is not None:
            self._ended = run[0], self.clock()

    @property
    def open(self) -> bool:
        """a run has begun and ready() has not said its end yet"""
        return self._run is not None

    def start(self, out: Outcome, at: datetime, docs: dict[int, dict[str, Any]], multisig: Iterable[str] = (), only: Collection[int] | None = None) -> bool:
        """only: the pages of these subnets, which takes a few seconds. False: one is still running, or something could not be read (note says what); the
        next round tries again"""
        if self._run is not None:
            return False
        try:
            files = self.gather(out, at, multisig)
            owner_positions.copy(docs, files["results.json"]["results"])
            self._write(files)
        except ReadError as e:
            self.note = f"block {out.block}: {clean(str(e))[:200]}"
            return False
        self.block, self._began = out.block, self.clock()
        if only is None:
            self.started = self._began
        few = [] if only is None else ["--only", ",".join(map(str, sorted(only)))]
        env = os.environ | {"PYTHONPATH": os.pathsep.join(filter(None, (str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH")))), "PYTHONUNBUFFERED": "1"}
        with (self.run_in / "log.txt").open("wb") as fh:
            p = subprocess.Popen([*self.command, str(self.run_in / "in"), str(self.run_in / "out"), "--kit", str(self.kit), "--work", str(self.run_in / "work"), "--jobs", str(self.jobs), *few],  # noqa: S603 - our own module
                                 stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env, cwd=self.run_in, start_new_session=True)
        self._run = p, at, docs if only is None else {n: x for n, x in docs.items() if n in only}, None if only is None else frozenset(only)
        return True

    def ready(self) -> Made | None:
        """the parts of a run that has ended since the last time it was asked"""
        if self._run is None or self.block is None:
            return None
        self.look()
        p, at, docs, only = self._run
        took = (self._ended[1] if self._ended[0] is p else self.clock()) - self._began
        if p.poll() is None:
            if took > LIMIT_S:
                self.stop()
                self.note = f"block {self.block}: the page builder took longer than {LIMIT_S // 60} minutes"
            return None
        self._run, self.took, self.seconds = None, took, round(took, 1) if only is None else self.seconds
        made = self.run_in / "out/parts.json"
        try:
            doc = json.loads(made.read_text(encoding="utf-8")) if p.returncode == 0 else None
        except (OSError, ValueError):
            doc = None
        if doc is None or doc["block"] != self.block:
            self.note = f"block {self.block}: {self._last_words() or f'the page builder ended with {p.returncode}'}"
            return None
        faults = {int(n): clean(str(w)) for n, w in doc["faults"].items()}
        self.note, self.left_out = None, faults if only is None else {n: w for n, w in self.left_out.items() if n not in only} | faults
        return Made(self.block, at, docs, {int(n): h for n, h in doc["html"].items()}, faults, only)

    def stop(self) -> None:
        if self._run is not None and self._run[0].poll() is None:
            os.killpg(self._run[0].pid, signal.SIGKILL)
            self._run[0].wait()
        self._run = None

    def _last_words(self) -> str:
        lines = [x for x in (self.run_in / "log.txt").read_text(errors="replace").splitlines() if x.strip()]
        return clean(lines[-1])[:300] if lines else ""

    def problem(self) -> str | None:
        """for the owner's message"""
        if self.note:
            return f"The live subnet pages were not updated. {self.note}"
        if self.left_out:
            some = list(self.left_out.values())[:4]
            return f"{len(self.left_out)} subnet page(s) are not updated, all others are: {'; '.join(some)}"
        return None

    # ---- the folder
    def _write(self, docs: Mapping[str, Any]) -> None:
        target = self.run_in / "in"
        target.mkdir(parents=True, exist_ok=True)
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.run_in / "out/parts.json").unlink(missing_ok=True)
        for name, doc in docs.items():
            (target / name).write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
        tmp = self.folder / "auto_lock.json.tmp"
        tmp.write_text(json.dumps(self.locks.doc()))
        os.replace(tmp, self.folder / "auto_lock.json")

    def gather(self, out: Outcome, at: datetime, multisig: Iterable[str] = ()) -> dict[str, Any]:
        """every file of the folder; raises ReadError when a chain value is missing"""
        reads = self.source.reads(out.block).doc
        results = self._results(out)
        auto = {n: on for n, on in out.state.auto_lock.items() if n and on is not None}
        if len(auto) < len(results):
            raise ReadError("auto-lock was not read")
        self.locks.read(out.block, auto)
        members, hidden = self._members(out)
        reads = reads | {"wallets": {k: w for k, w in reads["wallets"].items() if k not in hidden}}
        events = self._lock_events(out.block)
        older = {r[k]["as_of"] for views in results.values() for r in views.values() for k in ("cut", "core_flow")} - {None, out.block}
        times = {b: self._ms(b, out.block, at) for b in older | {e[0] for e in events}}
        idle = {n: p for n, p in out.state.idle_prices.items() if trading(out.state, n) == "not_started"}
        sids = {n: s.sid for n, s in out.state.subnets.items() if n}
        changed = {(e[0], n) for e in events for n in self._touched(e, sids, members)}
        at_event: dict[str, dict[str, bool]] = {}
        for b, n in sorted(changed):
            if (on := self.locks.at(n, b)) is not None:
                at_event.setdefault(str(b), {})[str(n)] = on
        return {"results.json": {"block": out.block, "block_hash": reads["block_hash"], "limits": limits.now(), "results": results},
                "reads.json": reads,
                "members.json": {"members": [dataclasses.asdict(m) for m in members], "acts": self._acts_of(members), "acts_alpha": "legs", "uploads": uploads(self.source, members, out.block, self._first_tao)},
                "hours.json": {str(b): self._windows(b) for b in sorted(older)},
                "pools_not_started.json": self._idle_pools(out, sorted(idle)),
                "extra.json": {"timestamp_ms": int(at.timestamp() * 1000), "auto_lock": {str(n): on for n, on in auto.items()}, "auto_lock_at": at_event, "lock_events": events,
                               "block_ms": {str(b): ms for b, ms in times.items()}, "prices": self._idle_prices(out, idle), "gamma_blocks": {}, "multisig": sorted(multisig),
                               "owner_keys": {str(n): keys_of(s.owner_coldkey, self.source.swaps(out.block)) for n, s in out.state.subnets.items() if n and s.owner_coldkey}}}

    @staticmethod
    def _idle_prices(out: Outcome, idle: Mapping[int, int]) -> dict[str, dict[str, int]]:
        """block -> netuid -> price of the subnets that do not trade yet: at the score block, and at the start of a window, for one that is younger at its registration. The page shows the change between them"""
        rows = {str(out.block): {str(n): p for n, p in idle.items()}}
        for d, per in sorted(out.state.idle_starts.items()):
            for n, p in sorted(per.items()):
                if n in idle and (at := max(out.block - d * BLOCKS_PER_DAY, out.state.subnets[n].sid.reg_block)) < out.block:
                    rows.setdefault(str(at), {})[str(n)] = p
        return rows

    def _results(self, out: Outcome) -> dict[str, dict[str, Any]]:
        have: dict[SubnetId, dict[View, Any]] = {}
        for r in out.results:
            have.setdefault(r.sid, {})[r.view] = r
        full = {}
        for n, s in sorted(out.state.subnets.items()):
            if n:
                views = null_results(s.sid, out.block, "not scored at this block") | have.get(s.sid, {})
                full[str(n)] = {v.value: public(dataclasses.asdict(r)) for v, r in views.items()}
        return full

    def _members(self, out: Outcome) -> tuple[list[Member], set[str]]:
        """(the settled links, "netuid|wallet" of those that are only a possible link)"""
        rows, hidden = [], set[str]()
        for n, s in out.state.subnets.items():
            mine = self.source.members(s.sid, out.block) if n else []
            rows += [m for m in mine if m.cls is not Cls.PENDING and m.from_block <= out.block]
            hidden |= {f"{n}|{ck}" for ck in unnamed(mine)}
        return rows, hidden

    def _acts_of(self, members: Iterable[Member]) -> dict[str, Act]:
        want = {tuple(e) for m in members for e in m.evidence}
        if new := want - self._acts.keys():
            store = self.source.store
            names = {*IN_ALPHA, S + "ColdkeySwapped"}
            kinds = [i for n, i in store.names(()).items() if n in names]
            for table, where, more in (("chain_event", "block = ANY(%s) AND name = ANY(%s)", [kinds]), ("tao_transfer", "block = ANY(%s)", [])):       # few links rest on TAO alone
                blocks = sorted({b for b, _i in new - self._acts.keys()})
                for lo in range(0, len(blocks), 5000):
                    rows = [r for r in store._fetch(table, where, (blocks[lo:lo + 5000], *more)) if (r.block, r.idx) in new]
                    near: dict[tuple[int, int | None], list[Row]] = {(r.block, r.xt): [] for r in rows if r.name in IN_ALPHA}
                    for x in store.extrinsic_rows(near) if near else ():
                        near[x.block, x.xt].append(x)
                    self._acts |= {(r.block, r.idx): a for r in rows if (a := act(r, near.get((r.block, r.xt), ())))}
        return {f"{b}:{i}": self._acts[b, i] for b, i in sorted(want) if (b, i) in self._acts}

    def _lock_events(self, block: int) -> list[list[Any]]:
        rows = self.source.store.named_rows(LOCK_EVENTS, self.base, block)
        return [[r.block, r.xt, "event", r.name, decode(r)["args"]] for r in rows]

    @staticmethod
    def _touched(event: Sequence[Any], sids: Mapping[int, SubnetId], members: Iterable[Member]) -> set[int]:
        """the subnets whose lock history has this event"""
        args = event[4]
        if "netuid" in args:
            return {args["netuid"]} & sids.keys()
        new = address(args["newColdkey"])
        return {m.sid.netuid for m in members if m.coldkey == new and m.cls is Cls.OWNER_KEY}

    def _ms(self, block: int, head: int, at: datetime) -> int:
        """time of a block; one of the loaded archive has none stored: from the distance, right to minutes"""
        when = self.source.points.block_time(block) or at - timedelta(seconds=12 * (head - block))
        return int(when.timestamp() * 1000)

    def _windows(self, block: int) -> dict[str, Any]:
        """windows and pools of an hour block: it was a score block, so its reads are stored"""
        if block not in self._hours:
            try:
                doc = to_json(self.source.points.load_state(block))
            except KeyError as e:
                raise ReadError(str(e)) from None
            self._hours = {b: x for b, x in self._hours.items() if b > block - 14_400} | {block: {k: doc[k] for k in ("starts", "pool_starts")}}
        return self._hours[block]

    # ---- the chain
    def _chain(self, out: Outcome, what: str, fn: Callable[[PinnedReader], Any]) -> Any:
        return self.nodes.try_each(out.block, what, lambda node: fn(PinnedReader(node.link(), Pin(out.block, out.state.block_hash))))

    def _idle_pools(self, out: Outcome, netuids: Sequence[int]) -> dict[str, dict[str, int]]:
        if not netuids:
            return {}
        keys = {(n, k): key_netuid("SubtensorModule", k, n) for n in netuids for k in POOL}
        got = self._chain(out, "pools before trading", lambda r: r.storage(list(keys.values())))
        return {str(n): {k: int.from_bytes(got[keys[n, k]] or b"", "little") for k in POOL} for n in netuids}


def pace(every: int | None) -> str:
    """how often the subnet pages go up, for the owner"""
    if every is None:
        return "The subnet pages stop until the end of the month, the table goes on."
    return f"The subnet pages are updated every {f'{every // 60} minutes' if every >= 120 else 'minute'}, the table goes on as before."


def due(last: float, now: float, every: int | None) -> bool:
    return every is not None and now - last >= every - 5                       # a round may start a few seconds early


def file_docs(made: Made, held: Iterable[int], online: Iterable[int]) -> dict[int, dict[str, Any]]:
    """sn/<netuid>.json of a finished run. A subnet whose score is held, or whose page could not be made, keeps the file it has; html None = nothing to show live"""
    keep, have, out = set(held) | set(made.left_out), set(online), {}
    for n, doc in made.docs.items():
        if n in keep and (n in have or n in made.left_out):
            continue
        out[n] = doc | {"html": None if n in keep or not doc["views"] else made.html.get(n)}
    return out
