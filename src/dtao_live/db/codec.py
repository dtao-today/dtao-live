"""Chain event <-> compact row. Pure.

An Event is the shape events.py reads (the archive's own): {"name", "args" (list or camelCase dict), "extrinsicIndex", "eventIndex"}.
`from_chain` brings a node-decoded record into that shape; `encode` maps an Event to a Row (integer columns, no JSON for the common kinds);
`decode` gives the Event back. A name we do not know, or a known name with another layout, is kept raw and says which subnets it touches."""
from __future__ import annotations

import functools
import hashlib
import json
import re
from collections.abc import Sequence, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

Event = Mapping[str, Any]
S = "SubtensorModule."
COLUMNS = ("ck", "ck2", "hk", "hk2", "netuid", "netuid2", "amount", "amount2", "amount3")
ACCOUNTS = frozenset(COLUMNS[:4])
SMALLINT_MAX, INT_MAX = 32767, 2**31 - 1
EXTRA_IDX = 1_000_000        # idx of events loaded from a second folder for the same blocks: this + their place there (load_archive.py)

# list events: columns by position. dict events: field[:column]. '?' = may be missing. A field without a column goes to `extra`.
_LISTS = {
    S + "StakeAdded": "ck hk amount amount2 netuid amount3?", S + "StakeRemoved": "ck hk amount amount2 netuid amount3?",
    S + "StakeMoved": "ck hk netuid hk2 netuid2 amount", S + "StakeTransferred": "ck ck2 hk netuid netuid2 amount",
    S + "StakeSwapped": "ck hk netuid netuid2 amount", S + "AlphaBurned": "ck hk amount netuid", S + "AlphaRecycled": "ck hk amount netuid",
    S + "NeuronRegistered": "netuid =uid hk", S + "BulkNeuronsRegistered": "netuid =count", S + "NetworkAdded": "netuid =mechanism",
    S + "NetworkRemoved": "netuid", S + "SubnetOwnerHotkeySet": "netuid hk", S + "FirstEmissionBlockNumberSet": "netuid =block"}
