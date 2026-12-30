"""Exact chain reads for one score block (snapshot and live use this one reader). No database.

Everything of one call is pinned to ONE block hash. `connect` is injected: a function without arguments that returns a connected
SubstrateInterface-like object (`rpc_request`, `query_map`, `query`, `runtime_call`, `close`); nodes.connector makes one.

Rules: a value that cannot be read is None and its reason is in `missing`. Every storage batch also reads System.Number and is refused
when it is not the pinned block (a node without that state answers "null" for everything). An error, an empty answer, or a zero on a value
that cannot be zero is read once more on a fresh connection, then it is missing.

The holders near 10% of circulating are found and proven complete in holders.py."""
from __future__ import annotations

import argparse
import dataclasses
import functools
import hashlib
import importlib
import json
import logging
import os
import sys
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

import xxhash

from . import past
from .redact import clean
from .model import BLOCKS_PER_DAY, LENT_CASH, LockPoint, PoolPoint, SubnetId, WalletPoint, repay_alpha

if TYPE_CHECKING:
    from .locks import Locks

log = logging.getLogger("dtao.reads")
KEYS_PER_BATCH = 900         # keys of one state_queryStorageAt: a node since 604 refuses more than 1,000
ZERO32 = bytes(32)
REG_UNREAD = 0               # SubnetId.reg_block of a subnet whose registration block could not be read


class ReadError(RuntimeError):
    """A value that could not be read. The text is the reason shown in `missing`."""


class Lost(ReadError):
    """a value of all subnets at once cannot be read: the chain names or shapes it in another way, or it is empty everywhere. Never "0", and no single subnet's fault: the whole read fails"""


REFUSED: dict[str, tuple[int, str]] = {}       # pallet.item or api:Api.method -> (from this block on, why): the chain has it in another form than this release knows (chain_form.py)
GUARD_FROM = [2**63]                           # from this block on (the present chain version) a value that is always there may not be empty everywhere
EMPTY: dict[str, int] = {}                     # pallet.item -> block at which it was empty for all; out again when it is there again
# maps of which many subnets or hotkeys always have a value: in every call of a day with LEAST keys or more a third of them at least (counted on 28 Dec 2026)
ALWAYS = frozenset({"AlphaAssets.AlphaBurned", *(f"SubtensorModule.{i}" for i in (
    "NetworksAdded", "NetworkRegisteredAt", "SubnetOwner", "SubnetOwnerHotkey", "FirstEmissionBlockNumber", "SubnetTAO", "SubnetAlphaIn", "SubnetAlphaOut", "SubnetProtocolAlpha", "Owner",
    "TotalHotkeyAlpha", "Keys", "LastMechansimStepBlock", "SubnetEmissionWeights", "SubnetAlphaOutEmission", "SubnetTaoInEmission", "SubnetProtocolFlow", "SubnetIdentitiesV3"))})
LEAST = 50                                     # keys of one map in one call, from which on "all empty" is no accident


def refused(name: str, block: int) -> None:
    if (x := REFUSED.get(name)) is not None and block >= x[0]:
        raise Lost(x[1])


# ---- keys and values -------------------------------------------------------------------------------------------------------------------
@functools.lru_cache(maxsize=1024)
def prefix(pallet: str, item: str) -> str:
    def t128(s: str) -> str:
        return b"".join(xxhash.xxh64(s.encode(), seed=i).intdigest().to_bytes(8, "little") for i in (0, 1)).hex()
    head = "0x" + t128(pallet) + t128(item)
    _NAMES[head] = f"{pallet}.{item}"
    return head


_NAMES: dict[str, str] = {}                    # prefix -> pallet.item, of every one that was asked for


def key_netuid(pallet: str, item: str, netuid: int, hasher: str = "identity") -> str:
    raw = netuid.to_bytes(2, "little")
    head = {"identity": b"", "twox64": xxhash.xxh64(raw, seed=0).intdigest().to_bytes(8, "little"), "blake2": hashlib.blake2b(raw, digest_size=16).digest()}[hasher]
    return prefix(pallet, item) + (head + raw).hex()


def key_account(item: str, address: str) -> str:
    """key head of a SubtensorModule map keyed by an account (Blake2_128Concat)"""
    from scalecodec.utils.ss58 import ss58_decode
    raw = bytes.fromhex(ss58_decode(address))
    return prefix("SubtensorModule", item) + (hashlib.blake2b(raw, digest_size=16).digest() + raw).hex()


NUMBER_KEY = prefix("System", "Number")


def uint(raw: bytes | None, size: int, what: str) -> int:
    if raw is None:
        raise ReadError(f"{what}: absent at the block")
    if len(raw) != size:
        raise ReadError(f"{what}: {len(raw)} bytes, expected {size}")
    return int.from_bytes(raw, "little")


def ss58(raw: bytes) -> str:
    from scalecodec.utils.ss58 import ss58_encode
    return ss58_encode("0x" + raw.hex(), 42)


def account(x: Any) -> str:
    """ss58 of an account in any form the decoder returns (ss58, 0x-hex, bytes, tuple of ints, one-element tuple)."""
    x = plain(x)
    while isinstance(x, (list, tuple)) and len(x) == 1:
        x = x[0]
    if isinstance(x, str) and not x.startswith("0x"):
        if 46 <= len(x) <= 49:
            return x
    elif isinstance(x, str) and len(x) == 66:
        return ss58(bytes.fromhex(x[2:]))
    elif isinstance(x, (bytes, list, tuple)) and len(x) == 32:
        return ss58(bytes(x))
    raise ReadError(f"not an account: {str(x)[:80]}")


def plain(x: Any) -> Any:
    return getattr(x, "value", x)


def integer(x: Any, what: str) -> int:
    x = plain(x)
    while isinstance(x, (list, tuple)) and len(x) == 1:
        x = plain(x[0])
    if isinstance(x, bool) or not isinstance(x, int) or x < 0:
        raise ReadError(f"{what}: {str(x)[:60]!r} is not a whole number")
    return x


def lock_now(mass: int, perpetual: bool, blocks: int, tau: int) -> int:
    """RULES 4.1 through rules/dc_rules.py (the one place of the formula)."""
    return int(rules().lock_now(mass, perpetual, blocks, tau))


@functools.lru_cache(maxsize=1)
def rules() -> Any:
    root = os.environ.get("DTAO_RULES_DIR") or str(Path(__file__).resolve().parents[2] / "rules")
    if root not in sys.path:
        sys.path.insert(0, root)
    return importlib.import_module("dc_rules")


