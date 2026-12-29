"""Every storage key the code asks a node for must have the hashes the real chain names for its map (chain_forms.json). The nodes of the tests answer whatever key the code makes, so a wrong one is
found nowhere else: until 0.2.15 the names of the subnets were asked with the bare number, and every answer was empty."""
from __future__ import annotations

import hashlib
import json
from typing import Any

import xxhash

from dtao_live import chain_form, reads

FORMS = json.loads(chain_form.FORMS.read_text())["forms"]
MAPS = {reads.prefix(*n.split(".")): (n, f) for n, f in FORMS.items() if "." in n and not n.startswith("api:")}
HASHES = {"Identity": lambda _b: b"", "Twox64Concat": lambda b: xxhash.xxh64(b, seed=0).intdigest().to_bytes(8, "little"), "Blake2_128Concat": lambda b: hashlib.blake2b(b, digest_size=16).digest()}
wrong: list[str] = []


def _size(kind: Any) -> int:
    return 32 if kind == "account" or isinstance(kind, list) and kind[:1] == ["array"] else {"u16": 2, "u32": 4, "u64": 8}[kind]


def fits(key: str, whole: bool = True) -> bool:
    """whole = False: the first part of a key is enough (a list of all keys below it)"""
    if (known := MAPS.get(key[:66])) is None:
        return True
    raw, hashers, kinds = bytes.fromhex(key[66:]), known[1].get("hashers", []), known[1].get("key")
    for name, kind in zip(hashers, kinds if len(hashers) > 1 else [kinds] * len(hashers), strict=True):
        if not raw:
            return not whole
        size, head = _size(kind), len(HASHES[name](b""))
        value = raw[head:head + size]
        if len(value) != size or raw[:head] != HASHES[name](value):
            return False
        raw = raw[head + size:]
    return not raw


def _note(key: str, whole: bool = True) -> None:
    if not fits(key, whole):
        wrong.append(f"{MAPS[key[:66]][0]}: {key}")


def watch() -> None:
    batch, rpc = reads.PinnedReader._batch, reads.Link.rpc

    def _batch(self: Any, part: Any, *a: Any, **k: Any) -> Any:
        for key in part:
            _note(key)
        return batch(self, part, *a, **k)

    def _rpc(self: Any, what: Any, method: str, params: Any, *a: Any, **k: Any) -> Any:
        if method in ("state_getStorage", "state_getKeysPaged"):
            _note(params[0], method == "state_getStorage")
        return rpc(self, what, method, params, *a, **k)
    reads.PinnedReader._batch, reads.Link.rpc = _batch, _rpc  # type: ignore[method-assign]