_MSIG = "timepoint multisig:ck2 callHash"
_PROXY = "delegator:ck delegatee:ck2 proxyType delay"
_LONG_LOST = "who:ck netuid:netuid liftedTao:amount liftedAlpha:amount2 alphaKept? alphaRefunded? taoBurned?"
_LOCK = "coldkey:ck hotkey:hk netuid:netuid amount:amount"
_DICTS = {
    "Balances.Transfer": "from:ck to:ck2 amount:amount",
    S + "StakeAndHotkeyTransferred": "originColdkey:ck destinationColdkey:ck2 originHotkey:hk destinationHotkey:hk2 originNetuid:netuid "
                                     "destinationNetuid:netuid2 amount:amount",
    "LimitOrders.OrderExecuted": "orderId signer:ck netuid:netuid orderType amountIn:amount amountOut:amount2",
    S + "StakeLocked": _LOCK, S + "StakeUnlocked": _LOCK,
    S + "LockMoved": "coldkey:ck originHotkey:hk destinationHotkey:hk2 netuid:netuid",
    S + "PerpetualLockUpdated": "coldkey:ck netuid:netuid enabled",
    S + "CollateralLocked": "netuid:netuid hotkey:hk locked:amount totalLocked:amount2",
    "Lending.ShortRootCollateralLocked": "who:ck netuid:netuid hotkey:hk locked:amount",
    "Lending.ShortRootCollateralDrawn": "who:ck netuid:netuid hotkey:hk drawn:amount",
    S + "GammaMinted": "netuid:netuid coldkey:ck hotkey:hk spender? dailySpendCap? tao:amount alpha:amount2 value gamma",
    S + "GammaEmissionMinted": "netuid:netuid target:netuid2? coldkey:ck hotkey:hk alphaSold tao:amount alpha:amount2 value gamma",
    S + "ColdkeySwapped": "oldColdkey:ck newColdkey:ck2 swapCost?", S + "HotkeySwapped": "coldkey:ck oldHotkey:hk newHotkey:hk2",
    S + "HotkeySwappedOnSubnet": "coldkey:ck oldHotkey:hk newHotkey:hk2 netuid:netuid",
    S + "SubnetOwnerChanged": "netuid:netuid oldColdkey:ck newColdkey:ck2",
    S + "SubnetLeaseCreated": "beneficiary:ck leaseId netuid:netuid endBlock?", S + "SubnetLeaseTerminated": "beneficiary:ck netuid:netuid",
    S + "AddStakeBurn": "netuid:netuid hotkey:hk amount:amount alpha:amount2",
    S + "TransactionFeePaidWithAlpha": "who:ck netuid:netuid alphaFee:amount taoAmount:amount2",
    S + "AutoStakeAdded": "netuid:netuid destination:hk hotkey:hk2 owner:ck incentive:amount",
    S + "SubnetEmissionWeightsSet": "netuid:netuid weights",
    S + "IncentiveAlphaEmittedToMiners": "netuid:netuid emissions", S + "RootClaimed": "coldkey:ck tao:amount",
    S + "BasketDeposited": "hotkey:hk tao:amount shares:amount2",
    S + "BasketStakedIn": "hotkey:hk coldkey:ck tao:amount value:amount2 shares", S + "BasketClaimed": "hotkey:hk coldkey:ck tao:amount",
    S + "BasketRedeemed": "hotkey:hk coldkey:ck shares tao:amount remainingShares",
    S + "BasketSwapped": "hotkey:hk originNetuid:netuid destinationNetuid:netuid2 alphaSold:amount taoMid alphaBought:amount2",
    S + "BasketHoldingConverted": "hotkey:hk netuid:netuid tao:amount", S + "BasketAlphaWrittenOff": "hotkey:hk netuid:netuid alpha:amount",
    S + "BasketClaimDustSkipped": "hotkey:hk coldkey:ck rows forfeitedTaoEst:amount",
    S + "LendingBuyLongLockReduced": _LOCK,                          # since runtime 601: the chain sold a part of a pledged lock
    "Lending.BuyLongOpened": "who:ck netuid:netuid liftedTao:amount liftedAlpha:amount2 collateralLocked? alphaBought?",
    "Lending.BuyLongClosed": "who:ck netuid:netuid liftedTao:amount alphaSold:amount2 collateralReturned? interestBurned?",
    "Lending.BuyLongDefaulted": _LONG_LOST, "Lending.BuyLongExpired": _LONG_LOST,
    "Multisig.NewMultisig": "approving:ck multisig:ck2 callHash", "Multisig.MultisigApproval": "approving:ck " + _MSIG,
    "Multisig.MultisigExecuted": "approving:ck " + _MSIG + " result", "Multisig.MultisigCancelled": "cancelling:ck " + _MSIG,
    "Proxy.ProxyAdded": _PROXY, "Proxy.ProxyRemoved": _PROXY,
    "Proxy.PureCreated": "pure:ck who:ck2 proxyType disambiguationIndex"}

ARCHIVE_NAMES = frozenset({"Balances.Transfer", "Lending.ShortRootCollateralLocked", "LimitOrders.OrderExecuted"}
                          | {n for n in _DICTS if n.startswith(("Multisig.", "Proxy."))}
                          | {S + n for n in ("ColdkeySwapped CollateralLocked GammaEmissionMinted GammaMinted HotkeySwapped HotkeySwappedOnSubnet "
                                             "LockMoved PerpetualLockUpdated StakeAdded StakeAndHotkeyTransferred StakeLocked StakeMoved "
                                             "StakeRemoved StakeSwapped StakeTransferred StakeUnlocked").split()})