# ---- connection -----------------------------------------------------------------------------------------------------------------------
class Link:
    """One connection with one retry on a fresh one. Counts every JSON-RPC request in `calls` and its time in `seconds`.
    each() works on several connections at once (`workers`); they stay open for the next call."""

    def __init__(self, connect: Callable[[], Any], workers: int = 1):
        self._connect, self._sub, self.workers = connect, None, workers
        self.calls: Counter[str] = Counter()
        self.seconds: Counter[str] = Counter()
        self._pool: ThreadPoolExecutor | None = None
        self._mine, self._others = threading.local(), list[Link]()
        self._second: Link | None = None
        self.no_hash_list = False                       # it does not answer chain_getBlockHash for a list
        self.no_price_list = 0                          # newest block whose runtime was seen without the all-subnets price call

    def sub(self) -> Any:
        if self._sub is None:
            t0 = time.monotonic()
            sub = self._connect()
            self.seconds["connect"] += time.monotonic() - t0
            inner = sub.rpc_request

            def counted(method, params, *a, **k):
                self.calls[str(method)] += 1
                t = time.monotonic()
                try:
                    return inner(method, params, *a, **k)
                finally:
                    self.seconds[str(method)] += time.monotonic() - t
            sub.rpc_request = counted
            self._sub = sub
        return self._sub

    def each(self, fn: Callable[[Link, Any], Any], items: Iterable[Any]) -> list[Any]:
        """[fn(link, item)] in order, one connection per thread"""
        items = list(items)
        if self.workers <= 1 or len(items) <= 1:
            return [fn(self, x) for x in items]
        if self._pool is None:
            self._pool = ThreadPoolExecutor(self.workers, "reads")

        def on_own_link(x: Any) -> Any:
            if not hasattr(self._mine, "link"):
                self._mine.link = Link(self._connect)
                self._others.append(self._mine.link)
            return fn(self._mine.link, x)
        return list(self._pool.map(on_own_link, items))

    def second(self) -> Link:
        """another connection for the second read of a zero; it stays open (a new one costs a runtime start)"""
        if self._second is None:
            self._second = Link(self._connect)
        return self._second

    def used(self) -> tuple[Counter[str], Counter[str]]:
        """(calls, seconds) of all its connections so far"""
        calls, seconds = Counter(self.calls), Counter(self.seconds)
        for x in [*self._others, *([self._second] if self._second else [])]:
            c, t = x.used()
            calls.update(c)
            seconds.update(t)
        return calls, seconds

    def close(self) -> None:
        if self._sub is not None:
            try:
                self._sub.close()
            except Exception:  # noqa: BLE001, S110 - best effort
                pass
            self._sub = None

    def do(self, what: str, fn: Callable[[Any], Any], bad: Callable[[Any], str | None] = lambda _v: None) -> Any:
        """fn(connection); an exception or a value that `bad` names is tried once more on a fresh connection."""
        why = ""
        for _attempt in (1, 2):
            try:
                value = fn(self.sub())
                why = bad(value) or ""
                if not why:
                    return value
            except Exception as e:  # noqa: BLE001 - every failure becomes a reason
                why = f"{type(e).__name__}: {clean(str(e))[:160]}"
            self.close()
        raise ReadError(f"{what}: {why}")

    def rpc(self, what: str, method: str, params: list, bad: Callable[[Any], str | None] = lambda _v: None) -> Any:
        def call(sub):
            r = sub.rpc_request(method, params)
            if not isinstance(r, dict) or r.get("error") is not None or "result" not in r:
                raise ReadError(clean(str(r.get("error") if isinstance(r, dict) else r))[:160])
            return r["result"]
        return self.do(what, call, bad)


@dataclass(frozen=True)
class Pin:
    block: int
    hash: str


class PinnedReader:
    """Raw reads at one block hash."""

    def __init__(self, link: Link, pin: Pin):
        self.link, self.pin = link, pin

    def storage(self, keys: list[str], cannot_be_zero: frozenset[str] = frozenset(), again: bool = False) -> dict[str, bytes | None]:
        """{key: bytes, or None when the key is absent in a state that provably exists}. again: only what was empty in a read before is asked for, so all of it may be empty"""
        for name in {_NAMES.get(k[:66], "") for k in keys} if REFUSED else ():
            refused(name, self.pin.block)
        out: dict[str, bytes | None] = {}
        for i in range(0, len(keys), KEYS_PER_BATCH - 1):
            part = [*keys[i:i + KEYS_PER_BATCH - 1], NUMBER_KEY]
            need = [k for k in part if k in cannot_be_zero]
            try:
                got = self._batch(part, need)
            except ReadError:
                if not need:
                    raise
                got = self._batch(part, [])        # read twice and still zero: the caller names each zero as missing
            out.update(got)
        out.pop(NUMBER_KEY, None)
        if not again and self.pin.block >= GUARD_FROM[0]:
            self._guard(out)
        return out

    def _guard(self, got: Mapping[str, bytes | None]) -> None:
        """a map that always has values, and now has none for anybody: the chain keeps it under another name, or this node lost it"""
        asked, full = Counter[str](), set[str]()
        for k, v in got.items():
            asked[head := k[:66]] += 1
            if v and any(v):
                full.add(head)
        for head, n in asked.items():
            name = _NAMES.get(head, "")
            if head in full:
                EMPTY.pop(name, None)
            elif n >= LEAST and name in ALWAYS:
                EMPTY.setdefault(name, self.pin.block)
                raise Lost(f"{name} is empty for all {n} at block {self.pin.block}")

    def _batch(self, part: list[str], need: list[str]) -> dict[str, bytes | None]:
        def parse(result) -> dict[str, bytes | None]:
            if not result or len(result) != 1:
                raise ReadError("empty answer")
            if result[0].get("block") not in (None, self.pin.hash):
                raise ReadError("answer is for another block hash")
            got = {k: None if v is None else bytes.fromhex(v[2:]) for k, v in result[0]["changes"]}
            if uint(got.get(NUMBER_KEY), 4, "System.Number") != self.pin.block:
                raise ReadError("state is not the pinned block")
            if missing := [k for k in part if k not in got]:
                raise ReadError(f"{len(missing)} keys not answered")
            return got

        def bad(result) -> str | None:
            got = parse(result)
            zero = [k for k in need if not (got[k] or b"").strip(b"\0")]
            return f"{len(zero)} values are zero that cannot be zero" if zero else None
        return parse(self.link.rpc(f"storage at {self.pin.block}", "state_queryStorageAt", [part, self.pin.hash], bad))

    def keys(self, pallet: str, item: str, page: int = 1000) -> list[str]:
        out: list[str] = []
        refused(f"{pallet}.{item}", self.pin.block)
        head, start = prefix(pallet, item), None
        while True:
            got = self.link.rpc(f"keys of {pallet}.{item}", "state_getKeysPaged", [head, page, start, self.pin.hash],
                                lambda r: None if isinstance(r, list) else "not a list")
            out += got
            if len(got) < page:
                return out
            if got[-1] == start:
                raise ReadError(f"keys of {pallet}.{item}: paging does not advance")
            start = got[-1]

    def map(self, pallet: str, item: str) -> list[tuple[Any, Any]]:
        """Decoded map. The library turns an RPC error into an empty page, so the key count is checked against our own paging."""
        n = len(self.keys(pallet, item))
        if n == 0:
            return []
        return self.link.do(f"{pallet}.{item}",
                            lambda s: [(plain(k), plain(v)) for k, v in s.query_map(pallet, item, block_hash=self.pin.hash, page_size=KEYS_PER_BATCH)],
                            lambda rows: None if len(rows) == n else f"{len(rows)} rows for {n} keys")

    def raw_api(self, method: str, args: bytes = b"") -> bytes:
        """a runtime call without the library's decoding: no metadata of an old runtime has to be loaded"""
        refused("api:" + method.replace("_", ".", 1), self.pin.block)
        return bytes.fromhex(self.link.rpc(method, "state_call", [method, "0x" + args.hex(), self.pin.hash],
                                           lambda v: None if isinstance(v, str) and len(v) > 2 else "empty answer")[2:])

    def api(self, api: str, method: str, params: list, bad: Callable[[Any], str | None] = lambda _v: None) -> Any:
        refused(f"api:{api}.{method}", self.pin.block)
        return self.link.do(f"{api}.{method}", lambda s: plain(s.runtime_call(api, method, params, block_hash=self.pin.hash)), bad)


