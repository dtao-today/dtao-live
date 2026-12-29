"""An owner change without a coldkey swap (RULES 10.16, 10.17): the former owner's alpha is followed on its own line. One who still holds today's owner hotkey is an owner key from the
change on (former_owner.py, row sign HOLDS); before it he is the former owner, and his buys of that time do not count. Every other owner key counts for its whole life (10.18 T-a)."""
from __future__ import annotations

import copy

import pytest

from dtao_live import ledger as L
from dtao_live.bundles import Reads
from dtao_live.events import GAMMA_KEY
from dtao_live.former_owner import HOLDS
from dtao_live.model import RAO, Cls, Kind, Member, Move, View
from dtao_live.score import flow_check
from dtao_live.tests.test_score_bundles import DOC, KEY, NEW, OLD, OWNER, SID

END = DOC["block"]
CHANGE = END - 10_000                      # inside both windows
FORMER, OTHER = OLD, NEW
BOTH = {FORMER: [L.Term(100, CHANGE, True), L.Term(CHANGE)], KEY: [L.Term(CHANGE)]}             # the change, and the former owner still holds the owner hotkey
GONE = {FORMER: [L.Term(100, CHANGE, True)], KEY: [L.Term(CHANGE)]}                              # the change, and he left
ONE = {FORMER: [L.Term(100)], KEY: [L.Term(100)]}                                                # both are keys of one owner


def mv(ck: str, kind: Kind, block: int, alpha: float, tao: float | None = None, peer: str | None = None, source: str = "") -> Move:
    return Move(SID, block, 1, ck, None, kind, round(alpha * RAO), None if tao is None else round(tao * RAO), peer, source)


def sent(src: str, dst: str, block: int, alpha: float) -> list[Move]:
    return [mv(src, Kind.XFER_OUT, block, alpha, peer=dst), mv(dst, Kind.XFER_IN, block, alpha, peer=src)]


def flow(moves: list[Move], *rows: Member, sign: str = HOLDS, to_block: int | None = None, terms: dict = BOTH, holds: float = 0, view: View = View.L30) -> dict:
    """the TAO of the lines. holds = what the former owner had at the change"""
    former = Member(SID, FORMER, Cls.OWNER_KEY, CHANGE, to_block, sign=sign)

    def source(_sid, cks, lo, hi):
        return [m for m in moves if m.coldkey in cks and lo < m.block <= hi]
    b = Reads(copy.deepcopy(DOC)).bundle(SID, [OWNER, *([former] if terms is not GONE else []), *rows], [], source)
    walked = L.walk(L.Feed(block=END, moves=lambda ck: [m for m in moves if m.coldkey == ck], terms=terms, again={FORMER: CHANGE} if terms is BOTH else {}, stake=lambda ck, _b: round(holds * RAO) if ck == FORMER else 0))
    b.ledgers = {False: walked, True: walked}
    p = flow_check(b, view).parts
    return {k: round(p[k], 6) for k in ("own", "tao_sold_by_former_owner", "tao_sold_by_others", "tao")}


def said(own: float, former: float, others: float) -> dict:
    return {"own": own, "tao_sold_by_former_owner": former, "tao_sold_by_others": others, "tao": own + former + others}


def test_its_trades_count_as_the_owner_sides_from_the_change_on_and_its_sales_before_on_the_line_of_the_former_owner() -> None:
    ms = [mv(FORMER, Kind.BUY, CHANGE - 2, 1, 30), mv(FORMER, Kind.SELL, CHANGE - 1, 1, 50), mv(FORMER, Kind.SELL, CHANGE, 1, 7), mv(FORMER, Kind.BUY, CHANGE + 5, 1, 2)]
    assert flow(ms) == flow(ms, view=View.K30) == said(-5, -50, 0)                               # the buy of 30 from before the change counts nowhere


def test_other_owner_keys_count_for_their_whole_life() -> None:
    ms = [mv(FORMER, Kind.SELL, CHANGE - 1, 1, 50), mv(KEY, Kind.SELL, CHANGE - 1, 1, 3)]
    assert flow(ms) == said(-3, -50, 0)
    assert flow(ms, sign="coldkey_swap", terms=ONE) == said(-53, 0, 0)
    assert flow(ms, Member(SID, FORMER, Cls.OWNER_KEY, 100), terms=ONE) == said(-53, 0, 0)       # it is an owner key by another row too


def test_the_cut_holds_at_a_block_before_the_row_was_closed() -> None:
    assert flow([mv(FORMER, Kind.SELL, CHANGE - 1, 1, 50)], to_block=END + 1) == said(0, -50, 0)


def test_what_it_sent_before_the_change_is_followed_like_what_it_sent_after() -> None:
    """60 before and 40 after, the receiver sells 100 for 100: he was the owner at both blocks"""
    ms = [*sent(FORMER, OTHER, CHANGE - 1, 60), *sent(FORMER, OTHER, CHANGE + 1, 40), mv(OTHER, Kind.SELL, END - 1, 100, 100)]
    assert flow(ms) == said(0, 0, -100)


def test_alpha_that_came_back_to_it_is_home_before_and_after_the_change() -> None:
    ms = [*sent(FORMER, OTHER, CHANGE - 50, 100), *sent(OTHER, FORMER, CHANGE - 20, 30), *sent(OTHER, FORMER, CHANGE + 20, 10), mv(OTHER, Kind.SELL, END - 1, 100, 100)]
    assert flow(ms) == said(0, 0, -60)


def test_what_todays_owner_sent_before_he_was_the_owner_starts_no_trail() -> None:
    ms = [*sent(KEY, OTHER, CHANGE - 50, 100), *sent(KEY, OTHER, CHANGE, 10), mv(OTHER, Kind.SELL, END - 1, 110, 110)]
    assert flow(ms) == said(0, 0, -10)


def test_a_former_owner_who_left_sells_what_he_had_at_the_change() -> None:
    """he had 100, sells 80 for 8 and, after buying 1,000, 40 for 4: 20 of the 40 are left of what he had"""
    ms = [mv(FORMER, Kind.SELL, CHANGE + 10, 80, 8), mv(FORMER, Kind.BUY, CHANGE + 20, 1000, 90), mv(FORMER, Kind.SELL, CHANGE + 30, 40, 4)]
    assert flow(ms, terms=GONE, holds=100) == said(0, -10, 0)


def test_gamma_belongs_to_the_subnet_and_is_not_cut() -> None:
    ms = [mv(GAMMA_KEY, Kind.GAMMA_IN, CHANGE - 1, 0, 9, source="GammaEmissionMinted")]
    assert flow(ms)["tao"] == pytest.approx(9)
