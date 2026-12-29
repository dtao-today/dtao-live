"""What the control signs of one subnet work on: the inputs, the histories and the growing owner side. Pure."""
from __future__ import annotations

import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from .detect import RULES, Act, Life, Links, MovesFn, Need, Swap, TaoFn, is_keyless
from .model import Kind, Member, Move, SubnetId, TaoTransfer
from .owner_links import Era, Owners, earlier_keys, same_party
from .payout_status import Judged, Span

_SIGNS_DIR = str(Path(__file__).resolve().parents[2] / "rules")
if _SIGNS_DIR not in sys.path:
    sys.path.append(_SIGNS_DIR)
import control_signs as CS  # noqa: E402

__all__ = ["CS", "OWN_ACTS", "RULES", "Sign", "SignInputs", "Subnet"]


@dataclass(frozen=True, slots=True)
class SignInputs:
    """what the events do not carry; None = not read"""
    registered: Mapping[str, int] | None = None                    # wallet -> block of its miner registration on the subnet soon after its first TAO (miner_facts.py)
    big_miners: frozenset[str] | None = None                       # wallets with a large part of the subnet's miner rewards (miner_facts.py)
    exchanges: frozenset[str] | None = None                        # never controlled
    tests: frozenset[str] | None = None                            # signs looked for on new wallets; None = all
    first_trade: Callable[[Iterable[str]], Mapping[str, Act]] | None = None   # wallet -> its first own stake act (trade or transfer out) on ANY subnet
    accounts: Mapping[str, bool] | None = None                     # wallet -> was the account in use (nonce or balance) where the TAO history begins?
    owners: Owners | None = None                                   # the owners of ALL subnets
    slow_price: Callable[[int, int, int], float | None] | None = None          # (netuid, its registration, block) -> slow_price.SlowPrices.at
    alpha_from: Callable[[Iterable[str]], Mapping[str, Iterable[tuple[int, int, str]]]] | None = None      # wallet -> (netuid, block, sender) of the alpha it got, all subnets
    acts_on: Callable[[Iterable[str]], Mapping[str, Mapping[int, int]]] | None = None        # wallet -> netuid -> block of its first own trade or transfer out
    contracts: frozenset[str] | None = None                        # every account that was ever seen with Contracts.ContractInfoOf (contract_values.py)
    contract_reads: Mapping[str, bool] = field(default_factory=dict)          # "coldkey|block" -> was it one at the block
    key_spans: Mapping[str, Sequence[Span]] = field(default_factory=dict)     # wallet -> when it was an owner key (PgSource.key_spans)
    judged: Judged | None = None                                   # kept between two searches
    no_keys: frozenset[str] = frozenset()                          # count as no owner keys from the start (PgSource.no_keys): what rests on their transfers ends


OWN_ACTS = (Kind.SELL, Kind.XFER_OUT, Kind.UNRESOLVED)


class Sign(NamedTuple):
    name: str
    block: int                                     # block of the act that completed the sign
    evidence: tuple[Act, ...]
    why: str


