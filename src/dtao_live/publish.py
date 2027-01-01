"""Results -> live.json and sn/<netuid>.json -> a folder (dry run) or Vercel Blob.

live.json: the texts and sort keys of every table row, made by pages/live.py (doc). "pending" = no value or withheld.
sn/<netuid>.json: the four views with every check, its wallet rows and the reason of every null.

Cost rule: live.json is uploaded when its content changed (block and time do not count) and at most every live_min_s; an unchanged file again after
REFRESH_S, so that the page can tell "nothing changed" from "service down". A subnet file: changed content, at most every detail_min_s; every SLOW_S as soon
as the uploads left this month only allow that until its end, and none when what is left belongs to live.json (file_interval). live.json names, for every
subnet file, its content and the block at which it was last worked out (pointers): a page asks for a subnet file only when that name is a new one."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple, Protocol

from . import past
from .model import CheckValue, Cls, Member, Result, SubnetId, View
from .redact import clean, remember
from .score import null_results

log = logging.getLogger("dtao.publish")
SCHEMA, LIVE, PRICES = "dtao-live/1", "live.json", "prices.json"
SCORES_ONLY = frozenset({"scores"})                      # holds that keep prices going: by hand, `dtao-live hold scores "why"`
REFRESH_S = 300                               # the page refuses a file whose block is more than 15 minutes old
SLOW_S = 900                                  # a subnet file when the month's uploads run short
UNEVEN_S = 25                                 # a fast cycle behind a slow one is this much nearer to it: the starts are live_min_s apart, the uploads are not
OLD_S = 150                                   # so long a replaced file may still be what the store shows: about 60 s were seen (24 Dec 2026), and a new query does not get past it
PACK_AGE_S = 3600                             # its name never comes back, so a copy of it is never old
SIDE_BY_SIDE = 8                              # uploads at once
OFF = {"schema": "dtao-live/off"}             # what the page shows its built-in numbers for
CHECKS = ("lock", "rug", "cut", "flow", "core_flow")
READ_S = 8.0                                  # the main loop looks at prices.json once a minute (packs.py): a store that hardly answers must not hold up the scores
API_VERSION = "11"                            # x-api-version of the Vercel Blob API this was written for
VOLATILE = ("block", "time", "v", "acts")       # acts: how far trades and locks are counted, new in every cycle


class PublishError(RuntimeError):
    pass


# ---- content (pure)
def by_subnet(results: Iterable[Result]) -> dict[SubnetId, dict[View, Result]]:
    out: dict[SubnetId, dict[View, Result]] = {}
    for r in results:
        out.setdefault(r.sid, {})[r.view] = r
    return dict(sorted(out.items(), key=lambda kv: kv[0].netuid))


def live_doc(reads: Mapping[str, Any], results: Iterable[Result], at: datetime, *, scores: bool, withheld: Mapping[SubnetId, str],
             idle: Mapping[int, int] | None = None, first: Mapping[str, Any] | None = None, auto_lock: Mapping[int, bool | None] | None = None,
             cut_setting: Mapping[int, float] | None = None, leave_out: Collection[int] = ()) -> dict[str, Any]:
    """live.json through pages/live.py, the function the built page is checked against. reads: reads.to_json of the score block. withheld: subnets whose
    scores must not be shown now. A subnet without a result is in the file as well, every score "pending". idle: rao per alpha at the block of the subnets that do
    not trade yet, first: their prices at the window starts (first_prices.py). auto_lock, cut_setting: is new owner cut locked by itself, and the owner's share of new alpha."""
    from .pages import live
    from .pages.inputs import Snap
    have = {sid.netuid: views for sid, views in by_subnet(results).items()}
    block, full = int(reads["block"]), {}
    for n, s in reads["subnets"].items():
        if int(n) in leave_out:
            continue
        views = have.get(int(n), {})
        if set(views) != set(View):
            views = null_results(SubnetId(int(n), int(s["sid"]["reg_block"])), block, "not scored at this block") | views
        full[n] = {v.value: dataclasses.asdict(r) for v, r in views.items()}
    snap = Snap(block, str(reads["block_hash"]), full, dict(reads), extra={"timestamp_ms": int(at.timestamp() * 1000), "first_prices": dict(first or {}),
                                                                              "auto_lock": {str(n): x for n, x in (auto_lock or {}).items()},
                                                                              "owner_cut_setting": {str(n): x for n, x in (cut_setting or {}).items()},
                                                                              "prices": {str(block): {str(n): p for n, p in (idle or {}).items()}}})
    doc = live.doc(snap, scores=scores, withheld={sid.netuid: why for sid, why in withheld.items()})
    return doc if (short := past.short()) is None else doc | {"short_test": short | {"text": past.words(len(doc["subnets"]))}}