# kept raw, no alarm: they change no number a score uses (collateral is read from the chain's own maps at every score)
RAW_OK = frozenset({S + n for n in ("SubnetLeaseDividendsDistributed SubnetLeaseDividendSkipped SharePoolDenominatorReconciled "
                                    "AllBalanceUnstakedAndTransferredToNewColdkey TransferToggle "
                                    # gamma is an own unit: these move or burn it, no TAO and no alpha changes hands (only a mint does: GammaMinted)
                                    "GammaDeposited GammaDepositClosed GammaDepositDailySpendCapSet GammaDepositSpenderSet GammaMoved GammaSpendSkipped GammaSpent "
                                    "GammaTransferred GammaWithdrawn SubnetGammaEmissionSet "
                                    # the stake stays with its owner under the old hotkey; who sets weights for a hotkey; the pool's own tax (pools are read exactly); a preference
                                    "HotkeySwapStakeRetained MechWeightDelegateSet PoolLiquidityTaxed RejectStakingHotkeyGrowthUpdated").split()}) | {
    "LimitOrders.OrderApproved"}                          # a signer said yes; alpha and TAO move with OrderExecuted and the stake events beside it
RAW_OK_PALLETS = frozenset({"Lending"})
WATCHED_PALLETS = frozenset({"SubtensorModule", "LimitOrders", "Lending", "AlphaAssets", "Swap"})
# known at spec 472 and without effect on a score: dropped
IGNORED = frozenset({S + n for n in """ArbitrationPeriodExtended AutoParentDelegationEnabledSet AutoStakeDestinationSet AxonServed
    BatchCompletedWithErrors BatchWeightItemFailed BatchWeightsCompleted BetaBaselineStamped CRV3WeightsCommitted CRV3WeightsRevealed
    ColdkeySwapAnnounced ColdkeySwapCleared ColdkeySwapDisputed ColdkeySwapReset CommitRevealEnabled DelegateAdded DissolveNetworkScheduled
    EpochDeferred EpochSkipped EpochTriggered EvmKeyAssociated Faucet NetworkDissolveCleanupCompleted NetworkRegistrationCancelled
    NetworkRegistrationQueued PowRegistrationAllowed PrometheusServed RegistrationAllowed RejectLockedAlphaUpdated SetChildren
    SetChildrenScheduled SubnetIdentityRemoved Sudid SymbolUpdated TakeDecreased TakeIncreased TimelockedWeightsCommitted
    TimelockedWeightsRevealed VotingPowerTrackingDisableScheduled VotingPowerTrackingDisabled VotingPowerTrackingEnabled WeightsBatchRevealed
    WeightsCommitted WeightsRevealed StakerYieldSample HotkeyDisassociated SubnetOwnerRemark""".split()} | {f"LimitOrders.{n}" for n in ("OrderSkipped OrderCancelled GroupExecutionSummary "
                                                    "LimitOrdersPalletStatusChanged LinkedOutputRecorded LinkedOutputConsumed LinkedOutputPruned").split()})
_MATTERS = re.compile(r"Stake|Unstak|Lock|Alpha|Collateral|Gamma|Swap|Transfer|Order|Owner|Basket|Burn|Recycl|Network|Merge|Split")


class Field(NamedTuple):
    name: str
    column: str | None
    required: bool


@dataclass(frozen=True, slots=True)
class Layout:
    positional: bool
    fields: tuple[Field, ...]
    required: int


def _layout(text: str, positional: bool) -> Layout:
    fields = []
    for t in text.split():
        need, t = not t.endswith("?"), t.rstrip("?")
        if positional:
            fields.append(Field(t.lstrip("="), None if t.startswith("=") else t, need))
        else:
            name, _, col = t.partition(":")
            fields.append(Field(name, col or None, need))
    return Layout(positional, tuple(fields), sum(f.required for f in fields))


LAYOUTS = {n: _layout(t, True) for n, t in _LISTS.items()} | {n: _layout(t, False) for n, t in _DICTS.items()}


class LayoutError(ValueError):
    """The arguments of a known event do not have the known form."""


