"""One wallet, many keys (RULES 10.3.1, 10.3.2): from a coldkey swap on the old and the new key are one wallet, also when the old address is used again; before it they were two. The one place
that says whose an address is. Pure."""
from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import NamedTuple

from .model import WalletPoint

At = tuple[int, int]                                                 # (block, place in the block)
END: At = (1 << 62, 0)


class Step(NamedTuple):
    """at this swap the wallet named `old` until then goes on as `new`"""
    block: int
    idx: int
    old: str
    new: str


class Wallets:
    """a wallet is named by the key it was swapped to last. swaps = (block, place in the block, old key, new key), in the order of the chain"""

    def __init__(self, swaps: Iterable[tuple[int, int, str, str]]):
        self.steps: list[Step] = []
        self._names: dict[str, list[tuple[At, str]]] = {}            # address -> (swap, the name of its wallet behind it), in order
        self._keys: dict[str, set[str]] = {}                         # name -> every address that ever stood under it
        now: dict[str, set[str]] = {}                                # name -> the addresses of the wallet
        for block, idx, old, new in swaps:
            a, b = self.at(old), self.at(new)
            name = new if a == b else b                              # a key that was swapped away before is a part of another wallet: the two are one now
            if old == new or a == name:
                continue
            both = now.pop(a, {a}) | now.pop(name, {name})
            now[name] = both
            self.steps.append(Step(block, idx, a, name))
            for k in both:
                if self.at(k) != name:
                    self._names.setdefault(k, []).append(((block, idx), name))
                    self._keys.setdefault(name, set()).add(k)

    def __contains__(self, address: str) -> bool:
        return address in self._names

    def at(self, address: str, at: At = END) -> str:
        """the wallet this address belongs to at an event: behind the swaps before it"""
        names = self._names.get(address)
        return address if names is None or not (n := bisect_left(names, at, key=lambda x: x[0])) else names[n - 1][1]

    def others(self, name: str) -> set[str]:
        """the other addresses whose acts can stand under this name"""
        return self._keys.get(name, set()) - {name}

    def group(self, address: str, at: At = END) -> list[str]:
        """every address that is one wallet with this one at an event, the name first"""
        name = self.at(address, at)
        return [name, *sorted(k for k in self.others(name) if self.at(k, at) == name)]

    def addresses(self) -> set[str]:
        """every address that took part in a swap"""
        return {*self._names, *self._keys}

    def last(self) -> dict[str, str]:
        """every address that took part in a swap -> the name of its wallet today"""
        return {k: self.at(k) for k in self.addresses()}


def wallets_of(swaps: Iterable[tuple[int, str, str]]) -> Wallets:
    """the same from (block, old key, new key), in the order of the chain"""
    return Wallets((block, i, old, new) for i, (block, old, new) in enumerate(sorted(swaps, key=lambda x: x[0])))


def joined_points(points: Mapping[str, WalletPoint], last: Mapping[str, str], apart: Iterable[str] = ()) -> dict[str, WalletPoint]:
    """what a wallet holds under all its addresses, as one. apart: the owner side, whose addresses count each by itself"""
    out, apart = dict(points), set(apart)
    for ck, p in points.items():
        if (name := last.get(ck, ck)) != ck and ck not in apart and name not in apart and (p.alpha or p.collateral or p.locks):
            q = out.get(name)
            out[name] = replace(p, coldkey=name) if q is None else replace(
                q, alpha=q.alpha + p.alpha, locks=(*q.locks, *p.locks), collateral=q.collateral + p.collateral, borrowed_tao=q.borrowed_tao + p.borrowed_tao, lent_alpha=q.lent_alpha + p.lent_alpha,
                miner_deposit=None if q.miner_deposit is None or p.miner_deposit is None else q.miner_deposit + p.miner_deposit)
            del out[ck]
    return out
