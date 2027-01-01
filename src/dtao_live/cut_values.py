"""Three reads of cut_live.py that are no single storage key: one wallet's locks around a transfer, router stakes, both stored like the other values."""
from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Iterable

from .bundles import PLEDGE_FROM
from .cut_reads import LOCKS, SM, STAKE, NotRead, Values, key
from .reads import Link, Pin, PinnedReader, ReadError, key_netuid, pin_older, prefix
from .score import RULES
from .stakes import Control, read_stakes
from .uids import twice

Held = dict[str, bytes | None]


def _keys(link: Link, block: int, asks: list[object]) -> list[str]:
    got: list[str] = link.rpc(f"locks of one wallet at {block}", "state_getKeysPaged", asks, lambda x: None if isinstance(x, list) else "not a list")
    return got


def read_wallet_locks(link: Link, asks: Iterable[tuple[int, str, int]], hash_of: Callable[[int], str | None]) -> dict[int, Held]:
    """(netuid, coldkey, block) -> "LOCKS|netuid|coldkey": {"at": [lock at the block, the same one block later], "permanent": bool}. No lock counts only when a second connection says the same"""
    by: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for nu, ck, b in sorted(asks):
        by[b].append((nu, ck))

    def one(lk: Link, item: tuple[int, list[tuple[int, str]]]) -> tuple[int, Held]:
        block, who = item
        h = hash_of(block)
        r = PinnedReader(lk, Pin(block, h) if h else pin_older(lk, block))
        out: Held = {}
        for nu, ck in who:
            flag = key(f"DL|{ck}|{nu}")
            head = prefix(SM, "Lock") + flag.removeprefix(prefix(SM, "DecayingLock"))        # both maps begin with coldkey and netuid
            pledge = None if block < PLEDGE_FROM else key_netuid("Lending", "BuyLongLockedCollateral", nu) + flag.removeprefix(prefix(SM, "DecayingLock"))[:96]
            keys = _keys(r.link, block, [head, 100, None, r.pin.hash])
            if not keys and _keys(r.link.second(), block, [head, 100, None, r.pin.hash]):
                raise ReadError(f"two reads of the locks of {ck} on {nu} at {block} differ")
            got = twice(r, [flag, *([pledge] if pledge else ()), *keys])
            if got[flag] == b"":
                raise ReadError(f"the kind of the lock of {ck} on {nu} at {block} is an empty answer")
            permanent = got[flag] is not None and not any(got[flag] or b"")
            now = [0.0, 0.0]
            for k in (*keys, *([pledge] if pledge and got[pledge] is not None else ())):
                v = got[k] and got[k][-32:]                              # a pledged lock: its hotkey, then the same record
                if v is None or len(v) != 32:
                    raise ReadError(f"a lock of {ck} on {nu} at {block} has another form")
                since = block - int.from_bytes(v[-8:], "little")
                for later in (0, 1):
                    now[later] += RULES.lock_now(int.from_bytes(v[:8], "little"), permanent, since + later)
            out[f"{LOCKS}|{nu}|{ck}"] = json.dumps({"at": now, "permanent": permanent}).encode()
        return block, out
    return dict(link.each(one, sorted(by.items())))


def read_stake_rows(link: Link, block: int, h: str | None, coldkeys: Iterable[str], values: Values) -> Held:
    """"SI|coldkey" -> {netuid: rao}; the largest lock of the block is the control wallet, so an empty answer by fault is refused"""
    try:
        doc = values.doc(block, LOCKS)
    except NotRead as e:
        raise ReadError(f"router stakes at {block}: {e}") from None
    pledged = doc.get("pledged", {})                                    # in a buy-long, not in the stake
    held, name = max((perm + rel - pledged.get(k, 0), k) for k, (perm, rel, _hks) in doc["locks"].items())
    nu, ck = name.split("|")
    r, missing = PinnedReader(link, Pin(block, h) if h else pin_older(link, block)), dict[str, str]()
    got = read_stakes(r, coldkeys, missing, Control(ck, int(nu), int(held) - 10**6))
    if missing:
        raise ReadError(f"router stakes at {block}: {next(iter(missing.items()))}")
    return {f"{STAKE}|{c}": json.dumps({str(n): a for n, a in (per or {}).items()}).encode() for c, per in got.items()}