@dataclass(slots=True)
class Row:
    block: int
    idx: int
    xt: int | None
    name: str
    ck: bytes | None = None
    ck2: bytes | None = None
    hk: bytes | None = None
    hk2: bytes | None = None
    netuid: int | None = None
    netuid2: int | None = None
    amount: int | None = None
    amount2: int | None = None
    amount3: int | None = None
    extra: dict[str, Any] | None = None
    raw: str | None = None                    # why the event is kept raw; None = decoded

    def content(self) -> str:
        """canonical text without the index (sources may number events differently)"""
        cols = [None if (v := getattr(self, c)) is None else v.hex() if isinstance(v, bytes) else v for c in COLUMNS]
        return json.dumps([self.xt, self.name, *cols, self.extra], sort_keys=True, separators=(",", ":"))


def digest(rows: Iterable[Row]) -> bytes:
    """checksum of a block's (or range's) stored events, index included"""
    h = hashlib.sha256()
    for r in sorted(rows, key=lambda r: (r.block, r.idx)):
        h.update(f"{r.block}|{r.idx}|{r.content()}\n".encode())
    return h.digest()


# ---- values ---------------------------------------------------------------------------------------------------------------------------
@functools.lru_cache(maxsize=1 << 18)
def pubkey(x: str) -> bytes:
    if x.startswith("0x"):
        raw = bytes.fromhex(x[2:])
    else:
        from scalecodec.utils.ss58 import ss58_decode
        raw = bytes.fromhex(ss58_decode(x).removeprefix("0x"))
    if len(raw) != 32:
        raise LayoutError(f"not an account: {x[:70]!r}")
    return raw


def _whole(v: Any, top: int | None = None) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, str)):
        raise LayoutError(f"not a whole number: {str(v)[:60]!r}")
    n = int(v)
    if n < 0 or (top is not None and n > top):
        raise LayoutError(f"number out of range: {n}")
    return n


def _column(col: str, v: Any) -> Any:
    if col in ACCOUNTS:
        if not isinstance(v, str):
            raise LayoutError(f"{col}: not an account: {str(v)[:60]!r}")
        return pubkey(v)
    return _whole(v, SMALLINT_MAX if col.startswith("netuid") else None)


def tidy(v: Any) -> Any:
    """one form for both sources: digit strings -> int, enum {'__kind': 'X'} / {'X': ()} -> 'X', with a payload -> {'X': payload}"""
    if isinstance(v, str):
        return int(v) if v.isascii() and v.isdigit() else v.replace("\0", "")     # jsonb cannot hold NUL
    if isinstance(v, (list, tuple)):
        return [tidy(x) for x in v]
    if isinstance(v, bytes):
        return "0x" + v.hex()
    if isinstance(v, Mapping):
        if "__kind" in v:
            rest = {k: x for k, x in v.items() if k != "__kind"}
            return tidy({v["__kind"]: rest.get("value", rest)} if rest else v["__kind"])
        if len(v) == 1:
            (k, x), = v.items()
            if x is None or x == () or x == [] or x == {}:
                return k
        return {str(k): tidy(x) for k, x in v.items()}
    return v


def _camel(s: str) -> str:
    head, *rest = s.split("_")
    return head + "".join(p[:1].upper() + p[1:] for p in rest)


# ---- event <-> row ----------------------------------------------------------------------------------------------------------------------
def from_chain(i: int, record: Mapping[str, Any]) -> dict[str, Any]:
    """One record of System.Events as async-substrate-interface decodes it -> Event. `i` = its place in the block."""
    ev = record.get("event") or record
    attrs = ev.get("attributes", ev.get("attrs"))
    if attrs is None:
        attrs = []
    elif isinstance(attrs, Mapping):
        attrs = {_camel(str(k)): v for k, v in attrs.items()}
    elif not isinstance(attrs, (list, tuple)):
        attrs = [attrs]                                          # a one-field event may come without its list
    module, event = ev.get("module_id") or ev.get("module"), ev.get("event_id")
    if not module or not event:
        raise LayoutError("event record without pallet or name")
    return {"name": f"{module}.{event}", "args": attrs, "extrinsicIndex": record.get("extrinsic_idx"), "eventIndex": i}


