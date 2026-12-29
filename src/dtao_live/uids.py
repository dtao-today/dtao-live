"""Reads at old blocks: was a wallet a registered miner of the subnet at one block (RULES 10.9), was an account in use where our TAO history begins.

Registered = any hotkey the coldkey owned at the block had a UID there (OwnedHotkeys, then Uids)."""
from __future__ import annotations

import gzip
import json
import logging
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

import xxhash

from . import past
from .reads import Link, PinnedReader, ReadError, key_account, key_netuid, pin_older, prefix, ss58

if TYPE_CHECKING:
    from .db.points import Points

log = logging.getLogger("dtao.uids")
Ask = tuple[int, str, int]                       # netuid, coldkey, block


PACKED = Path(__file__).with_name("answers.json.gz")       # the reads the rule of 24 Dec 2026 needed for the snapshot of block 9,784,347


def bring(points: Points) -> int:
    """puts the answers the release brings along into the database, those it lacks: the first search after the update would ask the chain about 10,000 times"""
    doc = json.loads(gzip.decompress(PACKED.read_bytes())) if PACKED.exists() else {"miners": {}, "accounts": {}}
    new = {}
    for n, per in doc["miners"].items():
        have = points.miner_reads(int(n))
        new |= {(int(n), ck, int(b)): bool(v) for ck, at in per.items() for b, v in at.items() if f"{n}|{ck}|{b}" not in have}
    used = {ck: v for ck, v in doc["accounts"].items() if ck not in points.account_reads()}
    if new:
        points.add_miner_reads(new)
    if used:
        points.add_account_reads(used)
    return len(new) + len(used)


def accounts_of(raw: bytes) -> list[str]:
    """SCALE Vec<AccountId>"""
    mode = raw[0] & 3
    size = {0: 1, 1: 2, 2: 4}.get(mode)
    if size is None:
        raise ReadError("account list too long")
    n = int.from_bytes(raw[:size], "little") >> 2
    if len(raw) != size + 32 * n:
        raise ReadError(f"account list of {n} has {len(raw)} bytes")
    return [ss58(raw[size + 32 * i:size + 32 * (i + 1)]) for i in range(n)]


def twice(r: PinnedReader, keys: list[str]) -> dict[str, bytes | None]:
    """an absent or empty value counts only when a second connection says the same"""
    got = r.storage(keys)
    if empty := [k for k, v in got.items() if not (v or b"").strip(b"\0")]:
        again = PinnedReader(r.link.second(), r.pin).storage(empty, again=True)
        if again != {k: got[k] for k in empty}:
            raise ReadError("two reads of one key differ")
    return got


def was_miner(link: Link, asks: Iterable[Ask]) -> dict[Ask, bool]:
    """exact answers only; a block that cannot be read leaves its questions out"""
    by_block: dict[int, list[Ask]] = defaultdict(list)
    for a in asks:
        by_block[a[2]].append(a)
    out: dict[Ask, bool] = {}
    for block, todo in sorted(by_block.items()):
        try:
            r = PinnedReader(link, pin_older(link, block))
            owned_key = {ck: key_account("OwnedHotkeys", ck) for _n, ck, _b in todo}
            got = twice(r, list(owned_key.values()))
            owned = {ck: accounts_of(v) if (v := got[k]) else [] for ck, k in owned_key.items()}
            uid = {(n, hk): uid_key(n, hk) for n, ck, _b in todo for hk in owned[ck]}
            have = r.storage(list(uid.values())) if uid else {}
            out |= {(n, ck, b): any(have[uid[n, hk]] is not None for hk in owned[ck]) for n, ck, b in todo}
        except ReadError as e:
            log.warning("miner reads at %s: %s", block, e)
    return out


def uid_key(netuid: int, hotkey: str) -> str:
    """Uids[netuid (identity), hotkey (Blake2_128Concat)]"""
    return key_netuid("SubtensorModule", "Uids", netuid) + key_account("Uids", hotkey).removeprefix(prefix("SubtensorModule", "Uids"))


def existed(link: Link, wallets: Iterable[str]) -> dict[str, bool]:
    """a short test (past.py): was anything of the wallet on the chain at the first block? Its account in any form, a proxy on it, or alpha it staked"""
    from scalecodec.utils.ss58 import ss58_decode
    who = sorted(set(wallets))
    raw = {ck: bytes.fromhex(ss58_decode(ck)) for ck in who}
    tail = {ck: key_account("Account", ck).removeprefix(prefix("SubtensorModule", "Account")) for ck in who}
    keys = {ck: (prefix("System", "Account") + tail[ck], key_account("StakingHotkeys", ck), prefix("Proxy", "Proxies") + (xxhash.xxh64(raw[ck], seed=0).intdigest().to_bytes(8, "little") + raw[ck]).hex())
            for ck in who}
    got = twice(PinnedReader(link, pin_older(link, past.first())), [k for per in keys.values() for k in per])
    return {ck: any(any(got[k] or b"") for k in per) for ck, per in keys.items()}


def was_used(link: Link, wallets: Iterable[str]) -> dict[str, bool]:
    """had the account a nonce or free TAO at the first block of the history? AccountInfo: nonce, consumers, providers, sufficients (u32 each), free (u64), ..."""
    head, sub = prefix("System", "Account"), prefix("SubtensorModule", "Account")
    keys = {ck: head + key_account("Account", ck).removeprefix(sub) for ck in sorted(set(wallets))}
    try:
        got = twice(PinnedReader(link, pin_older(link, past.first())), list(keys.values()))
    except ReadError as e:
        log.warning("account reads at %s: %s", past.first(), e)
        return {}
    if bad := [ck for ck, k in keys.items() if (v := got[k]) is not None and len(v) < 24]:
        raise ReadError(f"System.Account of {bad[0]} is too short")
    return {ck: (v := got[k]) is not None and any((*v[:4], *v[16:24])) for ck, k in keys.items()}
