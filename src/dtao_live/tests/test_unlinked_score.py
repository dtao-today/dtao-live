"""the score without the large holders that have no link to the owner and no alpha from the owner, in live.json (`wo`)"""
from __future__ import annotations

from dtao_live.pages import score_rows


def result(rows, grade, got=()):
    """a view whose large holders make Rug risk; flow rows of these wallets with alpha from the owner"""
    big = sum(r["unlocked"] for r in rows)
    return {"grade": grade, "lock": {"value": 30.0}, "cut": {"value": 60.0, "parts": {}}, "flow": {"value": 0.0, "rows": [{"coldkey": ck, "group": "from_owner"} for ck in got]},
            "rug": {"value": 50.0, "rows": rows, "parts": {"alpha_in": 100_000.0, "unlocked": big, "tao_in": 1_000.0}}}


def test_only_an_unlinked_holder_makes_another_score():
    rows = [{"coldkey": "BIG", "group": "large_holder", "unlocked": 100_000.0}]
    on = result(rows, 1)
    assert score_rows.score_without_unlinked(on, frozenset()) in range(2, 11)
    got = result(rows, 1, got=("BIG",))
    assert score_rows.got_wallets(on, got) == {"BIG"} and score_rows.score_without_unlinked(on, score_rows.got_wallets(on, got)) == score_rows.score_without_unlinked(got, frozenset({"BIG"}))
    assert score_rows.score_without_unlinked(on | {"grade": None}, frozenset()) is None
    same = score_rows.score_without_unlinked(on, frozenset())
    assert score_rows.score_without_unlinked(on | {"grade": same}, frozenset()) is None, "the same score is not said twice"