def wanted(name: str) -> bool:
    """stored at all? Everything of a watched pallet that is not known to be harmless, and the listed names of other pallets."""
    if name in LAYOUTS:
        return True
    return name.split(".", 1)[0] in WATCHED_PALLETS and name not in IGNORED and not name.endswith("Set")


def encode(block: int, position: int, e: Event) -> Row:
    """Never raises for the content of an event: what does not fit is a raw Row with the reason."""
    given, xt = e.get("eventIndex"), e.get("extrinsicIndex")
    row = Row(block, position if given is None else int(given), None if xt is None else int(xt), str(e["name"]))
    layout = LAYOUTS.get(row.name)
    if layout is None:
        return _raw(row, e, "unknown event")
    try:
        _fill(row, layout, e["args"])
    except (LayoutError, ValueError, TypeError, KeyError) as why:
        return _raw(Row(block, row.idx, row.xt, row.name), e, f"layout: {why}")
    return row


def _fill(row: Row, layout: Layout, args: Any) -> None:
    if layout.positional and isinstance(args, (list, tuple)):
        if row.name in PRE_DTAO and len(args) == 2:            # StakeAdded(hotkey, amount) before subnets had a token
            row.hk, row.amount, row.extra = pubkey(args[0]), _whole(args[1]), {"pre_dtao": True}
            return
        if not layout.required <= len(args) <= len(layout.fields):
            raise LayoutError(f"{len(args)} arguments, expected {layout.required} to {len(layout.fields)}")
        given = {f.name: v for f, v in zip(layout.fields, args, strict=False)}
    elif not layout.positional and isinstance(args, Mapping):
        given = dict(args)
    else:
        raise LayoutError(f"arguments are a {type(args).__name__}")
    extra = {}
    for f in layout.fields:
        v = given.pop(f.name, None)
        if v is None:
            if f.required:
                raise LayoutError(f"no {f.name}")
        elif f.column:
            setattr(row, f.column, _column(f.column, v))
        else:
            extra[f.name] = tidy(v)
    if given:
        raise LayoutError(f"new fields {sorted(given)}")
    row.extra = extra or None


PRE_DTAO = frozenset({S + "StakeAdded", S + "StakeRemoved"})


def _raw(row: Row, e: Event, why: str) -> Row:
    args = tidy(e.get("args"))
    row.extra, row.raw = {"raw": args}, why
    nets = _netuids(args)
    row.netuid = nets[0] if nets else None
    row.netuid2 = nets[1] if len(nets) > 1 else None
    return row


def _netuids(x: Any) -> list[int]:
    """values of fields that are called netuid; a positional list does not say which number is one"""
    out: list[int] = []
    if isinstance(x, Mapping):
        for k, v in x.items():
            if str(k).lower().endswith("netuid") and isinstance(v, int) and v <= SMALLINT_MAX:
                out.append(v)
            else:
                out += _netuids(v)
    return sorted(set(out))


def decode(row: Row, account: Any = None) -> dict[str, Any]:
    """Row -> Event in the archive's shape. account(bytes) -> str, default 0x-hex."""
    acc = account or (lambda b: "0x" + b.hex())
    extra = row.extra or {}
    args: Any
    if "raw" in extra:
        args = extra["raw"]
    elif extra.get("pre_dtao"):
        args = [acc(row.hk), row.amount]
    else:
        layout = LAYOUTS[row.name]
        values = []
        for f in layout.fields:
            v = extra.get(f.name) if f.column is None else getattr(row, f.column)
            values.append(acc(v) if isinstance(v, bytes) else v)
        if layout.positional:
            args = values if values[-1] is not None else values[:-1]
        else:
            args = {f.name: v for f, v in zip(layout.fields, values, strict=True) if v is not None}
    return {"name": row.name, "args": args, "extrinsicIndex": row.xt, "eventIndex": row.idx}