# what live.json says about a hold of the scores: `hold` = {"why", "since": {"block", "time"}}. The internal reason stays inside
HOLDS = {"scores": "The scores are paused. They stay as they were at the block of this file.",
         "rules": "The service was updated. The scores stay as they were at the block of this file until every value is worked out again, about 15 minutes after the start."}


def hold_code(kinds: Iterable[str]) -> str:
    """which of HOLDS the page is told of; those of older rules are no stored hold"""
    return min(kinds, default="rules")


def scored(doc: Any) -> bool:
    """is it a live.json that says scores"""
    return isinstance(doc, dict) and doc.get("schema") == SCHEMA and any((x.get("show") or {}).get("v") for x in (doc.get("subnets") or {}).values())


def acts_up_to(r: Result, cut_held: int | None = None) -> int | None:
    """the block up to which trades and locks of the owner side count in Owner cut lock and Core flow of a view; None = it has neither. cut_held: the block of
    the older result its Owner cut lock was taken from"""
    ends = [c.as_of if c.parts.get("acts_wait") else int(c.parts.get("acts_at") or b) for c, b in ((r.cut, cut_held or r.block), (r.core_flow, r.block)) if c.value is not None and c.as_of]
    return min(ends, default=None)


REASONS = ((past.WHY, "not known in a short test"), ("not settled", "a wallet is still being checked"), ("former owner", "the owner changed inside this window"), ("owner key was added", "an owner key was added since the last hourly value"),
           ("wallet list changed", "being worked out again"), ("a trade or lock changed", "a lock changed since the last hourly value"), ("a lock changed", "a lock changed since the last hourly value"), ("not worked out yet", "being worked out"), ("-day window start", "not trading yet"), ("never started", "not trading yet"),
           ("window has no blocks yet", "not trading yet"), ("no new alpha in the window", "no new alpha in this window"),
           ("nothing kept", "under 1% of new alpha is kept as owner cut"),
           ("not read for blocks", "some days of this window are not read yet"),
           ("a cash long is open", "an open long of a kind we do not count yet"), ("do not add up", "the locks of a wallet do not add up"))
NEW = "new subnet"                               # the whole reason of its views is the word "new" (dc_rules.NEW_VIEW_REASON): too short to look for inside other reasons


def public_reason(why: str | None) -> str | None:
    """our own reasons name wallets whose link is not settled, blocks and errors: the public file gets one of a fixed list"""
    return None if why is None else NEW if why == "new" else next((text for part, text in REASONS if part in why), "not available at this block")


def unnamed(members: Iterable[Member]) -> set[str]:
    """wallets whose link is not settled: they are not published"""
    rows = [m for m in members if m.to_block is None]
    return {m.coldkey for m in rows if m.cls is Cls.PENDING} - {m.coldkey for m in rows if m.cls is not Cls.PENDING}


def _check(c: CheckValue, hide: Collection[str]) -> dict[str, Any]:
    rows = [r for r in c.rows if r.get("coldkey") not in hide]
    return {"value": c.value, "grade": c.grade, "why": public_reason(c.why_null), "as_of": c.as_of, "parts": c.parts, "rows": [{k: v for k, v in r.items() if k != "note"} for r in rows]}


def detail_doc(block: int, at: datetime, sid: SubnetId, views: Mapping[View, Result], hide: Collection[str] = (), multisig: Collection[str] = ()) -> dict[str, Any]:
    """views = {}: the subnet's scores are withheld, the old file must not stay. multisig: every known multisig account, those of the rows are named"""
    from .pages.older_rule import of_result
    views = {v: of_result(r) for v, r in views.items()}                       # a held score of the rules before 7.4 has other names for its groups and lines
    shown = {x["coldkey"] for r in views.values() for k in CHECKS for x in getattr(r, k).rows if x.get("coldkey")} - set(hide)
    return {"schema": SCHEMA, "block": block, "time": at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "netuid": sid.netuid, "reg": sid.reg_block,
            "multisig": sorted(shown & set(multisig)), "views": {v.value: {"grade": r.grade, "why": public_reason(r.why_unrated), **{k: _check(getattr(r, k), hide) for k in CHECKS}} for v, r in sorted(views.items())}}


