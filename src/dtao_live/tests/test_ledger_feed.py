"""ledger_feed.py: who was owner side from which block to which, and the answers that events alone do not give, from the file of the release, the stored events and chain reads"""
from __future__ import annotations

from types import SimpleNamespace as NS
from typing import Any


from dtao_live import ledger_feed as LF
from dtao_live.contracts import CONTRACT, PAYOUT
from dtao_live.ledger import Term, joined
from dtao_live.model import RAO, Cls, DayPart, Kind, Member, Move, SubnetId
from dtao_live.owner_links import Change, Era, Owners, Seen
from dtao_live.owner_trail import Trail

SID = SubnetId(7, 50)
FACTS_TO, FULL = 1_000_000, 500_000


def trail(**more: Any) -> Trail:
    has: dict[str, Any] = {"full_from": FULL, "facts_to": FACTS_TO, "rewards_from": FACTS_TO - 216_001, "rewards_to": FACTS_TO - 100, "facts": {(7, "m", 600_000): (5 * RAO, True)},
                           "rewards": {7: [(FACTS_TO - 200_000, [9, 4]), (FACTS_TO - 150, [0, 6])]}, "holders": {(7, "old hot"): [(1, 60, FACTS_TO - 190_000)], (7, "hot"): [(1, FACTS_TO - 190_000, None)]},
                           "stakes": {(7, "left", 700_000): 77}, "pools": {(7, 700_000): (10, 20)}, "linked": {}, "former": {}}
    return Trail(**(has | more))


def answers(own: dict[tuple[str, int], list[str]] | None = None, rewards: list | None = None, came: list | None = None, known: dict | None = None, **more: Any) -> LF.Answers:
    def read(ask: LF.Ask) -> Any | None:
        return (own or {}).get((ask.coldkey, ask.block))
    return LF.Answers(trail(**more), SID, lambda lo, hi: [x for x in rewards or [] if lo < x[0] <= hi], lambda: came or [], read, {} if known is None else known)


# ---------------------------------------------------------------- miners
def test_up_to_the_end_of_the_file_the_file_answers_and_a_transfer_it_does_not_name_went_to_no_miner():
    a = answers()
    assert a.had_uid("m", 600_000) and a.mined("m", 600_000) == 5 * RAO and not a.had_uid("other", 600_000) and a.mined("other", 600_000) == 0
    assert a.mined("m", FULL - 1) is None and not a.asks                 # before the reward events cover 30 days the UID alone decides
    assert a.stake("left", 700_000) == 77 and a.pool(700_000) == (10, 20) and not a.asks


def test_behind_the_file_events_and_one_read_of_the_wallets_hotkeys_answer():
    """the last rewards of the file and the first of the stored events lie in the same 30 days: none is missed, none counts twice"""
    b = FACTS_TO + 1_000
    rewards = [(FACTS_TO - 150, [0, 1_000]), (FACTS_TO - 100, [0, 1_000]), (FACTS_TO - 99, [0, 7]), (FACTS_TO + 500, [0, 8]), (b, [0, 1_000])]        # the first two are in the file's range, the last is of the block itself
    a = answers({("w", b): ["hot"]}, rewards)
    assert a.had_uid("w", b) and a.mined("w", b) == 6 + 7 + 8 and not a.asks
    a = answers({("w", b): ["old hot", "hot"]}, rewards)
    assert a.mined("w", b) == 4 + 6 + 7 + 8                               # with the hotkey that held the UID before
    late = FACTS_TO + 16_200                                              # the reward of 200,000 blocks before the end of the file is exactly 216,200 blocks back
    assert answers({("w", late): ["old hot", "hot"]}, rewards).mined("w", late) == 6 + 7 + 8 + 1_000


def test_a_registration_and_a_hotkey_swap_after_the_file_change_who_holds_the_uid():
    b = FACTS_TO + 1_000
    came = [LF.Came(FACTS_TO + 200, "next", uid=1), LF.Came(FACTS_TO + 400, "last", old="next"), LF.Came(FACTS_TO - 190_000, "hot", uid=1)]              # the last one is in the file already
    rewards = [(FACTS_TO + 200, [0, 1]), (FACTS_TO + 201, [0, 2]), (FACTS_TO + 400, [0, 3]), (FACTS_TO + 401, [0, 4])]
    got = {hk: answers({("w", b): [hk]}, rewards, came) for hk in ("hot", "next", "last")}
    assert {hk: a.mined("w", b) for hk, a in got.items()} == {"hot": 6 + 1, "next": 2 + 3, "last": 4}                        # a new holder has no reward of the block it came in
    assert [a.had_uid("w", b) for a in got.values()] == [False, False, True]


