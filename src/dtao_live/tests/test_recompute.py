"""recompute.py without a database: the list of wallets"""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from dtao_live import recompute as R
from dtao_live.model import Cls, SubnetId


def test_a_list_with_a_class_the_rules_do_not_have_is_refused() -> None:
    assert R.listed([["a", "controlled"], ["b", "router"], ["c", "other"]]) == [("a", "controlled"), ("b", "router"), ("c", "other")]
    with pytest.raises(ValueError, match="no such class of a wallet: paid, passed_on"):
        R.listed([["a", "paid"], ["b", "passed_on"], ["c", "other"]])


def test_the_owners_keys_controlled_wallets_and_routers_are_the_owner_side(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    class Doc:
        def __init__(self, _doc: object) -> None: ...

        def bundle(self, sid: SubnetId, rows: list, *_a: object) -> str:
            seen.update({m.coldkey: m.cls for m in rows})
            return "bundle"
    monkeypatch.setattr(R, "Reads", Doc)
    monkeypatch.setattr(R, "to_json", lambda _st: {})
    st = NS(subnets={7: NS(owner_coldkey="own", hotkey_coldkey="own", sid=SubnetId(7, 5))}, near={}, block=9)
    assert R.from_state(st, 7, [("own", "controlled"), ("c", "controlled"), ("r", "router"), ("x", "other"), ("old", "owner_key")]) == "bundle"
    assert seen == {"own": Cls.OWNER_KEY, "old": Cls.OWNER_KEY, "c": Cls.CONTROLLED, "r": Cls.ROUTER} and "x" in st.near[7]


def test_a_further_key_of_the_owner_is_named_or_asked_for() -> None:
    st = NS(subnets={51: NS(owner_coldkey="new", hotkey_coldkey="hot")})
    none, hint = R.owner_keys(st, 51, [("new", "owner_key"), ("c", "controlled")])
    assert none == "owner's wallets: hot, new (the chain names them), none (from the list)"
    assert hint.startswith("CHECK: ") and "add it to the list as owner_key" in hint
    assert R.owner_keys(st, 51, [("old", "owner_key")])[0] == "owner's wallets: hot, new (the chain names them), old (from the list)"
