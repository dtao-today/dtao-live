"""the rule book in the package is the one of this code"""
from __future__ import annotations

import re
from pathlib import Path

from dtao_live.contracts import SIGNS, WALLETS
from dtao_live.detect_signs import RULES_NOW
from dtao_live.score import net_pct

BOOK = re.sub(r"\s+", " ", (Path(__file__).parents[1] / "RULES_FINAL_7_0.md").read_text(encoding="utf-8"))


def test_the_book_and_the_code_have_one_version():
    from dtao_live.limits import RULES_VERSION
    assert BOOK.startswith(f"# The rules, version {RULES_VERSION} ")


def test_the_flow_formula_is_the_final_one_and_the_code_s():
    assert "100 x ((1 + n / T)^2 − 1)" in BOOK and "100 x ((T / (T + s))^2 − 1)" in BOOK
    for gone in ("pool of its own moment", "compounded average month", "(1 + window)^(30 / days)", "product of (1 + row)"):
        assert gone not in BOOK, gone
    assert net_pct(100, 1000) == 100 * ((1 + 100 / 1000) ** 2 - 1) and round(net_pct(-100, 1000), 9) == round(100 * ((1000 / 1100) ** 2 - 1), 9)


def test_the_book_has_what_run19_adds():
    assert "90%" in BOOK and re.search(r"miner(s)?['’]? (registration )?(deposit|collateral)", BOOK)


def test_the_book_has_only_the_signs_of_the_code():
    assert RULES_NOW - SIGNS == {"first_tao", "repeat_owner_transfers", "payout_router", "coldkey_swap"}
    assert "one rule set for every wallet, old and new. All signs are in 10.22" in BOOK
    older = BOOK[BOOK.index("## 9. Older control signs"):][:400]
    assert older.startswith("## 9. Older control signs Gone") and "Forwarding collector**: gone as a sign" in BOOK


def test_the_book_has_the_rule_for_contracts_of_the_code():
    assert "(an account with `Contracts.ContractInfoOf`) that a payment router of the subnet pays into is on the owner side by that alone" in BOOK
    assert f"alpha to {WALLETS} or more different outside wallets it is a payout contract, from the block of that {WALLETS}th payout on and for good" in BOOK
    assert "Rules and grades use data of the Bittensor chain only, never of a chain an owner controls" in BOOK
    for gone in ("the contract it pays through", "Today only SN75 has one", "half or more of all alpha it ever sent out to,"):
        assert gone not in BOOK, gone