def encode(doc: Mapping[str, Any]) -> bytes:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def content_hash(doc: Mapping[str, Any]) -> str:
    """of what the reader sees: block and time alone are no change, and neither is the length of a bar, whose figure stands in words beside it"""
    return hashlib.sha256(encode({k: re.sub(r' style="[^"]*"', "", v) if k == "html" and v else v for k, v in doc.items() if k not in VOLATILE})).hexdigest()


# ---- where it goes
class Sink(Protocol):
    mode: str

    def put(self, path: str, body: bytes, max_age: int) -> None: ...
    def get(self, path: str) -> bytes | None: ...
    def names(self, prefix: str) -> list[str]: ...
    def delete(self, paths: Sequence[str]) -> None: ...


class FolderSink:
    """dry run: the files the store would get"""
    mode = "dry"

    def __init__(self, folder: str | Path):
        self.folder = Path(folder)

    def put(self, path: str, body: bytes, max_age: int) -> None:
        target = self.folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(body)
        tmp.chmod(0o644)
        os.replace(tmp, target)

    def get(self, path: str) -> bytes | None:
        p = self.folder / path
        return p.read_bytes() if p.exists() else None

    def names(self, prefix: str) -> list[str]:
        """prefix: a folder with its slash"""
        here = self.folder / prefix
        return sorted(f"{prefix}{p.name}" for p in here.iterdir() if p.is_file()) if here.is_dir() else []

    def delete(self, paths: Sequence[str]) -> None:
        for path in paths:
            (self.folder / path).unlink(missing_ok=True)


Http = Callable[[urllib.request.Request], tuple[int, bytes]]


def http(req: urllib.request.Request, timeout: float = 30.0) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - https addresses built below
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:500]


class BlobSink:
    """Vercel Blob, public store. The token is `vercel_blob_rw_<store>_<secret>`; the public address follows from it."""
    mode = "blob"

    def __init__(self, token: str, api: str, call: Http = http):
        parts = token.split("_")
        if len(parts) != 5 or parts[:3] != ["vercel", "blob", "rw"] or not parts[3].isalnum():
            raise PublishError("the Blob token does not have the form vercel_blob_rw_<store>_<secret>")
        self._token, self.api, self.call = remember(token), api.rstrip("/"), call
        self.public = f"https://{parts[3].lower()}.public.blob.vercel-storage.com"

    def put(self, path: str, body: bytes, max_age: int) -> None:
        req = urllib.request.Request(f"{self.api}/?{urllib.parse.urlencode({'pathname': path})}", body, {  # noqa: S310
            "authorization": f"Bearer {self._token}", "x-api-version": API_VERSION, "x-content-type": "application/octet-stream" if path.endswith(".bin") else "application/json", "x-add-random-suffix": "0",
            "x-allow-overwrite": "1", "x-cache-control-max-age": str(max(60, max_age)), "x-vercel-blob-access": "public"}, method="PUT")
        try:
            status, answer = self.call(req)
        except Exception as e:  # noqa: BLE001 - only the kind: the request holds the token
            raise PublishError(f"upload of {path}: {type(e).__name__}") from None
        if status != 200:
            raise PublishError(f"upload of {path}: HTTP {status} {clean(answer.decode(errors='replace'))[:200]}")

    def get(self, path: str) -> bytes | None:
        """past the cache: the query makes it another cache entry"""
        stamp = urllib.parse.urlencode({"check": datetime.now(UTC).strftime("%H%M%S%f")})
        try:
            call = partial(http, timeout=READ_S) if self.call is http and path == PRICES else self.call
            status, body = call(urllib.request.Request(f"{self.public}/{urllib.parse.quote(path)}?{stamp}"))  # noqa: S310
        except Exception:  # noqa: BLE001 - not readable is an answer: check() says so
            return None
        return body if status == 200 else None

    def _ask(self, what: str, method: str, path: str, body: bytes | None = None) -> bytes:
        head = {"authorization": f"Bearer {self._token}", "x-api-version": API_VERSION} | ({"content-type": "application/json"} if body else {})
        try:
            status, answer = self.call(urllib.request.Request(self.api + path, body, head, method=method))  # noqa: S310
        except Exception as e:  # noqa: BLE001 - only the kind: the request holds the token
            raise PublishError(f"{what}: {type(e).__name__}") from None
        if status != 200:
            raise PublishError(f"{what}: HTTP {status} {clean(answer.decode(errors='replace'))[:200]}")
        return answer

    def names(self, prefix: str) -> list[str]:
        out, cursor = list[str](), None
        while True:
            q = {"prefix": prefix, "limit": "1000"} | ({"cursor": cursor} if cursor else {})
            try:
                x = json.loads(self._ask("list of the files", "GET", f"?{urllib.parse.urlencode(q)}"))
                out += [b["pathname"] for b in x["blobs"]]
                cursor = x["cursor"] if x.get("hasMore") else None
            except (ValueError, KeyError, TypeError) as e:
                raise PublishError(f"list of the files: {type(e).__name__}") from None
            if not cursor:
                return out

    def delete(self, paths: Sequence[str]) -> None:
        """free, but each file counts for the store's limit per second"""
        for i in range(0, len(paths), 50):
            self._ask("deleting old files", "POST", "/delete", json.dumps({"urls": list(paths[i:i + 50])}).encode())


