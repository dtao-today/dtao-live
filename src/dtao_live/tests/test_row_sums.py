"""checks.totals: the wallet rows of a check add up to its figure. A subnet of which they don't is taken out of the scores, so a new kind of row must be counted here too"""
from __future__ import annotations

import pytest

from dtao_live.checks import totals
from dtao_live.model import CheckValue, Result, SubnetId, View


def result(rows: list[dict], tao: float) -> dict[View, Result]:
    none = CheckValue(None, None, "x")
    return {View.L30: Result(SubnetId(1, 5), View.L30, 100, None, "x", none, none, none, CheckValue(-1.0, 3, rows=rows, parts={"tao": tao}), none)}


@pytest.mark.parametrize(("tao", "fine"), [(-16.5, True), (-10.0, False)])
def test_what_a_wallet_sent_to_exchanges_stands_beside_its_sales(tao, fine):
    """rehearsal of 28 Dec 2026: five subnets were taken out, because only the sales in the pool were added"""
    rows = [{"group": "owner_key", "tao": -2.0, "to_exchange": [{"tao": -1.5}, {"tao": -2.0}]}, {"group": "from_owner", "tao": -5.0, "to_exchange": []}, {"group": "from_owner", "tao": 0.0, "to_exchange": [{"tao": -3.0}]},
            {"group": "omitted_wallets", "tao": -3.0, "to_exchanges": -1.0}]
    assert (totals(result(rows, tao)) == []) is fine