def test_a_hotkey_that_registers_and_is_swapped_in_the_same_block_hands_its_uid_on():
    """SN61, block 9,813,838 and five more. The order of the events counts: a hotkey swapped away can register again in that block"""
    at, b = FACTS_TO + 200, FACTS_TO + 1_000
    came = [LF.Came(at, "last", old="next", idx=5), LF.Came(at, "next", uid=1, idx=4), LF.Came(at, "next", uid=3, idx=6)]
    a = answers({("w", b): ["last"], ("v", b): ["next"], ("u", b): ["hot"]}, [(at, [0, 9, 0, 9]), (at + 1, [0, 2, 0, 5])], came)
    assert [(a.had_uid(ck, b), a.mined(ck, b)) for ck in "wvu"] == [(True, 2), (True, 5), (False, 6 + 9)]
    a = answers({("w", b): ["hot"], ("v", b): ["else"]}, came=[LF.Came(FACTS_TO - 195_000, "else", old="hot")])
    assert a.had_uid("w", b) and not a.had_uid("v", b), "a swap from before it got the UID that the file names"


def test_what_the_chain_held_back_from_a_former_owner_is_no_miner_reward():
    """his own hotkey earned while he was the owner, and once more after it"""
    b, rewards = FACTS_TO + 1_000, [(FACTS_TO + 100, [0, 8]), (FACTS_TO + 500, [0, 8]), (FACTS_TO + 600, [0, 3])]
    a = answers({("w", b): ["hot"], ("v", b): ["hot"]}, rewards)
    a.eras = [Era(7, 50, 50, FACTS_TO + 500, frozenset({"w"})), Era(7, 50, FACTS_TO + 500, None, frozenset({"new"}))]
    assert a.mined("w", b) == 3 and a.mined("v", b) == 6 + 8 + 8 + 3
    a.named = {"hot": [(50, FACTS_TO + 100), (FACTS_TO + 500, None)]}                    # the owner hotkey itself, whoever holds it: (since, until]
    a.known.clear()
    assert a.mined("v", b) == 8


def test_what_is_not_read_yet_is_asked_for_and_never_kept():
    known: dict = {}
    a = answers(known=known)
    b = FACTS_TO + 5
    a.had_uid("w", b), a.mined("w", b), a.stake("w", b), a.pool(b)
    assert a.asks == {LF.Ask("own", 7, "w", b), LF.Ask("stake", 7, "w", b), LF.Ask("pool", 7, "", b)} and not known
    a = answers({("w", b): ["hot"]}, known=known)
    assert a.mined("w", b) == 6 and known == {(7, "w", b): 6} and answers(known=known).mined("w", b) == 6                    # the events before a block are over: asked once


# ---------------------------------------------------------------- the owner side
def row(ck: str, cls: Cls, a: int, b: int | None = None) -> Member:
    return Member(SID, ck, cls, a, b)


def test_a_linked_wallet_counts_with_tracing_on_from_its_act_on_and_not_before_todays_owner():
    owner = {"key": [Term(200)]}
    rows = [row("c", Cls.CONTROLLED, 300), row("early", Cls.CONTROLLED, 100), row("r", Cls.ROUTER, 250), row("p", Cls.PENDING, 260)]
    assert LF.view_terms(owner, rows, {200}, 200, False) == owner
    assert LF.view_terms(owner, rows, {200}, 200, True) == owner | {"c": [Term(300)], "early": [Term(200)], "r": [Term(250)]}


def test_a_link_that_ended_was_never_one_but_a_former_owners_leaves_with_him():
    """way B: another wallet from the start. So what it sent while the link stood carries the owner's part only, and nothing it bought or mined is followed"""
    rows = [row("mistake", Cls.CONTROLLED, 100, 150), row("his", Cls.CONTROLLED, 100, 200)]
    assert LF.view_terms({}, rows, {200}, 200, True) == {"his": [Term(100, 200, True)]}


