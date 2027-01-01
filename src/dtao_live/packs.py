"""The files of about ten subnets in one upload (the format: PACKS below). With 142 single files every minute the store would count 6 million uploads a month.

PACKS  sn/<block>-<k>.bin holds the subnets with netuid % n == k. Every update has new names, so nobody can get an old copy. A file is deleted only KEEP_S after the
       prices.json that is ONLINE was seen without it: when live data stops, for whatever reason, the page goes on showing the last files, so they stay and fit
       together. What this program believes to be online does not count, only what the store answers; no answer: nothing is deleted. names-<store>.json lists every file from before its upload until it is deleted, whatever n was then: a stop or another setting leaves none behind. prices.json names the block and n once ALL packs of the block are online.
       The first INDEX bytes: {"schema", "block", "time", "at": {netuid: [start, length, v]}}, filled up with spaces; then one gzip part per subnet. Unpacked it is byte for
       byte what sn/<netuid>.json would be. A subnet whose score is held, or whose page could not be made, stays in the pack with its last good file: then [start, length, v,
       block, time] name the block it was last worked out for.

In a set (file_sets.py) one file more has the number behind the packs, sn/<block>-<n>.bin: live.json of this block, as one gzip stream. It has the form of a name of a pack, so every release lists and
deletes it.

n = 0: packs are switched off (or the scores are), this only deletes what is left.

The files are kept in a folder: after a restart the next packs are whole again. What is online is kept for each store by itself: a dry run says nothing about the real one."""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from .publish import PRICES, Publisher, PublishError, content_hash, encode
from .redact import clean

log = logging.getLogger("dtao.packs")
SCHEMA = "dtao-pack/1"
FILE_MOST = 20 << 20                            # bytes of one subnet's file unpacked; the largest has well under 1 MB. More is no file of ours
INDEX = 2048                                    # bytes of the index; a subnet needs 35, or 65 with a block of its own
KEEP_S = 900                                    # a page may still load from an older pack; it never shows one that is older than this
SLOW_S = 600                                    # between two updates when the uploads of the month run short: a page refuses what is older than 15 minutes
TELL_S = 3600                                   # so long nothing could be deleted, then the owner is told
AGAIN_S = 60                                    # between two tries after a failure, and between two looks at prices.json
MOST = 200                                      # files deleted in one go
PASS = 1000                                     # and in one pass, about 30 s: the scores and the watcher of hanging programs wait for it
SIGNS = {"sn": "packs", "chart": "charts", "trend": "trends"}       # how prices.json calls the files of these folders
TOP = "sn"                                      # the subnet pages; the price charts have a folder and a list of their own (price_chart.py)
NAME = re.compile(r"[a-z]+/(\d+)-(\d+)\.bin")


class File(NamedTuple):
    """one subnet's file"""
    v: str                                      # the beginning of its content hash
    block: int                                  # the last block it was worked out for
    time: str                                   # of that block
    body: bytes                                 # gzip


def names_file(mode: str) -> str:
    """the packs that can be in the store of this mode"""
    return f"names-{mode}.json"


def name(block: int, k: int, top: str = TOP) -> str:
    return f"{top}/{block}-{k}.bin"


def pack(block: int, time: str, files: Mapping[int, File]) -> bytes:
    at, start = dict[str, list[int | str]](), INDEX
    for n, f in sorted(files.items()):
        at[str(n)] = [start, len(f.body), f.v] + ([f.block, f.time] if f.block != block else [])
        start += len(f.body)
    head = encode({"schema": SCHEMA, "block": block, "time": time, "at": at})
    if len(head) > INDEX:
        raise ValueError(f"the index of {len(files)} subnets has {len(head)} bytes")
    return head.ljust(INDEX) + b"".join(f.body for _n, f in sorted(files.items()))


def _open(body: bytes) -> bytes:
    d = zlib.decompressobj(wbits=31)
    out = d.decompress(body, FILE_MOST)
    if not d.eof:
        raise ValueError(f"a file is cut off, or larger than {FILE_MOST >> 20} MB")
    return out