def browser_view(address: str) -> str:
    """what a page on another domain may do with the file. The page tells the age of the data by the store's Date header; without it, by the visitor's clock."""
    try:
        with urllib.request.urlopen(urllib.request.Request(address, headers={"Origin": "https://example.org"}), timeout=30) as r:  # noqa: S310 - our own public file
            allow, shown = r.headers.get("Access-Control-Allow-Origin"), r.headers.get("Access-Control-Expose-Headers") or ""
    except Exception as e:  # noqa: BLE001
        return f"could not be asked: {type(e).__name__}"
    dates = "readable" if "date" in shown.lower() or shown.strip() == "*" else "NOT readable: the page uses the visitor's clock"
    return f"other domains allowed: {allow or 'NO: the page cannot read this file'}; Date header {dates}"


# ---- how often
def month_left(now: datetime) -> float:
    """seconds to the end of the calendar month (UTC), the month the uploads are counted in"""
    first = (now.replace(day=1, hour=0, minute=0, second=0, microsecond=0) + timedelta(days=32)).replace(day=1)
    return (first - now).total_seconds()


def file_interval(left: float, files: int, rest_s: float, fast_s: int, live_s: int, price_s: int | None = None, slow_s: int = SLOW_S) -> int | None:
    """seconds between two uploads of a subnet file: fast_s, as long as every file every slow_s would still fit into the rest of the month, with two rounds to spare;
    None = no more. live.json and prices.json come first"""
    live = rest_s / live_s + (rest_s / price_s if price_s else 0)
    if left <= live + files:
        return None
    return fast_s if left > live + files * (rest_s / slow_s + 2) else max(fast_s, slow_s)


# ---- the publisher
class Pointer(NamedTuple):
    v: str                                    # the beginning of the content hash of the file that is online
    block: int                                # the last block it was worked out for: it is right for that block


class Log(Protocol):
    def last_published(self, mode: str) -> dict[str, tuple[str, float, int]]: ...
    def log_publish(self, path: str, sha256: str, size: int, block: int, mode: str) -> None: ...


@dataclass
class Report:
    sent: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    waiting: int = 0                          # changed files that may not be sent yet


