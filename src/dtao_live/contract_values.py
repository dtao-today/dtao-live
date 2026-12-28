"""Chain reads for contracts.py: which accounts are contracts, and who uploaded the code of one (shown on the page, decides nothing)."""
from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

import xxhash
from scalecodec.utils.ss58 import ss58_decode

from .contracts import SIGNS
from .model import Cls, Member, SubnetId, TaoTransfer
from .pgsource import PgSource
from .reads import Link, PinnedReader, ReadError, pin_older, prefix, ss58
from .uids import Ask, twice

log = logging.getLogger("dtao.cycle")
KEY = 72                             # bytes of a key of ContractInfoOf: prefix 32, hash 8, account 32


def all_contracts(r: PinnedReader) -> frozenset[str]:
    """every account with Contracts.ContractInfoOf at the block (59 on 26 Dec 2026). Two connections must say the same, and an empty list is no answer: a short one would lose a contract"""
    if not (keys := r.keys("Contracts", "ContractInfoOf")):
        raise ReadError("the list of contracts is empty")
    if sorted(PinnedReader(r.link.second(), r.pin).keys("Contracts", "ContractInfoOf")) != sorted(keys):
        raise ReadError("two reads of the list of contracts differ")
    if bad := next((k for k in keys if len(k) != 2 + 2 * KEY), None):
        raise ReadError(f"a key of Contracts.ContractInfoOf has another form: {bad[:80]}")
    return frozenset(ss58(bytes.fromhex(k[-64:])) for k in keys)


def info_key(ck: str) -> str:
    raw = bytes.fromhex(ss58_decode(ck))
    return prefix("Contracts", "ContractInfoOf") + (xxhash.xxh64(raw, seed=0).intdigest().to_bytes(8, "little") + raw).hex()          # Twox64Concat


def was_contract(link: Link, asks: Iterable[Ask]) -> dict[Ask, bool]:
    """was the account a contract at the block? Exact answers only; a block that cannot be read leaves its question out"""
    out: dict[Ask, bool] = {}
    for a in asks:
        try:
            out[a] = twice(PinnedReader(link, pin_older(link, a[2])), [key := info_key(a[1])])[key] is not None
        except ReadError as e:
            log.warning("contract read of %s at %s: %s", a[1], a[2], e)
    return out


def uploader(r: PinnedReader, contract: str) -> str | None:
    """the account that uploaded the code of a contract (Contracts.CodeInfoOf.owner). None = the chain does not say it (any more)"""
    key = info_key(contract)
    info = twice(r, [key])[key]
    if info is None:
        return None
    size = info[0] >> 2                                           # ContractInfo: trie id (compact length, bytes), code hash (32), ...
    if info[0] & 3 or len(info) < 1 + size + 32:
        raise ReadError(f"ContractInfoOf of {contract} has another form")
    code = prefix("Contracts", "CodeInfoOf") + info[1 + size:1 + size + 32].hex()
    got = twice(r, [code])[code]                                  # CodeInfo: owner (32), ...
    return None if got is None or len(got) < 32 else ss58(got[:32])


def who_uploaded(link: Link, asks: Iterable[Ask]) -> dict[Ask, str | None]:
    """for old_questions.ask"""
    return {a: uploader(PinnedReader(link, pin_older(link, a[2])), a[1]) for a in asks}


def uploads(source: PgSource, members: Iterable[Member], block: int, known: dict[str, TaoTransfer]) -> dict[str, dict[str, Any]]:
    """contract -> {"by": who uploaded its code, "from": the owner key that account got its first TAO from, "block"}; only contracts of which all of it is known and true. Shown on
    the page, decides nothing. known: the first TAO of these accounts, which never changes"""
    rows = list(members)
    if not (mine := [m for m in rows if m.sign in SIGNS]):
        return {}
    keys: dict[SubnetId, set[str]] = {}
    for m in rows:
        if m.cls is Cls.OWNER_KEY:
            keys.setdefault(m.sid, set()).add(m.coldkey)
    who: Mapping[str, str | None] = source.points.uploaders()
    used, out = source.points.account_reads(), {}
    for m in mine:
        if (up := who.get(m.coldkey)) is None or used.get(up) is not False:                       # in use before our TAO history: its first TAO is not known
            continue
        if up not in known and (got := [t for t in source.tao_transfers([up], 0, block) if t.dst == up != t.src and t.amount > 0]):
            known[up] = min(got, key=lambda t: (t.block, t.event_idx))
        if (first := known.get(up)) is not None and first.src in keys.get(m.sid, ()):
            out[m.coldkey] = {"by": up, "from": first.src, "block": first.block}
    return out