def unpack(raw: bytes) -> tuple[int, dict[int, tuple[str, int, bytes]]]:
    """(block, netuid -> (v, block, the file as JSON)): what a page reads out of a whole pack"""
    head = json.loads(raw[:INDEX])
    if head["schema"] != SCHEMA:
        raise ValueError("not a pack")
    return head["block"], {int(n): (x[2], x[3] if len(x) > 3 else head["block"], _open(raw[x[0]:x[0] + x[1]])) for n, x in head["at"].items()}


@dataclass
class Packs:
    publisher: Publisher
    folder: Path
    n: int                                      # packs per update; 0 = only delete. The packs of before may be another number: online_n
    clock: Callable[[], float]
    top: str = TOP                             # the folder in the store
    keep_s: int = KEEP_S                       # so long an older file stays in the store
    more: tuple[str, ...] = ()                 # the ends of names of other files that go up with the packs of a block, and are told and deleted with them
    tail: int = 0                               # files of a block that have a number behind the packs: 1 in a set, its scores
    note: str = "none yet"
    files: dict[int, File] = field(default_factory=dict)
    online: int | None = None                   # block of the packs the page is to be told of; kept over a restart
    online_n: int = 0                           # how many these are
    told: tuple[int, int] | None = None         # (block, how many) the prices.json names that is online, as last seen in the store
    names: dict[str, float | None] = field(default_factory=dict)  # every pack that can be in the store -> since when no page is told of it; None = told, about to be, or not known
    _listed: bool = False
    _bad: tuple[float, float, str] | None = None                  # (since, last try, why) nothing could be deleted
    _looked: float = float("-inf")
    _ask_again: float = float("-inf")

    def __post_init__(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        for n, (v, block, at) in self._json("kept.json").items():
            if (p := self.folder / f"{n}-{v}.gz").is_file():
                self.files[int(n)] = File(v, block, at, p.read_bytes())
        for p in self.folder.glob("*.gz"):
            if p.name not in {f"{n}-{f.v}.gz" for n, f in self.files.items()}:
                p.unlink()                      # from a stop between the file and the list of files
        mode = self.publisher.sink.mode
        self._names_at, self._online_at = names_file(mode), f"online-{mode}.json"
        was, listed = self._json(self._online_at), self._json(self._names_at)                      # none: the first run after the start sets it
        if self.n and was and not self._told(was["block"], was.get("n", 0)) - listed.keys():             # else they were deleted while packs were off
            self.online, self.online_n = was["block"], was.get("n", 0)
        newest = self.paths(self.online, self.online_n)
        self.names = {p: None if p in newest else since for p, since in listed.items() if self.ours(p)}

    def paths(self, block: int | None, n: int) -> set[str]:
        """the files of one update"""
        return set() if block is None else {*(name(block, k, self.top) for k in range(n + self.tail if n else 0)), *self._told(block, n)}

    def _told(self, block: int, n: int) -> set[str]:
        """those that must be there when prices.json names them: packs of before the first set have no scores beside them"""
        return {*(name(block, k, self.top) for k in range(n)), *(f"{self.top}/{block}{x}" for x in self.more)}

    def _json(self, name: str) -> dict[str, Any]:
        try:
            return dict(json.loads((self.folder / name).read_text()))
        except (OSError, ValueError):
            return {}

    def ours(self, path: str) -> bool:
        """a file of these packs and no other one of the store: a single subnet file sn/<netuid>.json is never one of them"""
        top, _, rest = path.partition("/")
        return top == self.top and (NAME.fullmatch(path) is not None or any(rest.endswith(x) and rest.removesuffix(x).isdigit() for x in self.more))

    def _write(self, name: str, body: bytes) -> None:
        tmp = self.folder / f"{name}.tmp"
        tmp.write_bytes(body)
        os.replace(tmp, self.folder / name)

    def _keep_names(self) -> None:
        if self.names:
            self._write(self._names_at, encode(self.names))
        else:
            (self.folder / self._names_at).unlink(missing_ok=True)

    # ---- the files
    def take(self, docs: Mapping[int, Mapping[str, Any]], alive: Iterable[int]) -> int:
        """the finished files of a run into the store of files; how many have new content. alive: the subnets of now, a file of another one goes"""
        alive, new, before = set(alive), 0, dict(self.files)
        for n in [n for n in self.files if n not in alive]:
            del self.files[n]
        for n, doc in docs.items():
            if n not in alive or n in self.files and doc["block"] < self.files[n].block:
                continue
            v = content_hash(doc)[:12]
            if n in self.files and self.files[n].v == v:
                f = File(v, doc["block"], doc["time"], self.files[n].body)             # looked at again, nothing new: the old text is right for this block too
            else:
                body = encode({**doc, "v": v})
                if clean(body.decode(), addresses=False) != body.decode():             # never expected: the texts are cleaned where they are made
                    log.error("the file of SN%s held a node address or a key: left out", n)
                    continue
                f, new = File(v, doc["block"], doc["time"], gzip.compress(body, 6, mtime=0)), new + 1
                self._write(f"{n}-{v}.gz", f.body)
            self.files[n] = f
        self._write("kept.json", encode({str(n): [f.v, f.block, f.time] for n, f in self.files.items()}))
        for n, f in before.items():
            if n not in self.files or self.files[n].v != f.v:
                (self.folder / f"{n}-{f.v}.gz").unlink(missing_ok=True)
        return new

    # ---- the store
    def send(self, block: int, time: str, more: Mapping[str, bytes] | None = None) -> bool:
        """uploads the packs of this block, and the files `more` (end of the name -> text); True when all of them are online. Raises nothing: the packs before stay the ones the page is told of"""
        if self.online is not None and block <= self.online:
            return True
        if not self.upload(block, time, more):
            return False
        self.commit(block)
        return True

    def used(self, block: int) -> bool:
        """was there an upload under these names already, whatever became of it"""
        return self.online is not None and block <= self.online or not self.paths(block, self.n).isdisjoint(self.names)

    def upload(self, block: int, time: str, more: Mapping[str, bytes] | None = None, scores: bytes | None = None, beside: Mapping[str, bytes] | None = None) -> bool:
        """the packs of this block, `scores` (the file behind them) and `beside` (whole paths: wallet files) side by side. Nobody is told of them before commit()"""
        if not self.files:
            self.note = f"block {block}: there is no page yet"
            return False
        groups: dict[int, dict[int, File]] = {k: {} for k in range(self.n)}
        for n, f in self.files.items():
            groups[n % self.n][n] = f
        try:
            bodies = {name(block, k, self.top): pack(block, time, g) for k, g in groups.items()} | {f"{self.top}/{block}{x}": body for x, body in (more or {}).items()} | ({} if scores is None else {name(block, self.n, self.top): scores})
        except ValueError as e:
            self.note = f"block {block}: {e}: packs must be higher in the settings"
            return False
        self.names |= dict.fromkeys(bodies, self.clock())                              # known before they are there
        self._keep_names()
        failed = {p: why for p, why in self.publisher.put_packs({**bodies, **(beside or {})}, block).items() if why is not None}
        if failed:
            self.note = f"block {block}: {len(failed)} of {len(bodies) + len(beside or {})} files could not be uploaded: {next(iter(failed.values()))}"
            return False
        self.note = f"block {block}: {self.n} packs, {round(sum(map(len, bodies.values())) / 1e6, 1)} MB"
        return True

    def commit(self, block: int) -> None:
        """from here on they are the ones the page is told of"""
        self.names |= dict.fromkeys(self.paths(block, self.n) & self.names.keys())     # the ones before stay until prices.json was seen without them (tidy)
        self._write(self._online_at, encode({"block": block, "n": self.n}))
        self._keep_names()
        self.online, self.online_n = block, self.n

    def tidy(self) -> bool:
        """deletes the packs no page is told of any more; True = none of them is left. Raises nothing. The store is asked once for files that the list of names does not know (a lost
        folder); it need not answer for the others to go"""
        now = self.clock()
        if self._bad and now - self._bad[1] < AGAIN_S:
            return False
        why = self._look(now)
        gone = [p for p, since in self.names.items() if since is not None and now - since >= self.keep_s][:PASS] if why is None and self._looked == now else []
        try:
            for i in range(0, len(gone), MOST):
                self.publisher.sink.delete(part := gone[i:i + MOST])
                for p in part:
                    del self.names[p]
                self._keep_names()
        except (PublishError, OSError) as e:
            why = clean(str(e))[:200]
        if not self._listed:
            try:
                self.names = dict.fromkeys(p for p in self.publisher.sink.names(f"{self.top}/") if self.ours(p)) | self.names          # None: not known yet whether a page is told of them
                self._listed = True
                self._keep_names()
            except (PublishError, OSError) as e:
                why = why or clean(str(e))[:200]
        if why is None:
            self._bad = None
        else:
            log.warning("old packs: %s", why)
            self._bad = (self._bad[0] if self._bad else now, now, why)
        return self._listed and self.names.keys() <= self.paths(self.online, self.online_n)

    def _signpost(self) -> tuple[int, int] | None:
        """(block, how many) as the prices.json says that is online"""
        doc = json.loads(self.publisher.sink.get(PRICES) or b"")
        if not doc["schema"].startswith("dtao-"):
            raise ValueError("not our file")
        x = doc.get(SIGNS[self.top])
        return (int(x["block"]), int(x["n"])) if x else None

    def adopt(self) -> bool:
        """at a start: our folder is lost and the page still loads our files. They stay the ones it is told of until there are new ones. True = found; a store that does not answer
        is asked again after a minute, until our own first prices.json without them is online"""
        now = self.clock()
        if not self.n or self.online is not None or now < self._ask_again:
            return False
        self._ask_again = float("inf")
        try:
            told = self._signpost()
            if told is None or self._told(*told) - set(there := [p for p in self.publisher.sink.names(f"{self.top}/") if self.ours(p)]):
                return False
        except (PublishError, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("the files of before were not found: %s", clean(str(e))[:200])
            self._ask_again = now + AGAIN_S
            return False
        (self.online, self.online_n), self.names = told, dict.fromkeys(there) | self.names | dict.fromkeys(self.paths(*told))
        self._write(self._online_at, encode({"block": self.online, "n": self.online_n}))
        self._keep_names()
        return True

    def _look(self, now: float) -> str | None:
        """reads the prices.json that is online, when that can change something: a file waits to be unnamed, or its time is over. None, or why it could not be read"""
        newest = self.paths(self.online, self.online_n)
        if now - self._looked < AGAIN_S or not any(p not in newest if since is None else now - since >= self.keep_s for p, since in self.names.items()):
            return None
        try:
            self.told = self._signpost()
        except (PublishError, OSError, ValueError, KeyError, TypeError, AttributeError):
            return "prices.json could not be read back, so nobody knows which files it names"
        stay = newest | ({*self.paths(*self.told), name(*self.told, self.top)} if self.told else set())             # with the scores behind them, also when no sets are made any more
        self.names = {p: None if p in stay else now if since is None else since for p, since in self.names.items()}
        self._looked = now
        self._keep_names()
        return None

    def problem(self, what: str = "subnet pages") -> str | None:
        """for the owner's message"""
        if self._bad is None or self.clock() - self._bad[0] < TELL_S:
            return None
        n = len(self.names.keys() - self.paths(self.online, self.online_n))
        return f"Old files of the {what} could not be deleted for {(self.clock() - self._bad[0]) / 60:.0f} minutes, {n} are known: {self._bad[2]}"

    def off(self) -> int:
        """takes every pack back; how many files that were. The ones we know go even when the store does not list its files: then it raises after that"""
        paths = sorted(self.names)
        self.publisher.sink.delete(paths)
        self.names, self.online, self.told = {}, None, None
        self._keep_names()
        (self.folder / self._online_at).unlink(missing_ok=True)
        more = [p for p in self.publisher.sink.names(f"{self.top}/") if self.ours(p) and p not in paths]
        self.publisher.sink.delete(more)
        return len(paths) + len(more)