@dataclass
class Publisher:
    sink: Sink
    history: Log
    live_min_s: int = 60
    detail_min_s: int = 3600
    puts_left: Callable[[], int] = lambda: 10**9        # uploads left this month; subnet files stop first
    month_s: Callable[[], float] = lambda: month_left(datetime.now(UTC))
    price_s: int | None = None                          # prices.json so often, sent by price_step.py; None = there is no such file
    clock: Callable[[], float] = time.monotonic
    alive: Callable[[], object] = lambda: None
    late: Callable[[], bool] = lambda: False            # no time left: an upload that has not begun is not begun
    _files: dict[int, Pointer] | None = None
    _live: list[tuple[str, float]] = field(default_factory=list)           # (content hash, when) of the last files sent as live.json

    def publish(self, live: Mapping[str, Any], details: Mapping[int, Mapping[str, Any]]) -> Report:
        """raises nothing: what failed is in the report and is due again in the next cycle"""
        out = Report()
        self._send({LIVE: live}, self.live_min_s - UNEVEN_S, out, refresh=REFRESH_S)
        return self.publish_files(details, out) if details else out

    def publish_live(self, live: Mapping[str, Any]) -> Report:
        """live.json of a set (file_sets.py): the sets have the pace, so it goes up with every one of them, however old the file before is and also when it says the same"""
        out = Report()
        self._send({LIVE: live}, 0, out, refresh=float("-inf"))
        return out

    def publish_prices(self, doc: Mapping[str, Any], every: int) -> Report:
        out = Report()
        self._send({PRICES: doc}, every, out, refresh=REFRESH_S)
        return out

    def publish_files(self, files: Mapping[int, Mapping[str, Any]], out: Report | None = None, now: bool = False) -> Report:
        """sn/<netuid>.json: those with new content, when it is time for them. now: the owner side acted, so they need not wait for their turn"""
        out, have = out or Report(), self.pointers()
        every = self.every() if now else self.every(len(files))
        if now and every is not None:
            every = self.live_min_s
        if every is None:
            out.waiting += len(files)
            return out
        fine = self._send({f"sn/{n}.json": doc for n, doc in sorted(files.items())}, every, out)
        for n, doc in files.items():
            if sha := fine.get(f"sn/{n}.json"):
                have[n] = Pointer(sha[:12], doc["block"])
        return out

    def every(self, files: int | None = None, fast_s: int | None = None, slow_s: int = SLOW_S) -> int | None:
        return file_interval(self.puts_left(), files or len(self.pointers()), self.month_s(), fast_s or self.detail_min_s, self.live_min_s, self.price_s, slow_s)

    def put_packs(self, bodies: Mapping[str, bytes], block: int) -> dict[str, str | None]:
        """packs.py: files under names that are never used again. {path: None or why it failed}; counted for the month under one name per place, not one per file"""
        out = self._put(bodies, PACK_AGE_S)
        for path, why in out.items():
            if why is None:
                top, _, name = path.partition("/")
                self.history.log_publish(f"trail/{name.partition('-')[0]}.json" if top == "trail" else f"{top}/pack-{name.partition('-')[2] or 'lines.json'}", hashlib.sha256(bodies[path]).hexdigest(), len(bodies[path]), block, self.sink.mode)
        return out

    def put_named(self, bodies: Mapping[str, bytes], log_as: str, block: int) -> dict[str, str | None]:
        """files whose name is their content (trail_files.py), counted for the month under one name"""
        out = self._put(bodies, PACK_AGE_S)
        for path, why in out.items():
            if why is None:
                self.history.log_publish(log_as, hashlib.sha256(bodies[path]).hexdigest(), len(bodies[path]), block, self.sink.mode)
        return out

    def pointers(self) -> dict[int, Pointer]:
        """netuid -> what is online; after a start from the log, with the block of the upload"""
        if self._files is None:
            off = content_hash(OFF)
            self._files = {int(m[1]): Pointer(sha[:12], block) for path, (sha, _age, block) in self.history.last_published(self.sink.mode).items()
                           if (m := re.fullmatch(r"sn/(\d+)\.json", path)) and sha != off}
        return self._files

    def _send(self, docs: Mapping[str, Mapping[str, Any]], min_s: int, out: Report, refresh: float = float("inf")) -> dict[str, str]:
        """{path: content hash} of the files that are online with this content now"""
        before, fine, todo = self.history.last_published(self.sink.mode), dict[str, str](), dict[str, tuple[str, bytes, int]]()
        for path, doc in docs.items():
            sha, (old, age, old_block) = content_hash(doc), before.get(path, ("", float("inf"), 0))
            if doc["block"] < old_block:
                out.failed[path] = f"block {doc['block']} is older than the published {old_block}"
            elif sha == old and age < refresh:
                fine[path] = sha
            elif age < min_s - 5:                       # a cycle may start a few seconds early
                out.waiting += 1
            else:
                body = encode(doc if path in (LIVE, PRICES) else {**doc, "v": sha[:12]})         # the page asks for a file by this name: an older copy shows itself
                if (safe := clean(body.decode(), addresses=False)) != body.decode():        # never expected: the texts are cleaned where they are made
                    log.error("%s held a node address or a key: hidden before the upload", path)
                    body = safe.encode()
                    sha = content_hash(shown := json.loads(body))
                    if path not in (LIVE, PRICES):
                        body = encode({**shown, "v": sha[:12]})       # named by what is online, as live.json names it
                todo[path] = sha, body, doc["block"]
        for path, why in self._put({p: b for p, (_s, b, _n) in todo.items()}).items():
            sha, body, block = todo[path]
            if why is not None:
                out.failed[path] = why
                continue
            self.history.log_publish(path, sha, len(body), block, self.sink.mode)
            if path == LIVE:
                self._live = [*self._live[-19:], (sha, self.clock())]
            fine[path] = sha
            out.sent.append(path)
        return fine

    def _put(self, bodies: Mapping[str, bytes], max_age: int = 60) -> dict[str, str | None]:
        """uploads side by side: {path: None or why it failed}. The log is written by the caller, in one thread"""
        def one(path: str) -> str | None:
            if self.late():
                return "no time left for it"
            try:
                self.sink.put(path, bodies[path], max_age)
            except (PublishError, OSError) as e:
                return clean(str(e))
            return None
        if len(bodies) < 2:
            return {p: one(p) for p in bodies}
        with ThreadPoolExecutor(SIDE_BY_SIDE, "upload") as pool:
            out = dict[str, str | None]()
            for p, why in zip(bodies, pool.map(one, bodies), strict=True):
                out[p] = why
                self.alive()                                            # many files at a store that hardly answers take long: that is no program that hangs (hung.py)
            return out

    def last_scores(self) -> dict[str, Any] | None:
        """the live.json that is online now, when it is the last one we sent and says scores. Raises ValueError when the store gives no clear answer"""
        block = self.history.last_published(self.sink.mode).get(LIVE, ("", 0.0, 0))[2]
        if not block:                                   # none yet, or switched off
            return None
        doc = json.loads(self.sink.get(LIVE) or b"")
        if not isinstance(doc, dict) or not isinstance(doc.get("block"), int) or 0 < doc["block"] < block:          # a newer one: an upload that was reported as failed and arrived all the same
            raise ValueError("an older file than the one that went up last")
        return doc if scored(doc) else None

    def off(self) -> list[str]:
        """the page goes back to its built-in numbers: every file we ever put there is overwritten"""
        paths = [LIVE, *sorted(p for p in self.history.last_published(self.sink.mode) if p != LIVE and "/pack-" not in p and not p.startswith("trail/"))]
        body = encode(OFF)
        failed = self._put(dict.fromkeys(paths, body))
        for path in paths:
            if failed[path] is None:
                self.history.log_publish(path, content_hash(OFF), len(body), 0, self.sink.mode)
        self._files = {}
        if bad := {p: w for p, w in failed.items() if w is not None}:
            raise PublishError(f"{len(bad)} of {len(paths)} files are still public, run it again: {next(iter(bad.items()))}")
        return paths

    def back(self) -> list[str]:
        """after off(): the files that somebody has put back since"""
        return [p for p in (LIVE, PRICES) if (body := self.sink.get(p)) is not None and body != encode(OFF)]

    def check(self) -> str | None:
        """reads the public live.json back: None when it is the last one we sent, or one before it that was replaced just now. Nothing waits here: a store that
        stays behind is found by the check after a later upload"""
        if not self._live:
            return None
        body, now = self.sink.get(LIVE), self.clock()
        begun = now - self._live[0][1] < OLD_S                          # the file may not be there yet, or be the one from before our start
        if body is None:
            return None if begun else "live.json cannot be read back"
        try:
            sha = content_hash(json.loads(body))
        except (ValueError, AttributeError):
            return "the public live.json is damaged"
        i = next((i for i in range(len(self._live) - 1, -1, -1) if self._live[i][0] == sha), None)
        if i is None:
            return None if begun else "the public live.json is not a file we sent"
        if i == len(self._live) - 1 or (old := now - self._live[i + 1][1]) < OLD_S:
            return None
        return f"the public live.json is one that was replaced {old / 60:.0f} minutes ago"


def read_back(sink: Sink, path: str, body: bytes, wait: Callable[[float], None] = time.sleep) -> bool:
    """is this file what the public address gives, at the latest after OLD_S"""
    for _ in range(OLD_S // 5):
        if sink.get(path) == body:
            return True
        wait(5)
    return sink.get(path) == body
