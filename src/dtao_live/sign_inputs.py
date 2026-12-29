"""What the control signs (signs.py) need beside events and miner reads. ONE place for every user: whoever runs the signs calls sign_inputs(), so the same wallet gets the same answer.

`tests` has no default on purpose: with every sign switched on, ordinary paid wallets were called controlled. No wallet is linked or left out by name
; the only list of names used here is the one of exchange wallets, which carry no sign. miner_facts.py brings facts of the chain about every miner. The list of exchanges
is exchanges.json (each with its public source); the other two are facts of the chain that bootstrap.py collects. An empty list stops the service: it never means "nobody"."""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .detect import Act
from . import past
from .miner_facts import FACTS, Facts
from .model import SubnetId
from .sign_subnet import SignInputs
from .owner_links import Change, Owners
from .payout_status import Judged, Span
from .reads import ss58
from .slow_price import SlowPrices

EVENT_SIGNS = frozenset({"repeat_owner_transfers", "first_tao"})      # looked for on new wallets; the payment routers are always looked for
EXCHANGES = Path(__file__).with_name("exchanges.json")
PACKED = FACTS / "known_wallets.json"


@dataclass(frozen=True, slots=True)
class Known:
    exchanges: frozenset[str]
    hubs: frozenset[str]                                # empty: there are no lists by name
    mined: Mapping[int, frozenset[str]]                 # netuid -> coldkeys that held a miner UID in the 180 days before the snapshot (10.12)
    owner_changes: tuple[Change, ...] = ()              # every SubnetOwnerChanged event before the live history of such events begins


def exchanges() -> frozenset[str]:
    return frozenset(e["coldkey"] for e in json.loads(EXCHANGES.read_text())["wallets"])


def exchange_names() -> dict[str, str]:
    return {e["coldkey"]: e["label"] for e in json.loads(EXCHANGES.read_text())["wallets"]}


def account(x: str) -> str:
    return ss58(bytes.fromhex(x.removeprefix("0x")))


def to_doc(k: Known) -> dict[str, Any]:
    return dict(exchanges=sorted(k.exchanges), hubs=sorted(k.hubs), mined={str(n): sorted(v) for n, v in sorted(k.mined.items())}, owner_changes=[list(c) for c in k.owner_changes])


def from_doc(d: Mapping[str, Any]) -> Known:
    return Known(frozenset(d["exchanges"]), frozenset(d["hubs"]), {int(n): frozenset(v) for n, v in d["mined"].items()},
                 tuple(Change(*c) for c in d["owner_changes"]))


def known() -> Known:
    """the lists of the bootstrap, with the exchanges of now"""
    if not PACKED.exists():
        raise SystemExit(f"STOP: {PACKED} is missing: run the bootstrap (INSTALL.md), or set DTAO_FACTS to its folder")
    k = replace(from_doc(json.loads(PACKED.read_text())), exchanges=exchanges())
    if not k.exchanges or not (k.mined and k.owner_changes) and past.short() is None:                    # in a few days nobody may have mined, or no subnet changed its owner
        raise SystemExit("STOP: the lists of exchanges, miners or owner changes are empty")
    return k


def sign_inputs(lists: Known, facts: Facts, sid: SubnetId, *, owners: Owners, slow_price: SlowPrices, alpha_from: Callable[[Iterable[str]], Mapping[str, Iterable[tuple[int, int, str]]]],
                acts_on: Callable[[Iterable[str]], Mapping[str, Mapping[int, int]]], tests: frozenset[str] | None, first_trade: Callable[[Iterable[str]], Mapping[str, Act]],
                accounts: Mapping[str, bool] | None, no_keys: frozenset[str] = frozenset(), contracts: frozenset[str] | None = None, contract_reads: Mapping[str, bool] | None = None,
                key_spans: Mapping[str, Sequence[Span]] | None = None, judged: Judged | None = None) -> SignInputs:
    """`facts` = miner_facts.load(); `owners` = owner_links.Owners of ALL subnets; `alpha_from`, `acts_on` = SignInputs, over all subnets; `tests` = the signs
    looked for on new wallets (None = all, for studies); `first_trade`, `accounts` = was the owner's TAO really the wallet's first act?"""
    return SignInputs(tests=tests, owners=owners, slow_price=slow_price.at, alpha_from=alpha_from, acts_on=acts_on,
                      exchanges=lists.exchanges, registered=facts.registered.get(sid, {}), big_miners=facts.big.get(sid, frozenset()), first_trade=first_trade, accounts=accounts, no_keys=no_keys, contracts=contracts,
                      contract_reads={} if contract_reads is None else contract_reads, key_spans=key_spans or {}, judged=judged)