def pin(link: Link, block: int | str) -> Pin:
    """'finalized' or a block number -> number + hash, checked against the header and the finalized head."""
    head_hash = link.rpc("finalized head", "chain_getFinalizedHead", [], _hash_problem)
    head = int(link.rpc("finalized header", "chain_getHeader", [head_hash], _header_problem)["number"], 16)
    if block == "finalized":
        return Pin(head, head_hash)
    number = int(block)
    if number > head:
        raise ReadError(f"block {number} is not finalized (head {head})")
    h = link.rpc(f"hash of {number}", "chain_getBlockHash", [number], _hash_problem)
    if int(link.rpc(f"header of {number}", "chain_getHeader", [h], _header_problem)["number"], 16) != number:
        raise ReadError(f"hash and header of block {number} do not agree")
    return Pin(number, h)


def pin_older(link: Link, block: int) -> Pin:
    """A block below one that is already pinned (so it is final): one call; every storage batch proves the number again."""
    return Pin(block, link.rpc(f"hash of {block}", "chain_getBlockHash", [block], _hash_problem))


def hashes(link: Link, blocks: Sequence[int]) -> dict[int, str]:
    """the hashes of many final blocks with one call; {} when the node does not know the call with a list, then each is asked for by itself. A hash of another
    block cannot pass: every storage batch proves the number"""
    if len(blocks) < 2 or link.no_hash_list:
        return {}
    try:
        got = link.rpc(f"hashes of {len(blocks)} blocks", "chain_getBlockHash", [list(blocks)],
                       lambda v: None if isinstance(v, list) and len(v) == len(blocks) and not any(map(_hash_problem, v)) else "no list of hashes")
    except ReadError:
        link.no_hash_list = True
        return {}
    return dict(zip(blocks, got, strict=True))


def _hash_problem(h: Any) -> str | None:
    return None if isinstance(h, str) and len(h) == 66 and h.strip("0x") else "empty hash"


def _header_problem(h: Any) -> str | None:
    return None if isinstance(h, dict) and h.get("number") else "empty header"


# ---- subnets and pools ---------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Subnet:
    sid: SubnetId
    owner_coldkey: str | None
    owner_hotkey: str | None
    activation: int | None                          # FirstEmissionBlockNumber; None = trading never started
    hotkey_coldkey: str | None = None               # the coldkey that owns the owner hotkey


@dataclass
class State:
    block: int
    block_hash: str
    subnets: dict[int, Subnet] = field(default_factory=dict)
    pools: dict[int, PoolPoint | None] = field(default_factory=dict)
    starts: dict[int, dict[int, int | None]] = field(default_factory=dict)              # days -> netuid -> start block
    pool_starts: dict[int, dict[int, PoolPoint | None]] = field(default_factory=dict)   # days -> netuid -> pool at that block
    wallets: dict[tuple[int, str], WalletPoint | None] = field(default_factory=dict)
    locks_on_owner: dict[int, list[LockPoint] | None] = field(default_factory=dict)
    near: dict[int, list[str] | None] = field(default_factory=dict)                     # coldkeys >= 8% of circulating; None = not proven
    near_proof: dict[int, dict[str, Any]] = field(default_factory=dict)
    missing: dict[str, str] = field(default_factory=dict)
    calls: dict[str, int] = field(default_factory=dict)
    idle_prices: dict[int, int] = field(default_factory=dict)      # netuid -> rao per alpha where there is no PoolPoint; use it only when trading() is "not_started". Not stored
    idle_starts: dict[int, dict[int, int]] = field(default_factory=dict)               # days -> netuid -> the same at block - days, or at the registration when that is later. Not stored
    auto_lock: dict[int, bool | None] = field(default_factory=dict)                     # is new owner cut locked by itself; None = not read. Shown only, not stored


def read_auto_lock(r: PinnedReader, netuids: Iterable[int], missing: dict[str, str]) -> dict[int, bool | None]:
    """OwnerCutAutoLockEnabled. An absent key is the runtime's default, false (its metadata at 9,781,409), said by two connections. No event tells every switch"""
    from .uids import twice
    keys = {n: key_netuid("SubtensorModule", "OwnerCutAutoLockEnabled", n) for n in netuids if n}
    try:
        got = twice(r, list(keys.values())) if keys else {}
    except ReadError as e:
        missing["auto_lock"] = str(e)
        return dict.fromkeys(keys)
    return {n: any(got[k] or b"") for n, k in keys.items()}


