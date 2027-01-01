"""Chain values behind the day parts of the Owner cut lock and Core flow: which storage key at which block, and the reading of them.

A value is named by a label: "INC|64" = Incentive[64], "SH|64|5hk|5ck" = AlphaV2[5hk, 5ck, 64].
A label that was not read is NotRead, never 0; None = the key is absent at the block, said by two connections."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

import xxhash
from scalecodec.utils.ss58 import ss58_decode

from .locks import read_pledged
from .reads import Link, Pin, PinnedReader, ReadError, hashes, pin_older, prefix, ss58
from .score import RULES
from .uids import accounts_of, twice

DAY, GRID, G0 = 7_200, 359, 8_420_609           # day points and the epoch grid both count from G0; two epochs of 360 blocks never fall between two grid points
HOUR, MID = 300, 1_800                          # hour blocks count from G0 too; pool and incentive every 1,800 blocks inside a day, for Core flow
N, A, T = "Identity", "Blake2_128Concat", "Twox64Concat"
SM = "SubtensorModule"
# label kind -> (storage item, order of the label's fields as storage parameters, hashers)
KINDS: dict[str, tuple[str, tuple[int, ...], tuple[str, ...]]] = {
    "CKB": ("CKBurn", (), ()), "E": ("LastMechansimStepBlock", (0,), (N,)), "AO": ("SubnetAlphaOutEmission", (0,), (N,)),
    "AD": ("AlphaDividendsPerSubnet", (0, 1), (N, A)), "RAD": ("RootAlphaDividendsPerSubnet", (0, 1), (N, A)), "DT": ("Delegates", (0,), (A,)),
    "CK": ("ChildkeyTake", (1, 0), (A, N)), "PK": ("ParentKeys", (1, 0), (A, N)), "PCH": ("ChildKeys", (1, 0), (A, N)), "POW": ("Owner", (0,), (A,)),
    "TS": ("TotalHotkeySharesV2", (1, 0), (A, N)), "SH": ("AlphaV2", (1, 2, 0), (A, A, N)), "EW": ("SubnetEmissionWeights", (0,), (N,)),
    "MB": ("MinerBurned", (0,), (N,)), "INC": ("Incentive", (0,), (N,)), "SOH": ("SubnetOwnerHotkey", (0,), (N,)), "SO": ("SubnetOwner", (0,), (N,)),
    "MS": ("MechanismEmissionSplit", (0,), (T,)), "MC": ("MechanismCountCurrent", (0,), (T,)), "UID": ("Uids", (0, 1), (N, A)), "OH": ("OwnedHotkeys", (0,), (A,)), "STH": ("StakingHotkeys", (0,), (A,)),
    "LOCK": ("Lock", (0, 1, 2), (A, N, A)), "DL": ("DecayingLock", (0, 1), (A, N)), "TAO": ("SubnetTAO", (0,), (N,)), "AIN": ("SubnetAlphaIn", (0,), (N,)),
    "PA": ("SubnetProtocolAlpha", (0,), (N,)), "PF": ("SubnetProtocolFlow", (0,), (N,)), "TIE": ("SubnetTaoInEmission", (0,), (N,)), "EXT": ("SubnetExcessTao", (0,), (N,))}
LOCKS, STAKE = "LOCKS", "SI"                    # not storage keys: every lock of the block; stake rows of one coldkey ("SI|<coldkey>")
FIRST_LOCK = 8_283_940                           # the block before the first lock of the chain
OLD_SHARES_TO = 9_217_507                       # from this block on (5 Oct 2026) the chain's older maps of stake shares are empty; before it a part of the shares was in them alone
AT_ONCE = 48                                    # blocks read together; each finished block is stored by itself
Plan = Mapping[int, Collection[str]]


class NotRead(LookupError):
    """a value that is needed was not read; the text names it"""


def _hash(kind: str, raw: bytes) -> bytes:
    if kind == A:
        return hashlib.blake2b(raw, digest_size=16).digest() + raw
    return xxhash.xxh64(raw, seed=0).intdigest().to_bytes(8, "little") + raw if kind == T else raw


def key(label: str) -> str:
    kind, *f = label.split("|")
    item, order, hashers = KINDS[kind]
    raws = [int(f[i]).to_bytes(2, "little") if f[i].isdigit() else bytes.fromhex(ss58_decode(f[i])) for i in order]
    return prefix(SM, item) + b"".join(_hash(h, r) for h, r in zip(hashers, raws, strict=True)).hex()


def old_share_key(label: str) -> str:
    """where the chain had a stake share (TS, SH) before it moved them one by one to the maps of KINDS"""
    kind, n, *who = label.split("|")
    return prefix(SM, "TotalHotkeyShares" if kind == "TS" else "Alpha") + b"".join(_hash(A, bytes.fromhex(ss58_decode(x))) for x in who).hex() + int(n).to_bytes(2, "little").hex()


def old_share(raw: bytes | None) -> bytes | None:
    """a share of the older maps (fixed point, 64 bits behind the point) in the form of the newer ones, {mantissa u128, exponent i64}"""
    return (int.from_bytes(raw[:16], "little") >> 64).to_bytes(16, "little") + bytes(8) if raw and any(raw) else None


def rows_from(start: int) -> int:
    """days that end behind this block are needed for a window that begins at `start`: Owner cut lock looks further back (rules 8.1)"""
    return start - RULES.DAYS_TO_LOCK * DAY


def day_point(block: int) -> int:
    """the last day point at or before a block"""
    return G0 + (block - G0) // DAY * DAY


def hour_point(block: int) -> int:
    """the last hour block at or before a block"""
    return G0 + (block - G0) // HOUR * HOUR


def inner(block: int) -> bool:
    """one of the points inside a day at which its pool is read. Values of other blocks (every hour has some) are not the day's: the day must come out the
    same whether it was made once at its end or every hour"""
    return (block - G0) % MID == 0


def mids(a: int, b: int) -> list[int]:
    """the points every 1,800 blocks between the ends of a day"""
    return [*range(G0 + ((a - G0) // MID + 1) * MID, b, MID)]


def grid(a: int, b: int) -> list[int]:
    """the blocks at which the epochs of (a, b] are seen: the grid point at or before `a`, those between, and `b`"""
    first = G0 + (a - G0) // GRID * GRID
    return [*range(first, b, GRID), b]


def epoch_points(points: Sequence[int], epochs: Iterable[int]) -> list[int]:
    """`points` (a grid of (a, b]) and the block of every epoch that none of them sees: a point sees the last epoch before it, so of several epochs between two points
    all but the last one get a point of their own. SN1 has one every 99 blocks; for an epoch every 360 blocks this is the grid itself"""
    out, es = [points[0]], sorted(epochs)
    for p, q in zip(points, points[1:], strict=False):
        out += [*[e for e in es if p < e <= q][:-1], q]
    return out


# ---------------------------------------------------------------- held values
@dataclass
class Values:
    """block -> label -> raw bytes, None = absent on the chain"""
    by: dict[int, dict[str, bytes | None]] = field(default_factory=dict)

    def get(self, block: int, label: str) -> bytes | None:
        per = self.by.get(block, {})
        if label not in per:
            raise NotRead(f"{label} at block {block}")
        return per[label]

    def has(self, block: int, label: str) -> bool:
        return label in self.by.get(block, {})

    def num(self, block: int, label: str, signed: bool = False) -> int:
        return int.from_bytes(self.get(block, label) or b"", "little", signed=signed)

    def account(self, block: int, label: str) -> str | None:
        raw = self.get(block, label)
        return ss58(raw) if raw and any(raw) else None

    def vector(self, block: int, label: str, width: int = 2) -> list[int]:
        """a SCALE Vec of little-endian numbers: its length, then so many numbers and nothing else"""
        raw = self.get(block, label) or b""
        n, i = _head(raw) if raw else (0, 0)
        if len(raw) != i + n * width:
            raise NotRead(f"{label} at block {block}: a vector of {n} numbers of {width} bytes has {len(raw) - i} bytes")
        return [int.from_bytes(raw[j:j + width], "little") for j in range(i, len(raw), width)]

    def owned(self, block: int, coldkey: str) -> list[str]:
        return self.accounts(block, f"OH|{coldkey}")

    def accounts(self, block: int, label: str) -> list[str]:
        raw = self.get(block, label)
        return accounts_of(raw) if raw else []

    def relatives(self, block: int, label: str) -> list[str]:
        """the hotkeys of a ParentKeys / ChildKeys value: Vec<(u64, account)>"""
        raw = self.get(block, label)
        if not raw:
            return []
        n, i = _head(raw)
        return [ss58(raw[i + 40 * j + 8:i + 40 * j + 40]) for j in range(n)]

    def share(self, block: int, label: str) -> float:
        """{mantissa u128, exponent i64}"""
        raw = self.get(block, label)
        return float(int.from_bytes(raw[:16], "little")) * 10.0 ** int.from_bytes(raw[16:24], "little", signed=True) if raw else 0.0

    def doc(self, block: int, label: str) -> dict:
        return json.loads(self.get(block, label) or b"{}")

    def missing(self, plan: Plan) -> dict[int, list[str]]:
        out = {b: [lb for lb in dict.fromkeys(ls) if not self.has(b, lb)] for b, ls in sorted(plan.items())}
        return {b: ls for b, ls in out.items() if ls}


def _head(raw: bytes) -> tuple[int, int]:
    """(length, bytes used) of a SCALE compact number below 2^30"""
    size = {0: 1, 1: 2, 2: 4}.get(raw[0] & 3)
    if size is None:
        raise ReadError("vector too long")
    return int.from_bytes(raw[:size], "little") >> 2, size


# ---------------------------------------------------------------- reading
def read_plan(link: Link, plan: Plan, values: Values, hash_of: Callable[[int], str | None], keep: Callable[[int, dict[str, bytes | None]], None],
              go_on: Callable[[], bool] = lambda: True) -> bool:
    """reads what `values` lacks; each finished block goes to `keep`. False = `go_on` said stop, the rest is for the next call."""
    todo, known = list(values.missing(plan).items()), dict[int, str]()

    def one(lk: Link, item: tuple[int, list[str]]) -> tuple[int, dict[str, bytes | None]]:
        block, labels = item
        h = known.get(block)
        r = PinnedReader(lk, Pin(block, h) if h else pin_older(lk, block))
        keys = {lb: key(lb) for lb in labels if lb != LOCKS}
        got = twice(r, list(dict.fromkeys(keys.values()))) if keys else {}
        out: dict[str, bytes | None] = {lb: got[k] for lb, k in keys.items()}
        if block < OLD_SHARES_TO and (old := {lb: old_share_key(lb) for lb, v in out.items() if v is None and lb[:3] in ("TS|", "SH|")}):
            had = twice(r, list(dict.fromkeys(old.values())))
            out |= {lb: old_share(had[k]) for lb, k in old.items()}
        if LOCKS in labels:
            out[LOCKS] = json.dumps(read_lock_map(r)).encode()
        return block, out
    for i in range(0, len(todo), AT_ONCE):
        if not go_on():
            return False
        part = todo[i:i + AT_ONCE]
        known = {b: h for b, _ls in part if (h := hash_of(b))}
        known |= hashes(link, [b for b, _ls in part if b not in known])
        for block, got in link.each(one, part):
            keep(block, got)
            values.by.setdefault(block, {}).update(got)
    return True


def read_lock_map(r: PinnedReader) -> dict[str, dict]:
    """every lock of a block from the raw maps, also of an old runtime: {"locks": {"netuid|coldkey": [permanent, releasing, [hotkeys]]}, "modes": {..: is
    the wallet's lock permanent}}, locks behind a buy-long included. Lock = {mass u64, conviction 16 bytes, last_update u64}; DecayingLock absent = releasing, false = permanent."""
    locks, modes = r.keys(SM, "Lock"), r.keys(SM, "DecayingLock")
    if not locks and r.pin.block <= FIRST_LOCK:
        return {"locks": {}, "modes": {}, "pledged": {}}
    if not locks or not modes:
        raise ReadError(f"lock maps empty at {r.pin.block} (Lock {len(locks)}, DecayingLock {len(modes)})")
    rate = prefix(SM, "UnlockRate")
    got = r.storage([*locks, *modes, rate])
    tau = int.from_bytes(got[rate], "little") if got[rate] else RULES.LOCK_TAU          # absent = the runtime's default, 934,866
    out: dict[str, dict] = {"locks": {}, "modes": {}, "pledged": {}}
    for k in modes:
        raw = bytes.fromhex(k[2:])
        out["modes"][f"{int.from_bytes(raw[80:82], 'little')}|{ss58(raw[48:80])}"] = got[k] is not None and not any(got[k] or b"")
    for k in locks:
        raw, v = bytes.fromhex(k[2:]), got[k]
        if len(raw) != 130 or v is None or len(v) != 32:
            raise ReadError(f"a lock at {r.pin.block} has another form: key {len(raw)} bytes, value {None if v is None else len(v)}")
        name = f"{int.from_bytes(raw[80:82], 'little')}|{ss58(raw[48:80])}"
        permanent, last = out["modes"].get(name, False), int.from_bytes(v[-8:], "little")
        if not 0 < last <= r.pin.block:
            raise ReadError(f"lock of {name}: last_update {last}")
        row = out["locks"].setdefault(name, [0, 0, []])
        row[0 if permanent else 1] += RULES.lock_now(int.from_bytes(v[:8], "little"), permanent, r.pin.block - last, tau)
        row[2].append(ss58(raw[98:130]))
    for (n, ck), (hk, mass, last) in read_pledged(r).items():
        name = f"{n}|{ck}"
        permanent, row = out["modes"].get(name, False), out["locks"].setdefault(name, [0, 0, []])
        was = row[0] + row[1]
        row[0 if permanent else 1] += RULES.lock_now(mass, permanent, r.pin.block - last, tau)
        row[2].append(hk)
        out["pledged"][name] = row[0] + row[1] - was
    return out


# ---------------------------------------------------------------- the labels of one day
def take_labels(nu: int, hotkeys: Iterable[str], side: Iterable[str]) -> list[str]:
    """what the validator take of these hotkeys needs at one grid block"""
    out, side = ["CKB", f"E|{nu}"], sorted(side)
    for hk in sorted(hotkeys):
        out += [f"{k}|{nu}|{hk}" for k in ("AD", "CK", "PK", "TS")] + [f"DT|{hk}"] + [f"SH|{nu}|{hk}|{ck}" for ck in side]
    return out


def parent_labels(nu: int, parents: Iterable[str]) -> list[str]:
    return [lb for p in sorted(parents) for lb in (f"AD|{nu}|{p}", f"RAD|{nu}|{p}", f"DT|{p}", f"PCH|{nu}|{p}", f"POW|{p}")]


def share_labels(nu: int) -> list[str]:
    """how the miner slot is shared at a block, by both mechanisms"""
    return [f"INC|{nu}", f"INC|{4096 + nu}", f"MC|{nu}", f"MS|{nu}"]


def subnet_labels(nu: int, edge: bool) -> list[str]:
    """pool and incentive (of both mechanisms) of one subnet at a point of the day; at its edges also the slots and the owner"""
    out = [*(f"{k}|{nu}" for k in ("TAO", "AIN", "PA", "AO", "MB", "INC", "MC", "MS")), f"INC|{4096 + nu}"]
    return [*out, f"EW|{nu}", f"SOH|{nu}", f"SO|{nu}", f"E|{nu}"] if edge else out