# ---- what an unusual event means for the scores ------------------------------------------------------------------------------------------
class Trouble(NamedTuple):
    netuids: tuple[int, ...] | None           # None = cannot be determined: every subnet
    reason: str


_ACCOUNT = re.compile(r"0x[0-9a-fA-F]{64}|\b5[1-9A-HJ-NP-Za-km-z]{47}\b")
_NO_WALLET = re.compile(r"hotkey|hash$", re.I)            # 32 bytes under such a name are no wallet of an owner
_MONEY = re.compile(r"tao|alpha|stake|balance|amount|shares|paid|collateral|locked", re.I)
_SETTING = ("Set", "Updated", "Toggled")
VALUE_TYPES = ("TaoBalance", "AlphaBalance")


def carries_value(name: str, args: Any) -> bool:
    """can this unknown event change what a wallet holds or did? Yes when a wallet is in it (by the name of a field, or because a value is an account that is
    not called hotkey), when it has TAO or alpha, or when its own name sounds like it. A setting counts only with a wallet."""
    if isinstance(args, Mapping):
        keys = [k.lower() for k in _keys(args)]
        if any("coldkey" in k or k in ("who", "contributor", "account") for k in keys) or _wallets(args):
            return True
        return not name.endswith(_SETTING) and (any(_MONEY.search(k) for k in keys) or bool(_MATTERS.search(name.split(".", 1)[-1])))
    return not name.endswith(_SETTING) and (bool(_ACCOUNT.search(str(args))) or bool(_MATTERS.search(name)))


def _wallets(x: Any, key: str = "") -> bool:
    """is a value an account, under a name that is not a hotkey's or a hash's?"""
    if isinstance(x, Mapping):
        return any(_wallets(v, str(k)) for k, v in x.items())
    if isinstance(x, (list, tuple)):
        return any(_wallets(v, key) for v in x)
    return isinstance(x, str) and not _NO_WALLET.search(key) and bool(_ACCOUNT.fullmatch(x))


def _keys(x: Any) -> list[str]:
    if isinstance(x, Mapping):
        return [*map(str, x), *(k for v in x.values() for k in _keys(v))]
    return [k for v in x for k in _keys(v)] if isinstance(x, (list, tuple)) else []


def unhandled(name: str, fields: Sequence[tuple[str | None, str]]) -> str | None:
    """what an event of a new runtime would do that the code does not know (follower.py events). fields: (name, type name)"""
    if name in IGNORED or name in LAYOUTS or name in RAW_OK or name.split(".", 1)[0] not in WATCHED_PALLETS - RAW_OK_PALLETS:
        return None
    args = {n: "0x" + "0" * 64 if "AccountId" in t else 0 for n, t in fields if n} or ["0x" + "0" * 64 if "AccountId" in t else 0 for _n, t in fields]
    if carries_value(name, args):
        return "would stop scores"
    typed = any(v in t for _n, t in fields for v in VALUE_TYPES) and not name.endswith(_SETTING)
    return "has TAO or alpha in it, but the rule would not see it" if typed else None


def trouble(row: Row) -> Trouble | None:
    """None for a decoded event and for raw names that change no score."""
    if row.raw is None:
        return None
    known = row.name in LAYOUTS and not row.name.startswith("Lending.BuyLong")             # only a reason for a lock change: the locks are read from the chain
    if not known and (row.name in RAW_OK or row.name.split(".", 1)[0] in RAW_OK_PALLETS or not carries_value(row.name, (row.extra or {}).get("raw"))):
        return None
    nets = tuple(n for n in dict.fromkeys([row.netuid, row.netuid2, *_netuids((row.extra or {}).get("raw"))]) if n)       # the row itself keeps two at most
    return Trouble(nets or None, f"{row.name} at {row.block}-{row.idx}: {row.raw}")
