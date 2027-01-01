"""The one data format of dtao-live (snapshot and live use the same). Every other module builds on it.

Amounts are whole rao (int) everywhere; floats exist only in Result values. Every fact carries its block. Nothing here reads a chain, a file or a
database. A field that could not be read is None and is named in `missing`: None never means 0."""
from __future__ import annotations

import enum
from abc import ABC, abstractmethod
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from .limits import mark

if TYPE_CHECKING:
    from .ledger import Ledger, Term

RAO = 10**9
BLOCKS_PER_DAY = 7200


class View(enum.StrEnum):
    """L = Tracing on (owner side incl. controlled wallets), K = Tracing off (owner keys only)."""
    L30 = "L30"
    L180 = "L180"
    K30 = "K30"
    K180 = "K180"

    @property
    def tracing(self) -> bool:
        return self.value[0] == "L"

    @property
    def days(self) -> int:
        return int(self.value[1:])


class Kind(enum.StrEnum):
    BUY = "buy"              # TAO -> alpha through the pool (incl. limit orders)
    SELL = "sell"            # alpha -> TAO through the pool (incl. a cross-subnet move out: a sale on the origin subnet)
    XFER_IN = "xfer_in"      # alpha received from another coldkey on the same subnet
    XFER_OUT = "xfer_out"    # alpha sent to another coldkey on the same subnet
    GAMMA_IN = "gamma_in"
    GAMMA_OUT = "gamma_out"
    UNRESOLVED = "unresolved"  # a leg without an amount: the scorer must treat the wallet's window as missing


class Cls(enum.StrEnum):
    OWNER_KEY = "owner_key"      # set K
    CONTROLLED = "controlled"    # set C
    PAID = "paid"                # paid directly by the owner side
    PASSED_ON = "passed_on"      # got owner alpha through other wallets
    ROUTER = "router"
    PENDING = "pending"          # a possible link that is not settled: a view whose grade it could change gets no score


@dataclass(frozen=True, slots=True)
class SubnetId:
    """A netuid is reused after a deregistration: every key carries the registration block."""
    netuid: int
    reg_block: int


@dataclass(frozen=True, slots=True)
class Move:
    sid: SubnetId
    block: int
    event_idx: int                 # index of the event in its block; (block, event_idx, coldkey, kind) is unique
    coldkey: str
    hotkey: str | None
    kind: Kind
    alpha: int | None              # rao, always >= 0; None only for UNRESOLVED
    tao: int | None                # rao through the pool; None for transfers
    peer: str | None = None        # the other coldkey of a transfer
    source: str = ""               # event name


@dataclass(frozen=True, slots=True)
class TaoTransfer:
    block: int
    event_idx: int
    src: str
    dst: str
    amount: int


@dataclass(frozen=True, slots=True)
class LockPoint:
    """Exact chain read of one lock at one block."""
    coldkey: str
    hotkey: str
    locked: int                    # total, incl. releasing
    releasing: int                 # the decaying part of `locked`
    pledged: int = 0               # the part of `locked` that backs a buy-long (Lending.BuyLongLockedCollateral); still locked, but not in the stake (RULES 10.21)


@dataclass(frozen=True, slots=True)
class WalletPoint:
    sid: SubnetId
    block: int
    coldkey: str
    alpha: int                     # exact stake over all hotkeys (StakeInfoRuntimeApi), locked part included
    locks: tuple[LockPoint, ...] = ()
    collateral: int = 0            # alpha pledged on loan (RULES 10.21)
    borrowed_tao: int = 0          # TAO its open longs took out of the pool and must pay back to close (rao)
    lent_alpha: int = 0            # alpha they took out with it, which goes back to the pool then
    miner_deposit: int | None = 0  # rao of `alpha` that it put down to register miners: its own, but it cannot be sold. None = not read

    @property
    def sellable(self) -> int:
        """rao it can sell: the stake without its locks and its miner deposit, and the free part of what it pledged in longs. Only where the deposit is known"""
        assert self.miner_deposit is not None
        locked, pledged = sum(x.locked for x in self.locks), sum(x.pledged for x in self.locks)
        return max(self.alpha - (locked - pledged) - self.miner_deposit, 0) + max(self.collateral - pledged, 0)

    def repay(self, pool: PoolPoint) -> int:
        """rao of its alpha that must be sold to pay the borrowed TAO back. The lock pledged in the collateral is not for sale"""
        return repay_alpha(self.borrowed_tao, self.collateral - sum(x.pledged for x in self.locks), pool.tao_in, pool.alpha_in)

    def holding(self, pool: PoolPoint) -> int:
        """rao that count for the 10% line: spot alpha, also what is pledged in a long, without the alpha bought on loan"""
        return self.alpha + self.collateral - self.repay(pool)