def test_a_router_is_one_from_its_sign_on_and_a_contract_behind_the_payout_to_its_tenth_wallet():
    """a contract that meets the sign of a router as well is a contract"""
    act = ((100, 1), (900, 4))
    rows = [row("r", Cls.ROUTER, 700), row("x", Cls.ROUTER, 100), Member(SID, "x", Cls.CONTROLLED, 100, None, PAYOUT, act), Member(SID, "y", Cls.CONTROLLED, 100, None, CONTRACT, act[:1])]
    assert LF.routers_of(rows) == {"r": 700} and LF.contracts_of(rows) == {"x": (900, 4)}


def feed(changes: list[Change], **more: Any) -> LF.LedgerFeed:
    source = NS(swaps=lambda _b: [], owners=lambda _now, swaps, hi, before: Owners([Seen(7, 50, hi, changes[-1].new if changes else "a")], [*changes, *before], swaps, hi))
    return LF.LedgerFeed(source, (), (), trail(**more), lambda _a: None)  # type: ignore[arg-type]


def test_an_owner_change_is_found_in_the_stored_events_and_one_the_release_knows_has_its_days_there():
    first, second = Change(500, 7, "a", "b"), Change(9_000, 7, "b", "c")
    assert feed([]).changes(SID, 10_000, {}) == [] and feed([first, second]).changes(SID, 10_000, {}) == [500, 9_000]
    known = {SID: (DayPart(SID, 300, 499, {}),)}
    assert feed([first, second], former=known).changes(SID, 10_000, {}) == [9_000] and feed([first], former=known).changes(SID, 10_000, {}) == []


def test_a_new_registration_of_the_slot_is_no_owner_change():
    assert LF._changes([Era(7, 50, 50, 900, frozenset({"a"}))]) == [] and LF._changes([Era(7, 50, 50, 500, frozenset({"a"})), Era(7, 50, 500, 900, frozenset({"b"}))]) == [500]


def test_burns_are_asked_for_once_a_block_and_again_after_a_reorg():
    asked = []

    def rows(_names, lo, hi):
        asked.append((lo, hi))
        return [r for r in [NS(block=60, idx=1, ck=bytes(32), amount=5, netuid=7), NS(block=70, idx=1, ck=bytes(32), amount=6, netuid=7)] if lo < r.block <= hi]
    f = feed([])
    f.source.store = NS(named_rows=rows)  # type: ignore[misc]
    assert [g.alpha for g in f._burned(65)[7]] == [5] and [g.alpha for g in f._burned(70)[7]] == [5, 6] and f._burned(70) and asked == [(0, 65), (65, 70)]
    f.forget()
    assert [g.alpha for g in f._burned(70)[7]] == [5, 6] and asked[-1] == (0, 70)


OWN = Era(7, 50, 50, None, frozenset({"k"}))


def terms(spans, *eras: Era):
    return LF.owner_terms(NS(sid=SID), eras or [OWN], [], {"proxy": spans})  # type: ignore[arg-type]


def test_a_key_that_acts_for_the_owner_is_on_his_side_while_it_does():
    assert terms([]) == {"k": [Term(50, None, False)]} and terms([(100, None)]) == {"k": [Term(50, None, False)], "proxy": [Term(100, None, False)]}


def test_a_removed_proxy_was_never_linked():
    """way B of rule 10.3.2 for the owner's own keys. Its alpha counts only as far as it came from the owner side"""
    assert terms([(100, 200)]) == {"k": [Term(50, None, False)]}
    assert terms([(100, 200), (300, None)])["proxy"] == [Term(300, None, False)], "given again: from then on"


def test_a_proxy_that_another_one_follows_without_a_gap_did_not_end():
    assert joined(terms([(100, 200), (200, None)])["proxy"]) == joined(terms([(100, 200), (150, 180), (190, None)])["proxy"]) == [Term(100, None, False)]


def test_the_former_owners_proxy_leaves_with_him_also_when_it_was_removed_later():
    a, b = Era(7, 50, 50, 500, frozenset({"a"})), Era(7, 50, 500, None, frozenset({"b"}))
    assert terms([(100, 500)], a, b)["proxy"] == [Term(100, 500, True)] and joined(terms([(100, 500), (100, 450)], a, b)["proxy"]) == [Term(100, 500, True)]
    assert terms([(100, 500), (500, 900)], a, b)["proxy"] == [Term(100, 500, True)], "of the new owner it was never one"
    assert "proxy" not in terms([(100, 450)], a, b)