def read_subnets(r: PinnedReader, missing: dict[str, str]) -> dict[int, Subnet]:
    netuids = sorted({int.from_bytes(bytes.fromhex(k)[-2:], "little") for k in (x[2:] for x in r.keys("SubtensorModule", "NetworksAdded"))})
    if len(netuids) < 2:
        raise ReadError(f"NetworksAdded names {len(netuids)} subnets")
    items = ("NetworksAdded", "NetworkRegisteredAt", "SubnetOwner", "SubnetOwnerHotkey", "FirstEmissionBlockNumber")
    k = {(i, n): key_netuid("SubtensorModule", i, n) for i in items for n in netuids if n}
    got = r.storage(list(k.values()), frozenset(v for (i, _n), v in k.items() if i in items[1:4]))
    out = {}
    for n in netuids:
        if n == 0 or got[k["NetworksAdded", n]] != b"\1":
            continue
        try:
            reg = uint(got[k["NetworkRegisteredAt", n]], 8, "NetworkRegisteredAt")
            if not 0 < reg <= r.pin.block:
                raise ReadError(f"NetworkRegisteredAt is {reg}")
            first = got[k["FirstEmissionBlockNumber", n]]
            act = None if first is None else uint(first, 8, "FirstEmissionBlockNumber")
        except ReadError as e:                          # it exists: it stays in the results, every value null with this reason
            missing[f"subnet:{n}"] = str(e)
            out[n] = Subnet(SubnetId(n, REG_UNREAD), None, None, None)
            continue
        own = {}
        for i in ("SubnetOwner", "SubnetOwnerHotkey"):
            raw = got[k[i, n]]
            own[i] = ss58(raw) if raw and len(raw) == 32 and raw != ZERO32 else None
            if own[i] is None:
                missing[f"{i}:{n}"] = f"{i} is empty at {r.pin.block}"
        out[n] = Subnet(SubnetId(n, reg), own["SubnetOwner"], own["SubnetOwnerHotkey"], act if act and act <= r.pin.block else None)
    owners = {s.owner_hotkey: key_account("Owner", s.owner_hotkey) for s in out.values() if s.owner_hotkey}
    got = r.storage(list(owners.values()), frozenset(owners.values()))
    for n, s in out.items():
        raw = got[owners[s.owner_hotkey]] if s.owner_hotkey else None
        if raw and len(raw) == 32 and raw != ZERO32:
            out[n] = dataclasses.replace(s, hotkey_coldkey=ss58(raw))
        elif s.owner_hotkey:
            missing[f"owner_hotkey_coldkey:{n}"] = f"Owner of {s.owner_hotkey} is empty at {r.pin.block}"
    return out


POOL = {"tao_in": ("SubtensorModule", "SubnetTAO", "identity"), "alpha_in": ("SubtensorModule", "SubnetAlphaIn", "identity"),
        "alpha_out": ("SubtensorModule", "SubnetAlphaOut", "identity"), "alpha_burned": ("AlphaAssets", "AlphaBurned", "twox64"),
        "protocol_alpha": ("SubtensorModule", "SubnetProtocolAlpha", "identity")}
MAY_BE_ZERO = ("alpha_burned", "protocol_alpha")


def read_pools(r: PinnedReader, sids: Iterable[SubnetId], missing: dict[str, str], tag: str = "pool", old: bool = False,
               idle: dict[int, int] | None = None, also: Iterable[int] = ()) -> dict[int, PoolPoint | None]:
    """Exact pools at the pinned block. Burned alpha and protocol alpha may be 0 or absent, but only when a second read on a
    second connection says the same; every other item cannot be zero. old: a block of an older runtime. idle gets the price of a pool without
    alpha outside (before trading): the chain has a price then, but there is no PoolPoint. also: more subnets whose price goes there, when the answer has it."""
    sids = list(sids)
    k = {(f, s.netuid): key_netuid(p, i, s.netuid, h) for f, (p, i, h) in POOL.items() for s in sids}
    try:
        got = r.storage(list(k.values()), frozenset(v for (f, _n), v in k.items() if f not in MAY_BE_ZERO))
        if zero := [v for (f, _n), v in k.items() if f in MAY_BE_ZERO and not (got[v] or b"").strip(b"\0")]:
            got |= PinnedReader(r.link.second(), r.pin).storage(zero, again=True)
        prices = read_old_prices(r, [s.netuid for s in sids]) if old else _prices_now(r, {s.netuid: (got[k["tao_in", s.netuid]], got[k["alpha_in", s.netuid]]) for s in sids})
    except ReadError as e:
        missing.update({f"{tag}:{s.netuid}": str(e) for s in sids})
        return {s.netuid: None for s in sids}
    if idle is not None:
        idle.update({n: prices[n] for n in also if prices.get(n)})
    out: dict[int, PoolPoint | None] = {}
    for s in sids:
        n = s.netuid
        try:
            v = {f: uint(got[k[f, n]], 8, i) for f, (_p, i, _h) in POOL.items() if f not in MAY_BE_ZERO}
            v |= {f: 0 if (x := got[k[f, n]]) is None else uint(x, 8, POOL[f][1]) for f in MAY_BE_ZERO}
            if zero := [f for f in ("tao_in", "alpha_in", "alpha_out") if v[f] == 0] + ([] if prices.get(n) else ["price"]):
                raise ReadError(f"{', '.join(zero)} is zero or absent at {r.pin.block}")
            out[n] = PoolPoint(sid=s, block=r.pin.block, price_rao=prices[n], **v)
        except ReadError as e:
            out[n], missing[f"{tag}:{n}"] = None, str(e)
            if idle is not None and prices.get(n):
                idle[n] = prices[n]
    return out