class Subnet:
    """one subnet's histories with one growing owner side"""

    def __init__(self, sid: SubnetId, hi: int, owner_keys: Iterable[str], routers: Iterable[str], swaps: Iterable[Swap],
                 miner_reads: Mapping[str, bool], moves: MovesFn, tao: TaoFn, x: SignInputs) -> None:
        self.sid, self.hi, self.x, self.reads = sid, hi, x, miner_reads
        self.keys, self.routers, self.swaps = frozenset(owner_keys), frozenset(routers), tuple(swaps)
        self.life, self._tao, self._moves = Life(sid, moves, hi), tao, moves
        self.side: set[str] = set(self.keys | self.routers)
        self.into: dict[str, list[TaoTransfer]] = {}           # wallet -> TAO it received
        self.sent: dict[str, list[TaoTransfer]] = {}           # owner-side wallet -> TAO it sent
        self.needs: set[Need] = set()
        self.unsettled: dict[str, set[str]] = defaultdict(set)  # wallet -> signs that could not be decided
        self.held: dict[str, str] = {}                          # controlled wallet of the members -> its recorded sign
        self.was_router: Mapping[str, Member] = {}              # the open ROUTER rows
        self.shown: set[str] = set()                            # those among them whose row was made or tested under this rule
        self.acts: Mapping[str, tuple[Act, ...]] = {}           # their recorded transactions
        self.began: Mapping[str, int] = {}                      # from which block they, and the routers, are linked by their row
        self.lost: set[str] = set()                             # wallets that were controlled here once and are not now
        self.kept: dict[str, str] = {}                          # held, and it stays without a sign shown now -> why
        self.asked: set[Need] = set()                           # the reads that would decide those
        self.payouts: frozenset[str] = frozenset()              # the payout contracts: among the routers here
        self.two_owners: set[str] = set()                       # they carry a sign, and a second owner makes them paid wallets
        self.swaps_read = True
        self.active_on: dict[str, list[tuple[int, int]]] = {}  # wallet -> (netuid, block of its first own act there)
        self.second: dict[str, Era | str | None] = {}           # wallet -> its second owner; None = it has none; a text = why that is open
        self.barred = same_party(x.exchanges or (), self.swaps)      # they carry no sign at all
        self.swap_rows = [(x.block, x.old, x.new) for x in self.swaps]
        self.swapped = {k for _, a, b in self.swap_rows for k in (a, b)}
        self.known_to: dict[str, int] = {}                      # wallet -> it is looked at as if no later swap had happened (detect_signs._sign)
        self.grow(())

    def add_routers(self, more: Iterable[str]) -> None:
        self.routers |= frozenset(more)
        self.grow(self.routers)

    def grow(self, more: Iterable[str]) -> None:
        self.side |= set(more)
        self.links = Links(self.life, self.side, self.routers & self.side, self.swaps, self.reads)

    # ---- histories
    def load_tao(self, senders: Iterable[str], receivers: Iterable[str]) -> None:
        out, into = sorted(set(senders) - self.sent.keys()), sorted(set(receivers) - self.into.keys())
        want = sorted({*out, *into})
        if not want:
            return
        self.sent.update({k: [] for k in out})
        self.into.update({k: [] for k in into})
        new_out, new_in = set(out), set(into)
        for t in sorted(self._tao(want, 0, self.hi), key=lambda t: (t.block, t.event_idx)):
            if t.src == t.dst or t.amount <= 0:
                continue
            if t.src in new_out:
                self.sent[t.src].append(t)
            if t.dst in new_in:
                self.into[t.dst].append(t)

    def receivers(self) -> set[str]:
        """wallets the owner side sent alpha on this subnet, not on the owner side"""
        return {w for w in self.life.payees(self.side) if w not in self.side and not is_keyless(w)}

    def tao_receivers(self, active: Callable[[Iterable[str]], set[str]]) -> set[str]:
        self.load_tao(self.side - self.routers, ())
        got = {t.dst for k in self.side - self.routers for t in self.sent[k]} - self.side
        return active(w for w in got if not is_keyless(w))

    def windows(self, w: str) -> dict[str, int | None]:
        """the keys whose history is this wallet's (10.18) -> the block it ends: the keys it was swapped from, up to their last swap, and itself. A swap
        moves the whole holding without a transfer event, so alpha an earlier key bought came in too."""
        if w not in self.swapped:
            return {w: None}
        to = self.known_to.get(w, self.hi)
        return {old: block for block, old in earlier_keys([x for x in self.swap_rows if x[0] <= to], w)} | {w: None}

    def moves_of(self, w: str) -> list[Move]:
        win = self.windows(w)
        self.life.load(win)
        got = [m for k, end in win.items() for m in self.life.of(k) if (end is None or m.block <= end) and m.peer not in win]
        return sorted(got, key=lambda m: (m.block, m.event_idx))

    def reads_of(self, w: str) -> Mapping[str, bool]:
        """the miner reads with those of its other keys under its own name (the rule function asks for one wallet)"""
        nu, others = self.sid.netuid, self.windows(w).keys() - {w}
        if not others:
            return self.reads
        extra = {}
        for m in self.moves_of(w):
            v = self.reads.get(f"{nu}|{m.coldkey}|{m.block}") if m.coldkey in others else None
            if v is not None:
                extra[f"{nu}|{w}|{m.block}"] = v
        return {**self.reads, **extra}

    def owner_alpha(self, w: str) -> list[Move]:
        """every alpha transfer from the owner side to it, payouts to a registered miner included; router payouts are not"""
        return [m for m in self.moves_of(w) if m.kind is Kind.XFER_IN and m.peer in self.side and m.peer not in self.routers and (m.alpha or 0) > 0]