def repay_alpha(borrowed_tao: int, free: int, tao_in: int, alpha_in: int) -> int:
    """alpha to sell for `borrowed_tao` in the pool as it is now, each loan alone, at most the free part of its collateral"""
    free = max(free, 0)
    return 0 if not borrowed_tao else free if borrowed_tao >= tao_in else min(alpha_in * borrowed_tao // (tao_in - borrowed_tao), free)


LENT_UNKNOWN = "circulating alpha not known: the open longs of the subnet could not be read"
LENT_CASH = "circulating alpha not known: a cash long is open, and whose alpha that is, is not decided"      # the chain has them switched off (25 Dec 2026)


@dataclass(frozen=True, slots=True)
class PoolPoint:
    sid: SubnetId
    block: int
    tao_in: int
    alpha_in: int
    alpha_out: int
    alpha_burned: int
    protocol_alpha: int            # SubnetProtocolAlpha: alpha the chain bought; inside alpha_out, not circulating
    price_rao: int                 # rao of TAO per 1 alpha, from the chain's own price read
    lent_alpha: int | None = 0     # taken out of the pool by the open leveraged longs and owed back to it: inside alpha_out, held by nobody. None = not known
    repay_alpha: int | None = 0    # sum of WalletPoint.repay over all open buy-longs of the subnet. It does not circulate either. None = not known

    @property
    def circulating(self) -> int | None:
        """None = not known: the price still is, but no market cap and nothing that is a share of the circulating alpha"""
        return circulating_of({k: getattr(self, k) for k in ("alpha_out", "alpha_burned", "protocol_alpha", "lent_alpha", "repay_alpha")})

    @property
    def mcap(self) -> int | None:
        """rao of TAO; None = the price or the circulating alpha is not known"""
        return None if not self.price_rao or (x := self.circulating) is None else self.price_rao * x // RAO


def circulating_of(pool: Mapping[str, Any]) -> int | None:
    """of a pool as in the reads file. None = the alpha lent to longs, or what they must sell to pay back, is not known. An open buy-long counts as if it
    were closed: the alpha it bought with borrowed TAO goes back to the pool"""
    lent, repay = pool.get("lent_alpha", 0), pool.get("repay_alpha", 0)
    return None if lent is None or repay is None else pool["alpha_out"] - pool["alpha_burned"] - pool["protocol_alpha"] - lent - repay


@dataclass(frozen=True, slots=True)
class Hour:
    """the price of a subnet in one hour (price_chart.py)"""
    block: int                      # its last block, a multiple of 300
    price: int                      # rao per alpha after that block
    high: int
    high_at: int                    # the first block with that price
    low: int
    low_at: int


@dataclass(frozen=True, slots=True)
class Member:
    """One wallet's class on one subnet over a block range. Never overwritten: a change closes the row (to_block) and adds a new one."""
    sid: SubnetId
    coldkey: str
    cls: Cls
    from_block: int                # block of the act that made the link
    to_block: int | None = None
    sign: str = ""                 # control sign / 'direct_payment' / 'pass_on' / ... (names of rules/control_signs.py)
    evidence: tuple[tuple[int, int], ...] = ()   # (block, event_idx) of the acts
    source: str = ""               # 'H0' (seed), 'live', 'daily'


@dataclass(frozen=True, slots=True)
class DayPart:
    """Per subnet and day, for Owner cut lock and Core flow (the names in `parts` are those of cut.py)."""
    sid: SubnetId
    from_block: int
    to_block: int
    parts: Mapping[str, float | int | None]


class PoolPath(Protocol):
    """TAO in the pool of one subnet at any time (flow_path.py). Raises flow_path.PoolGap for what is not known"""
    def before(self, keys: Collection[tuple[int, int]]) -> Mapping[tuple[int, int], float]: ...      # (block, event_idx) of trades -> rao just before each
    def mean_inverse(self, a: int, b: int) -> float: ...                                             # mean of 1 / rao over (a, b]


@dataclass(frozen=True, slots=True)
class Act:
    """what the chain did to a lock. add, unlock: `amount` rao. end: the chain took `amount` of a pledged lock. lost: the locks of an hour or a day
    point showed `amount` less than the acts say. mode: 1 permanent, 0 releasing. move: `amount` went from `who` to `to` with a stake transfer. swap: the
    whole lock of the old key `who` went to `to`. paid: `who` became a payout contract, and what the owner side locked in it is miner pay (made by cut.side_locks, never stored).
    mode_to = is the lock of `to` permanent after a move or a swap; None = as its own acts say (after a swap: as it was)"""
    block: int
    idx: int
    kind: str
    who: str
    amount: float
    to: str | None = None
    mode_to: bool | None = None
    miner: bool | None = None                       # move: was `to` a registered miner there. Only releases up to 0.2.15 ask it; stored for the way back
    sure: bool = True                               # move, swap: is it known who got how much (LockMove.sure)


@dataclass(frozen=True, slots=True)
class LockMove:
    """a row of lock_move (db/015). kind: 0 stake transfer, 1 coldkey swap, 2 the lock was smaller than its acts say, 3 it was larger"""
    block: int
    idx: int
    netuid: int
    kind: int
    src: str
    dst: str | None
    alpha: int
    mode: bool | None = None
    miner: bool | None = None

    @property
    def sure(self) -> bool:
        """a lock that went along has the mode it has with the receiver. Without it the locks of the block did not say who got what: the amount is a guess that nothing may rest on"""
        return self.kind > 1 or not self.alpha or self.mode is not None

    def act(self) -> Act:
        kind = ("move", "swap", "lost")[self.kind]
        return Act(self.block, self.idx, kind, self.src, float(self.alpha), self.dst, self.mode, self.miner, self.sure)


@dataclass(frozen=True, slots=True)
class LockLife:
    """every act on the locks of a subnet since it was registered, up to the score block. bad = why a lock that moved is not known: then no view that needs it has a value"""
    acts: tuple[Act, ...] = ()
    last: Mapping[str, str] = field(default_factory=dict)              # contracts.final_keys
    bad: str | None = None
    more: Mapping[str, float] = field(default_factory=dict)            # wallet -> rao that the chain has locked beyond its acts
    every: tuple[Act, ...] = ()                                        # the acts also where no lock ever moved: the trail of the owner's alpha asks what of a wallet's stake is locked

    def party(self, ck: str) -> str:
        return self.last.get(ck, ck)


@dataclass(slots=True)
class Bundle:
    """Everything ONE subnet's score at ONE block needs. Every point has .block == block unless its field says 'start'."""
    sid: SubnetId
    block: int
    block_hash: str
    window_start: Mapping[int, int | None]          # days -> last block before the window (30 / 180; the activation block if later)
    owner_coldkey: str
    owner_hotkey: str
    pool: PoolPoint | None
    pool_start: Mapping[int, PoolPoint | None]      # exact pool at both window starts
    members: list[Member] = field(default_factory=list)           # valid at `block`, incl. previous owner keys that still count
    wallets: dict[str, WalletPoint] = field(default_factory=dict)  # owner side + every holder near 10% of circulating
    locks_on_owner: list[LockPoint] = field(default_factory=list)  # every lock on the owner hotkey (backers)
    excluded: dict[str, str] = field(default_factory=dict)        # coldkey -> reason (exchange, protocol account ...)
    moves: dict[str, list[Move]] = field(default_factory=dict)    # coldkey -> whole life since reg_block, sorted by (block, event_idx)
    day_parts: list[DayPart] = field(default_factory=list)
    missing: dict[str, str] = field(default_factory=dict)         # input name -> why; the checks that need it return None
    opened: int | None = None                                      # first block with trades, that of the owner's start call; the activation block (first emission) is the one after it
    transfer_tao: dict[tuple[int, int], int] = field(default_factory=dict)        # (block, event_idx) -> rao of TAO, by the chain, of payments with alpha that is followed (ledger.py) and of what a payout contract sent back
    extrinsics: Mapping[tuple[int, int], int | None] = field(default_factory=dict)     # (block, event_idx) of an alpha transfer -> its extrinsic, for the links of the page
    last_key: dict[str, str] = field(default_factory=dict)         # contracts.final_keys
    swaps: Sequence[tuple[int, str, str]] = ()                     # (block, old key, new key) of every coldkey swap up to the block
    path: PoolPath | None = None                                  # TAO in the pool at every trade; no value needs it any more
    ledgers: Mapping[bool, Ledger] = field(default_factory=dict)  # Tracing on or off -> the trail of the owner's alpha (ledger.py)
    retrace: Callable[[Sequence[Member]], Mapping[bool, Ledger]] | None = None        # the same with other links: what would a pending one change
    record: Callable[[Callable[[Any], Any]], Mapping[bool, Any]] | None = None         # the same walk once more, by another walker: for the files of the trail (trail_file.py)
    changes: Sequence[int] = ()                                    # blocks at which the owner changed without a coldkey swap, in order: what was before the last one is a former owner's (RULES 10.17)
    left: Sequence[Member] = ()                                    # the links of the former owners, as they ended at those blocks
    sides: Mapping[bool, Mapping[str, Sequence[Term]]] = field(default_factory=dict)  # Tracing on or off -> who was owner side from which block to which, former owners too
    exchanges: frozenset[str] = frozenset()                        # the listed exchanges (RULES 10.6): what goes there is a deposit, never miner pay
    lock_life: LockLife | None = None                             # every act on the locks of the subnet; without acts when no lock ever moved with a transfer; None = not given


@dataclass(slots=True)
class CheckValue:
    value: float | None
    grade: int | None                       # 0..10
    why_null: str | None = None
    as_of: int | None = None                # block, when it is not the bundle's block (H0 parts)
    rows: list[dict] = field(default_factory=list)   # the wallet rows behind it; their sum equals value's numerator
    parts: dict[str, float | None] = field(default_factory=dict)


@dataclass(slots=True)
class Result:
    sid: SubnetId
    view: View
    block: int
    grade: int | None                       # None = no score
    why_unrated: str | None
    lock: CheckValue
    rug: CheckValue
    cut: CheckValue
    flow: CheckValue
    core_flow: CheckValue
    price_rao: int | None = None
    mcap_rao: int | None = None
    rules: str = field(default_factory=mark)     # and the limits of the grades


class Source(ABC):
    """Where bundles come from. Step 1: FileSource (archive + one chain read set). Live: PgSource. Same scorer, same tests."""

    @abstractmethod
    def subnets(self, block: int) -> list[SubnetId]: ...

    @abstractmethod
    def bundle(self, sid: SubnetId, block: int) -> Bundle: ...

    @abstractmethod
    def moves(self, sid: SubnetId, coldkeys: Iterable[str] | None, lo: int, hi: int) -> list[Move]:
        """lo < block <= hi; coldkeys None = every wallet of the subnet."""

    @abstractmethod
    def tao_transfers(self, coldkeys: Iterable[str], lo: int, hi: int) -> list[TaoTransfer]: ...