def _prices_now(r: PinnedReader, pools: Mapping[int, tuple[bytes | None, bytes | None]]) -> dict[int, int]:
    """the chain's own answer; when it cannot be had, or has another form, TAO in the pool over alpha in the pool: on all 139 pools of 28 Dec 2026 the same but for 0.00014% at most"""
    try:
        got = read_prices(r, [*pools])
        if len(pools) > 1:
            FROM_POOL.clear()
        return got
    except (ReadError, KeyError, TypeError, ValueError) as e:
        why = clean(f"{type(e).__name__}: {e}")[:200]
        (log.debug if FROM_POOL else log.warning)("prices of block %s are worked out from the pools: %s", r.pin.block, why)
        FROM_POOL.setdefault("why", f"since block {r.pin.block}, {why}")
    out = {}
    for n, raws in pools.items():
        tao, alpha = (int.from_bytes(x or b"", "little") for x in raws)
        if tao and alpha:
            out[n] = (tao * 10**9 + alpha // 2) // alpha
    return out


FROM_POOL: dict[str, str] = {}                 # "why": the price answer of the chain cannot be read now


def read_prices(r: PinnedReader, netuids: list[int]) -> dict[int, int]:
    """rao per alpha from the chain. One subnet: its own call. Many: the all-subnets call, else (older runtimes) one call each."""
    if len(netuids) > 1:
        try:
            rows = r.api("SwapRuntimeApi", "current_alpha_price_all", [], lambda v: None if v else "empty price list")
            return {integer(x["netuid"], "netuid"): integer(x["price"], "price") for x in rows}
        except ReadError as e:
            if "not found in registry" not in str(e):
                raise
    return {n: integer(r.api("SwapRuntimeApi", "current_alpha_price", [n]), "price") for n in netuids}


def read_old_prices(r: PinnedReader, netuids: list[int]) -> dict[int, int]:
    """the same from the raw answers; anything unexpected in their form goes back to the decoded calls"""
    try:
        if len(netuids) > 8 and r.pin.block > r.link.no_price_list:
            try:
                return price_list(r.raw_api("SwapRuntimeApi_current_alpha_price_all"))
            except ReadError:
                r.link.no_price_list = r.pin.block
        return {n: uint(r.raw_api("SwapRuntimeApi_current_alpha_price", n.to_bytes(2, "little")), 8, "price") for n in netuids}
    except ReadError:
        return read_prices(r, netuids)


def price_list(raw: bytes) -> dict[int, int]:
    """SCALE Vec<{netuid: u16, price: u64}>, refused unless its length fits and the netuids rise"""
    size = {0: 1, 1: 2}.get(raw[0] & 3, 4)
    n = int.from_bytes(raw[:size], "little") >> 2
    rows = [(int.from_bytes(raw[i:i + 2], "little"), int.from_bytes(raw[i + 2:i + 10], "little")) for i in range(size, len(raw), 10)]
    if not n or len(raw) != size + 10 * n or [x for x, _p in rows] != sorted({x for x, _p in rows}):
        raise ReadError(f"price list of {len(raw)} bytes for {n} subnets")
    return dict(rows)


def window_starts(subnets: Mapping[int, Subnet], block: int, days: Iterable[int]) -> dict[int, dict[int, int | None]]:
    """days -> netuid -> last block before the window: block - days, or the activation block if later; None = never active."""
    return {d: {n: None if s.activation is None else max(block - d * BLOCKS_PER_DAY, s.activation) for n, s in subnets.items()}
            for d in days}


Own = Callable[[State], None]                       # fills pool_starts and idle_starts from our own database (pool_grid.py)


def read_pool_starts(link: Link, state: State, known: Mapping[tuple[int, int], PoolPoint] | None = None) -> None:
    """Exact pools at the window starts from the chain, grouped by block: for the first load only, the service takes them from its database. `known` {(netuid, block): point} saves reads (an activation block is fixed).
    `link` must reach a node that still has blocks of 180 days ago."""
    known = dict(known or {})
    need: dict[int, set[int]] = defaultdict(set)
    for d, per in state.starts.items():
        for n, b in per.items():
            if b is None:
                state.missing[f"pool_start_{d}:{n}"] = "trading never started"
            elif (n, b) not in known:
                need[b].add(n)
    why: dict[str, str] = {}
    waiting = {d: {n for n, s in state.subnets.items() if s.activation is None and REG_UNREAD < s.sid.reg_block <= state.block - d * BLOCKS_PER_DAY} for d in state.starts}
    also = {state.block - d * BLOCKS_PER_DAY: ns for d, ns in waiting.items()}

    def one(lk: Link, item: tuple[int, set[int]]) -> tuple[int, dict[int, PoolPoint | None], dict[str, str], dict[int, int]]:
        b, ns = item
        w: dict[str, str] = {}
        idle: dict[int, int] = {}
        try:
            return b, read_pools(PinnedReader(lk, pin_older(lk, b)), [state.subnets[n].sid for n in sorted(ns)], w, f"start@{b}", old=True, idle=idle, also=also.get(b, ())), w, idle
        except ReadError as e:
            return b, {}, {f"start@{b}:{n}": str(e) for n in ns}, {}
    for b, got, w, idle in link.each(one, sorted(need.items())):
        why |= w
        for d, ns in waiting.items():
            if b == state.block - d * BLOCKS_PER_DAY:
                state.idle_starts[d] = {n: p for n, p in idle.items() if n in ns}
        known.update({(n, b): p for n, p in got.items() if p is not None})
    for d, per in state.starts.items():
        state.pool_starts[d] = {n: None if b is None else known.get((n, b)) for n, b in per.items()}
        for n, b in per.items():
            if b is not None and (n, b) not in known:
                state.missing[f"pool_start_{d}:{n}"] = why.get(f"start@{b}:{n}", "not read")


# ---- wallets -------------------------------------------------------------------------------------------------------------------------
def read_lent(longs: Iterable[tuple[Any, Any]]) -> dict[int, int]:
    """netuid -> alpha the open longs took out of the pool; rows of the maps LongPositions and BuyLongPositions"""
    out: dict[int, int] = defaultdict(int)
    for k, v in longs:
        out[integer(k[0], "netuid")] += integer(v["lifted_alpha"], "lifted_alpha")
    return dict(out)


class Longs(NamedTuple):
    rows: list[tuple[Any, Any]]           # every open long and buy-long, (netuid, coldkey) -> position
    odd: frozenset[int]                   # the subnets where the TAO they took does not add up to the chain's own total: there the lent alpha is not known
    cash: frozenset[int]                  # the subnets with a long that is no buy-long
    count: int = 0                        # positions the maps have, with those of another form, which are not in `rows`


def read_longs(r: PinnedReader) -> Longs:
    cash = [*r.map("Lending", "LongPositions")]
    every = [*cash, *r.map("Lending", "BuyLongPositions")]
    rows, per, why = [], defaultdict[int, int](int), ""
    for k, v in every:                                      # one odd position is the matter of its own subnet: there the sums below do not add up
        n = integer(k[0], "netuid")
        try:
            tao, _alpha, _collateral, _who = *(integer(v[f], f) for f in ("lifted_tao", "lifted_alpha", "collateral")), account(k[1])
        except (KeyError, TypeError, ReadError) as e:
            why = f"{type(e).__name__} {str(e)[:100]}"
            continue
        per[n] += tao
        rows.append((k, v))
    if every and not rows:
        raise Lost(f"longs have another form: {why}")
    books = {integer(k, "netuid"): integer(v, "total") for k, v in r.map("Lending", "LongLiftTotal")}
    return Longs(rows, frozenset(n for n in per.keys() | books.keys() if per.get(n, 0) != books.get(n, 0)), frozenset(integer(k[0], "netuid") for k, _v in cash), len(every))


def read_borrowed(longs: Iterable[tuple[Any, Any]]) -> dict[tuple[int, str], tuple[int, int]]:
    """(netuid, coldkey) -> (TAO, alpha) its open longs took out of the pool"""
    out: dict[tuple[int, str], tuple[int, int]] = {}
    for k, v in longs:
        at = integer(k[0], "netuid"), account(k[1])
        t, a = out.get(at, (0, 0))
        out[at] = t + integer(v["lifted_tao"], "lifted_tao"), a + integer(v["lifted_alpha"], "lifted_alpha")
    return out


def with_lent(pools: Mapping[int, PoolPoint | None], lent: Mapping[int, int] | None, wrong: Collection[int] = ()) -> dict[int, PoolPoint | None]:
    """lent None = the longs were not read at all; wrong: the subnets where they do not add up. There it is not known, never 0"""
    return {n: p and dataclasses.replace(p, lent_alpha=None if lent is None or n in wrong else lent.get(n, 0)) for n, p in pools.items()}


def with_repay(pools: Mapping[int, PoolPoint | None], longs: Longs | None, pledged: Mapping[tuple[int, str], int] | None) -> dict[int, PoolPoint | None]:
    """pledged: (netuid, coldkey) -> alpha of the lock in the collateral. Not known = None: where the longs do not add up, where a loan is open and the pledged locks were not read,
    and where a cash long is open, whose TAO its holder may have spent (none is, the chain has them switched off)"""
    out: dict[int, int] = defaultdict(int)
    lost = {*pools} if longs is None else {*longs.odd, *longs.cash}
    for k, v in longs.rows if longs else ():
        n = integer(k[0], "netuid")
        if pledged is None:
            lost.add(n)
        elif (p := pools.get(n)) is not None:
            out[n] += repay_alpha(integer(v["lifted_tao"], "lifted_tao"), integer(v["collateral"], "collateral") - pledged.get((n, account(k[1])), 0), p.tao_in, p.alpha_in)
    return {n: p and dataclasses.replace(p, repay_alpha=None if n in lost else out[n]) for n, p in pools.items()}


def pledged_in(locks: Mapping[int, Iterable[LockPoint]]) -> dict[tuple[int, str], int]:
    out: dict[tuple[int, str], int] = defaultdict(int)
    for n, rows in locks.items():
        for x in rows:
            out[n, x.coldkey] += x.pledged
    return dict(out)


Deposits = tuple[dict[tuple[int, str], int], frozenset[int]]          # (netuid, coldkey) -> rao; the subnets with a row that could not be read


def read_deposits(r: PinnedReader) -> Deposits:
    """alpha that miners put down to register (SubtensorModule.ColdkeyMinerCollateral, per subnet and coldkey over all its hotkeys). A wallet without a row has none. The map holds
    a few hundred rows, so it is read whole: two calls"""
    keys = r.keys("SubtensorModule", "ColdkeyMinerCollateral")
    if not keys:                                             # nobody has one, or this node lost the map: then the rows it adds up are still there
        if r.keys("SubtensorModule", "MinerCollateral"):
            raise ReadError("miner deposits: no wallet has one, but hotkeys do")
        r.storage([prefix("SubtensorModule", "TotalStake")])           # proves that the node has the state of this block
        return {}, frozenset()
    out: dict[tuple[int, str], int] = {}
    wrong: set[int] = set()
    for k, v in r.storage(keys).items():
        raw = bytes.fromhex(k[2:])
        if len(raw) < 34:
            raise ReadError(f"miner deposits: a key of {len(raw)} bytes")
        n = int.from_bytes(raw[32:34], "little")
        if len(raw) != 82 or v is None or len(v) != 8:       # Identity(netuid) + Blake2_128Concat(coldkey) -> u64
            wrong.add(n)
        else:
            out[n, ss58(raw[50:])] = int.from_bytes(v, "little")
    return out, frozenset(wrong)


def with_deposits(st: State, got: Deposits | None) -> None:
    """into every wallet of the state. Not read = not known (None), for all of them or for those of one subnet"""
    if got is not None:
        st.missing.pop("deposits", None)
        st.missing |= {f"deposits:{n}": "a miner deposit has another form" for n in sorted(got[1])}
    for (n, ck), w in st.wallets.items():
        if w is not None:
            st.wallets[n, ck] = dataclasses.replace(w, miner_deposit=None if got is None or n in got[1] else got[0].get((n, ck), 0))


def read_collateral(r: PinnedReader, longs: Longs) -> tuple[dict[tuple[int, str], int], dict[int, str]]:
    """(netuid, coldkey) -> alpha pledged in longs (of a buy-long: the pledged stake with its lock, see locks.py, and the alpha it bought), checked against the chain's own totals (LongCollateralTotal, TotalPositions);
    and netuid -> why, where they do not add up"""
    total = r.storage([prefix("Lending", "TotalPositions")])[prefix("Lending", "TotalPositions")]
    shorts = len(r.keys("Lending", "Positions"))
    count = 0 if total is None else int.from_bytes(total, "little")
    if longs.count + shorts != count:
        raise ReadError(f"lending: {longs.count} + {shorts} positions read, the chain counts {count}")
    out: dict[tuple[int, str], int] = defaultdict(int)
    per: dict[int, int] = defaultdict(int)
    wrong: dict[int, str] = {}
    for k, v in longs.rows:
        n, amount = integer(k[0], "netuid"), integer(v["collateral"], "collateral")
        out[n, account(k[1])] += amount
        per[n] += amount
    if longs.count:
        books = {integer(k, "netuid"): integer(v, "total") for k, v in r.map("Lending", "LongCollateralTotal")}
        wrong = {n: "lending: positions do not add up to LongCollateralTotal" for n in sorted(per.keys() | books.keys()) if per.get(n, 0) != books.get(n, 0)}
    return dict(out), wrong


# ---- the whole read ------------------------------------------------------------------------------------------------------------------
def read_state(connect: Callable[[], Any] | Link, block: int | str, pairs: Iterable[tuple[int, str]], *, days: tuple[int, ...] = (30, 180),
               near: str = "auto", candidates: Mapping[int, Sequence[str]] | None = None, at: Pin | None = None,
               known_starts: Mapping[tuple[int, int], PoolPoint] | None = None, archive: Link | None = None, workers: int = 1,
               near_of: Collection[int] | None = None, hotkeys: Mapping[int, Collection[str]] | None = None, own_starts: Own | None = None) -> State:
    """All exact inputs of one score block. near: auto | full (walks every staker when the proof fails) | off (see holders.py);
    near_of: only for these subnets (None = all). candidates: netuid -> wallets that may be large holders, best first. archive: where the window starts are read when the first
    connection is a node without old state. own_starts: they come from our database and no node is asked. hotkeys: netuid -> hotkeys that may hold alpha there (all_hotkeys.py). workers: connections used at once (a Link brings its own number)."""
    from .holders import read_near
    from .locks import read_locks
    from .stakes import ByHotkey, controls_of, read_stakes
    link = connect if isinstance(connect, Link) else Link(connect, workers)
    links = [link] if archive is None or archive is link else [link, archive]
    used = [x.used()[0] for x in links]
    r = PinnedReader(link, at or pin(link, block))
    st = State(r.pin.block, r.pin.hash)
    st.subnets = {n: s for n, s in read_subnets(r, st.missing).items() if not n or s.sid.reg_block == REG_UNREAD or past.holds(s.sid.reg_block)}
    unread = {n: st.missing[f"subnet:{n}"] for n, s in st.subnets.items() if s.sid.reg_block == REG_UNREAD}
    st.pools = read_pools(r, [s.sid for n, s in st.subnets.items() if n not in unread], st.missing, idle=st.idle_prices) | dict.fromkeys(unread)
    st.auto_lock = read_auto_lock(r, st.subnets, st.missing)
    locks = _whole("locks", lambda: read_locks(r))
    got = _whole("longs", lambda: read_longs(r))
    longs, odd = got.rows, got.odd
    collateral, unclear = _whole("collateral", lambda: read_collateral(r, got))
    st.missing |= {f"lent:{n}": "lending: the open longs do not add up to LongLiftTotal" for n in sorted(odd) if n in st.pools} | {f"lent:{n}": LENT_CASH for n in sorted(got.cash if got else ()) if n in st.pools}
    st.pools = _whole("longs", lambda: with_repay(with_lent(st.pools, read_lent(longs), odd), got, pledged_in(locks.rows)))
    borrowed = _whole("longs", lambda: read_borrowed(longs))
    for n, why in unclear.items():                         # as for its locks: nobody knows who holds what of this subnet
        locks.wrong.setdefault(n, why)
    want = {(n, ck) for n, ck in pairs if n in st.subnets} | {(n, s.owner_coldkey) for n, s in st.subnets.items() if s.owner_coldkey}
    st.missing.update({f"wallet:{n}:{ck}": "the subnet does not exist at the block" for n, ck in set(pairs) - want})
    odd_ones: dict[str, str] = {}
    for control in controls_of(locks.rows) or [None]:
        by_hotkey: ByHotkey = {}
        why_not: dict[str, str] = {}
        stakes = read_stakes(r, {ck for _n, ck in want}, why_not, control, by_hotkey)
        if not stakes or any(per is not None for per in stakes.values()):
            break
        if control is not None and "control wallet" in (why := next(iter(why_not.values()), "?")):    # a node that does not answer says nothing about the wallet
            odd_ones[control.coldkey] = why
    else:
        raise Lost(f"the stake of no wallet could be read: {next(iter(why_not.values()), '?')}")
    st.missing.update(why_not)
    for odd_ck in odd_ones.keys() & stakes.keys():         # less stake than its lock: nobody knows what it holds. The others have been read against the next wallet
        stakes[odd_ck], st.missing[f"stake:{odd_ck}"] = None, odd_ones[odd_ck]
        for key in [key for key in by_hotkey if key[1] == odd_ck]:
            del by_hotkey[key]
    if near != "off":
        if control is None:
            st.near = dict.fromkeys(st.subnets)
            st.missing.update({f"near:{n}": "locks not read" for n in st.subnets})
        else:
            read_near(r, st, stakes, by_hotkey, collateral, candidates or {}, control, full=near == "full", only=near_of, hotkeys=hotkeys)
            for n in unclear:
                if n in st.near:
                    st.near[n], st.missing[f"near:{n}"] = None, unclear[n]
            want |= {(n, ck) for n, cks in st.near.items() for ck in cks or []}
    for n, ck in sorted(want):
        st.wallets[n, ck] = None if n in unread else _wallet(st, n, ck, stakes[ck], locks, collateral, borrowed.get((n, ck), (0, 0)))
    try:
        got_deposits: Deposits | None = read_deposits(r)
    except (ReadError, KeyError, TypeError, ValueError) as e:                  # the caller asks the other nodes for this alone (cycle.py); None is never 0
        got_deposits, st.missing["deposits"] = None, f"{type(e).__name__}: {e}"
    with_deposits(st, got_deposits)
    for n, s in st.subnets.items():
        if n in locks.wrong:
            st.missing[f"locks_on_owner:{n}"] = locks.wrong[n]
        st.locks_on_owner[n] = None if n in locks.wrong or not s.owner_hotkey else [x for x in locks.rows.get(n, []) if x.hotkey == s.owner_hotkey]
    st.starts = window_starts(st.subnets, st.block, days)
    if own_starts is not None:
        own_starts(st)
    else:
        read_pool_starts(archive or link, st, known_starts)
    for n, why in unread.items():                          # no value of such a subnet can be trusted: one reason for all of them
        st.missing.update({f"{k}:{n}": why for k in ("pool", "near", *(f"pool_start_{d}" for d in days))})
        st.missing.update({f"wallet:{n}:{ck}": why for m, ck in want if m == n})
    total: Counter[str] = Counter()
    for x, before in zip(links, used, strict=True):
        total += x.used()[0] - before
    st.calls = dict(sorted(total.items()))
    return st


def _whole(name: str, fn: Callable[[], Any]) -> Any:
    """a value every subnet needs. Without it this read has failed: the next node is asked, and when none has it the last scores stay with their time. A subnet that is odd by itself is no reason"""
    try:
        return fn()
    except (KeyError, TypeError, ValueError) as e:          # the chain names or shapes a field in another way
        raise Lost(f"{name} have another form: {type(e).__name__} {e}") from e


def _wallet(st: State, n: int, ck: str, per: dict[int, int] | None, locks: Locks, coll: dict[tuple[int, str], int], borrowed: tuple[int, int] = (0, 0)) -> WalletPoint | None:
    """None when any part is unread: stake, locks or collateral of this wallet would otherwise look like 0."""
    if per is None:
        st.missing[f"wallet:{n}:{ck}"] = st.missing.get(f"stake:{ck}") or "stake not read"
        return None
    if n in locks.wrong:
        st.missing[f"wallet:{n}:{ck}"] = locks.wrong[n]
        return None
    mine = tuple(x for x in locks.rows.get(n, []) if x.coldkey == ck)
    alpha, pledged, collateral = per.get(n, 0), sum(x.pledged for x in mine), coll.get((n, ck), 0)
    locked = sum(x.locked for x in mine) - pledged              # a pledged lock is in the collateral, not in the stake
    if locked > alpha + 10**6 or pledged > collateral + 10**6:  # 0.001 alpha: rounding of the decay
        st.missing[f"wallet:{n}:{ck}"] = f"locked {locked} is more than the stake {alpha}" if locked > alpha + 10**6 else f"the pledged lock {pledged} is more than the collateral {collateral}"
        return None
    return WalletPoint(st.subnets[n].sid, st.block, ck, alpha, mine, collateral, *borrowed)


def trading(st: State, netuid: int) -> str | None:
    """"open" = the pool was read and alpha circulates; "not_started" = proven by an empty activation block and a pool that is really empty;
    None = not known, because something could not be read. "Not known" is never shown as 0 or as "no price yet"."""
    pool, sub = st.pools.get(netuid), st.subnets[netuid]
    if pool is not None:
        return "open" if (x := pool.circulating) is None or x > 0 else None
    empty = "alpha_out" in (why := st.missing.get(f"pool:{netuid}", "")) and "is zero or absent" in why
    return "not_started" if sub.activation is None and f"subnet:{netuid}" not in st.missing and empty else None


def to_json(st: State) -> dict[str, Any]:
    """Plain JSON: tuple keys become 'netuid|coldkey'. Amounts stay whole rao."""
    def enc(x: Any) -> Any:
        if dataclasses.is_dataclass(x) and not isinstance(x, type):
            return {f.name: enc(getattr(x, f.name)) for f in dataclasses.fields(x)}
        if isinstance(x, dict):
            return {"|".join(map(str, k)) if isinstance(k, tuple) else str(k): enc(v) for k, v in x.items()}
        return [enc(v) for v in x] if isinstance(x, (list, tuple)) else x
    out = enc(st)
    for n in st.subnets:
        out["subnets"][str(n)]["trading"] = trading(st, n)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Exact reads at one block hash -> JSON")
    ap.add_argument("block", help="block number or 'finalized'")
    ap.add_argument("--pairs", required=True, help="JSON list of [netuid, coldkey]")
    ap.add_argument("--out", required=True)
    ap.add_argument("--connect", required=True, help="wss://... address of a node, or module:function returning a connected SubstrateInterface")
    ap.add_argument("--near", choices=("auto", "full", "off"), default="auto")
    ap.add_argument("--candidates", help="JSON {netuid: [coldkey, ...]} of possible large holders, best first (dtao_live.candidates writes it)")
    ap.add_argument("--days", default="30,180")
    ap.add_argument("--workers", type=int, default=1, help="connections used at once")
    a = ap.parse_args(argv)
    if a.connect.startswith(("ws://", "wss://")):
        from .nodes import connector
        connect = connector(a.connect)
    else:
        module, func = a.connect.split(":")
        connect = getattr(importlib.import_module(module), func)
    pairs = [(int(n), str(ck)) for n, ck in json.loads(Path(a.pairs).read_text())]
    cand = {int(n): v for n, v in json.loads(Path(a.candidates).read_text())["candidates"].items()} if a.candidates else {}
    t0 = time.monotonic()
    link = Link(connect, a.workers)
    st = read_state(link, a.block, pairs, near=a.near, candidates=cand, days=tuple(int(d) for d in a.days.split(",")))
    tmp = Path(a.out + ".tmp")
    wire = {k: round(v, 1) for k, v in link.used()[1].most_common()}           # summed over parallel connections: more than the wall time
    tmp.write_text(json.dumps(to_json(st) | {"timing": {"wall_s": round(time.monotonic() - t0, 1), "workers": a.workers, "wire_s": wire}}, separators=(",", ":")))
    tmp.replace(a.out)
    proven = sum(v is not None for v in st.near.values())
    print(f"block {st.block} {st.block_hash} subnets {len(st.subnets)} pools {sum(p is not None for p in st.pools.values())} "
          f"wallets {sum(w is not None for w in st.wallets.values())}/{len(st.wallets)} near-lists proven {proven}/{len(st.near)} "
          f"missing {len(st.missing)} calls {sum(st.calls.values())} {st.calls} {time.monotonic() - t0:.0f}s")
    print("seconds on the wire:", wire)
    for line in missing_summary(st):
        print("  missing", line)
    return 0


def missing_summary(st: State) -> list[str]:
    """one line per kind of missing input: how many, which, and the first reason"""
    by: dict[str, list[str]] = defaultdict(list)
    for k in st.missing:
        kind, _, rest = k.partition(":")
        by[kind].append(rest)
    return [f"{kind} x{len(v)}: {', '.join(v[:12])}{' ...' if len(v) > 12 else ''} | first reason: {st.missing[f'{kind}:{v[0]}' if v[0] else kind]}"
            for kind, v in sorted(by.items())]


if __name__ == "__main__":
    from dtao_live.reads import main as run      # the package's own copy of this module, so that every file shares one ReadError
    sys.exit(run())