def test_a_former_owners_key_that_ended_shortly_after_the_change_left_with_him():
    """the owner hotkey was named a few blocks after the subnet was handed over: up to the change its wallet was on the former owner's side"""
    a, b = Era(7, 50, 50, 500, frozenset({"a"})), Era(7, 50, 500, None, frozenset({"b"}))
    assert terms([(100, 505)], a, b)["proxy"] == [Term(100, 500, True)]
    assert joined(terms([(100, None)], a, b)["proxy"]) == [Term(100, None, False)], "with both owners: it never left"


def test_what_a_former_owners_contract_sent_back_is_there_for_the_score():
    """its moves are no part of the bundle, which has the links of now"""
    back = Move(SID, 400, 3, "con", None, Kind.XFER_OUT, 50 * RAO, None, "a")
    asked = []
    source = NS(store=None, swaps=lambda _b: [], key_spans=lambda *_a: {}, moves=lambda _sid, cks, _lo, _hi: [back] if cks == ["con"] else [], transfer_tao=lambda _sid, what: asked.append(what),
                owners=lambda _now, swaps, hi, before: Owners([Seen(7, 50, hi, "b")], [Change(500, 7, "a", "b"), *before], swaps, hi))
    f = LF.LedgerFeed(source, (), (), trail(), lambda _a: None)  # type: ignore[arg-type]
    b = NS(sid=SID, block=1_000, members=[Member(SID, "b", Cls.OWNER_KEY, 500)], moves={}, missing={}, ledgers={}, lock_life=None, window_start={30: 60, 180: 60}, last_key={})
    f.give(b, {7: NS(sid=SID)}, [Member(SID, "con", Cls.CONTROLLED, 100, 500, PAYOUT)])  # type: ignore[arg-type,dict-item]
    assert b.changes == [500] and b.moves == {"con": [back]} and asked == [{(400, 3, "con")}]


def test_a_link_that_ends_after_the_block_is_open_at_the_block():
    """asked for an older block, the rows of later are there already. One that ended before the block without an owner change was never a link"""
    source = NS(store=None, swaps=lambda _b: [], key_spans=lambda *_a: {}, moves=lambda *_a: [], transfer_tao=lambda *_a: {}, owners=lambda _now, swaps, hi, before: Owners([Seen(7, 50, hi, "b")], [*before], swaps, hi))
    rows = [Member(SID, "b", Cls.OWNER_KEY, 50), row("later", Cls.CONTROLLED, 300, 1_200), row("last block", Cls.CONTROLLED, 300, 1_001), row("before", Cls.CONTROLLED, 300, 900), row("at it", Cls.CONTROLLED, 300, 1_000)]
    b = NS(sid=SID, block=1_000, members=rows, moves={}, missing={}, ledgers={}, lock_life=None, window_start={30: 60, 180: 60}, last_key={})
    LF.LedgerFeed(source, (), (), trail(), lambda _a: None).give(b, {7: NS(sid=SID)}, rows)  # type: ignore[arg-type,dict-item]
    assert b.sides == {False: {"b": [Term(50, None, False)]}, True: {"b": [Term(50, None, False)], "later": [Term(300, None, False)], "last block": [Term(300, None, False)]}}


def test_a_key_held_since_the_registration():
    """A span that ended is taken as it is: each piece up to an owner change left with that owner. Only of one that is still open the start is not known: no event
    named that hotkey, and the chain gives a subnet a new one with its new owner"""
    a, b, c, reg = Era(7, 50, 50, 500, frozenset({"a"})), Era(7, 50, 500, None, frozenset({"b"})), Era(7, 50, 500, 700, frozenset({"b"})), 50
    assert terms([(reg, 505)], a, b)["proxy"] == terms([(reg, 500)], a, b)["proxy"] == [Term(reg, 500, True)]
    third = Era(7, 50, 700, None, frozenset({"c"}))
    assert joined(terms([(reg, 705)], a, c, third)["proxy"]) == [Term(reg, 700, True)] and terms([(reg, 505)], a, c, third)["proxy"] == [Term(reg, 500, True)]
    assert terms([(reg, 400)], a, b).get("proxy") is None, "it ended while he was the owner"
    assert terms([(reg, None)], a, b)["proxy"] == [Term(500, None, False)] and terms([(reg, None)], a, c, third)["proxy"] == [Term(700, None, False)] and terms([(reg, None)])["proxy"] == [Term(reg, None, False)]
