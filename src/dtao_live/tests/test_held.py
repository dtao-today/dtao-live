"""No scored subnet loses its score because of something we did not read or decide (held.py), and the reads that settle a wallet or a list sooner."""
# ruff: noqa: F811
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from dtao_live import cycle as CY
from dtao_live import held as H
from dtao_live import service as SV
from dtao_live import alert_texts, status_page
from dtao_live.cut import CORE_LEGS
from dtao_live.detect import UNDECIDED, Detection
from dtao_live.held import by_rule
from dtao_live.model import RAO, CheckValue, Cls, Member, SubnetId, View, WalletPoint
from dtao_live.reads import ss58
from dtao_live.regrade import OLD_CUT
from dtao_live.rule_code import RULES
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.test_service import REG, START, w  # noqa: F401 - the fixture

SID, TWO = SubnetId(1, REG), SubnetId(2, REG)


@pytest.fixture
def scored(w):
    """SN1 and SN2 have a daily value and so a grade"""
    for sid in (SID, TWO):
        for v in View:
            for name in ("cut", "core_flow"):
                w.source.points.keep_check(sid, v, name, START, CheckValue(60.0, 4), "snapshot")
    w.step(deep=True)
    assert w.view(1)[0] is not None and w.svc.shown.held == {}
    return w


def test_a_subnet_that_is_out_shows_its_last_settled_score(scored):
    w = scored
    before = w.show(2)
    for v in ("L", "L180"):                                                     # the score without unlinked holders is not said beside a held one
        before["v"][v].pop("wo", None)
    w.state.stake[1002][2] -= 30_000 * RAO                                      # no event explains it
    w.step(seconds=700)
    assert w.states.not_ok() and w.show(2)["v"] == before["v"] and w.show(2)["s"]["30"][0] == before["s"]["30"][0]
    assert {v for s, v in w.svc.shown.held if s == TWO} == set(View) and w.svc.shown.withheld == {}
    r = [x for x in w.source.points.results(w.chain.head) if x.sid == TWO]
    assert len(r) == 4 and all(x.grade is None and x.why_unrated.startswith("withheld: ") for x in r)       # what is stored says what happened
    w.step()
    assert {h.block for (s, _v), h in w.svc.shown.held.items() if s == TWO} == {w.chain.head - 20}         # still the last good block, not the doubtful one
    for _ in range(20):
        w.step()
        w.svc.alerts.tick()
    assert [t for t in w.said if t.startswith("held:2: ")] == ["held:2: the stored trades and the chain do not agree"] and w.svc.shown.problems({TWO}) == {}
    assert "SN2 L30" in json.dumps(status_page.collect(w.svc)["last_settled_score_shown"])


def test_a_wallet_that_is_still_checked_does_not_take_the_score(scored):
    w = scored
    last = {r.view: r for r in w.svc.outcome.results if r.sid == SID}
    now = [replace(r, block=r.block + 10, price_rao=7, mcap_rao=70) for r in last.values()]
    now[0] = replace(now[0], grade=None, why_unrated=f"a possible link is not settled: {TR.ck(1777)}", lock=CheckValue(1.0, 1))
    got = SV.shown(now[0].block, now, {}, {}, w.source.points)
    view = now[0].view
    assert got.results[0] == replace(last[view], price_rao=7, mcap_rao=70) and list(got.held) == [(SID, view)]       # whole: score and values of one block, price live
    assert got.results[1:] == now[1:]                                           # the views it does not touch are live
    assert "a wallet is still being checked" in got.words() and TR.ck(1777) not in got.words()


def test_a_check_that_is_missing_next_to_a_zero_is_filled(scored):
    w = scored
    last = w.source.points.last_with(SID, View.L30, w.chain.head + 1, "rug")
    r = replace(last, block=w.chain.head + 5, grade=0, rug=CheckValue(None, None, "the list is not proven"))
    got = SV.shown(r.block, [r], {}, {}, w.source.points)
    assert got.results[0].rug == last.rug and got.results[0].grade == 0 and got.held[SID, View.L30] == H.Held(("rug",), last.block, "not available at this block")


@pytest.mark.parametrize(("why", "rule"), [
    ("new", True), ("cut: former owner X is an owner key from block 5 on, inside the window", True), ("cut: no 30-day window start", True),
    ("cut: the daily value of block 5 is older than 36 hours", False), ("a possible link is not settled: X", False), ("rug: the list has a new gap", False),
    ("withheld: X holds less", False), (None, False)])
def test_what_the_rules_decide_is_not_held(why, rule):
    assert by_rule(why) is rule


def test_a_new_subnet_is_not_held(scored):
    w = scored
    r = replace(w.svc.outcome.results[0], block=w.chain.head + 5, grade=None, why_unrated="new")
    assert SV.shown(r.block, [r], {}, {}, w.source.points).held == {}


def test_a_new_subnet_keeps_a_check_that_could_not_be_read(scored):
    """SN139, 24 Dec, block 9,793,482: Rug risk was gone for one page, because the proof of its large holders had just run out"""
    w = scored
    points, last = w.source.points, next(r for r in w.svc.outcome.results if r.sid == SID and r.view is View.L30)
    head = w.chain.head
    new = replace(last, block=head + 5, grade=None, why_unrated="new")
    lost = replace(new, block=head + 10, rug=CheckValue(None, None, "the list of wallets near 10% has no proof that is recent enough"))

    def show(r):
        got = SV.shown(r.block, [r], {}, {}, points)
        return got.results[0], got.held.get((SID, View.L30))
    assert show(lost) == (lost, None)                                          # it never had one as a new subnet
    points.save_results([replace(new, view=v) for v in View])
    assert show(lost) == (replace(lost, rug=last.rug), H.Held(("rug",), head + 5, "not available at this block"))          # the check stays, a score does not come from it
    assert show(replace(lost, why_unrated="cut: no 30-day window start"))[0].rug == last.rug
    assert show(replace(lost, cut=CheckValue(None, None, "former owner X is an owner key from block 5 on, inside the window")))[1] is None        # the old value is another owner's
    assert show(replace(lost, block=head + 6 + H.YOUNG_MAX))[1] is None
    assert show(replace(lost, cut=CheckValue(None, None, "no new alpha in the window")))[0].cut.value is None          # what the rules decide is not held


def test_an_account_without_a_key_is_outside_the_holdings_check(scored):
    """for a claim the basket escrow sells its alpha and pays TAO, without a stake event"""
    w = scored
    st = w.source.points.load_state(w.chain.head)
    pallet, person = ss58(b"modlsubtensrbeta/esc".ljust(32, b"\0")), TR.ck(4242)

    def at(ck, block, alpha):
        return replace(st, block=block, wallets={**st.wallets, (1, ck): WalletPoint(SID, block, ck, alpha * RAO)})
    assert w.svc.cycle._reconcile(SID, at(person, st.block, 1000), at(person, st.block + 10, 800))
    assert w.svc.cycle._reconcile(SID, at(pallet, st.block, 1000), at(pallet, st.block + 10, 800)) == []


def test_an_undecided_wallet_asks_for_the_read_that_can_settle_it(scored, monkeypatch):
    """the wallet acted before its first TAO in our history, so first_tao stopped before it named the account read"""
    w, asked = scored, []
    monkeypatch.setattr(CY, "was_used", lambda _link, who: asked.append(set(who)) or dict.fromkeys(who, True))
    row, accounts = Member(SID, TR.ck(1777), Cls.PENDING, START, None, UNDECIDED), {}
    d = w.svc.cycle._settled(SID, lambda _reads: Detection(new=[] if accounts else [row]), accounts)
    assert asked == [{TR.ck(1777)}] and accounts == {TR.ck(1777): True} and d.new == []
    accounts.clear()
    w.svc.cycle._settled(SID, lambda _reads: Detection(), accounts, [row])                    # it waits since an earlier pass
    assert accounts == {TR.ck(1777): True}


def test_how_long_the_proof_of_the_large_holders_is_carried():
    circ = 2_000_000 * RAO
    assert CY.still_proven(circ, 9_990, circ) and not CY.still_proven(circ, 10_010, circ)
    assert not CY.still_proven(50_000 * RAO, 300, 50_000 * RAO)                    # a young subnet: not even an hour
    assert CY.still_proven(circ, 7200, circ) and not CY.still_proven(circ, 7200, int(0.95 * circ))       # alpha was burned: the line came down


def test_a_held_score_stays_with_its_date_until_there_is_a_new_one(scored):
    """no end after 48 hours"""
    w = scored
    good = w.chain.head
    w.state.stake[1002][2] -= 30_000 * RAO
    w.step(seconds=700)
    assert {v: (h["what"], h["block"]) for v, h in w.live()["subnets"]["2"]["held"].items()} == dict.fromkeys(("L", "K", "L180", "K180"), ("score", good))
    assert "held" not in w.live()["subnets"]["1"]
    w.now += 5 * 86_400
    w.step(blocks=600, seconds=700)
    x = w.live()["subnets"]["2"]
    assert w.show(2)["v"] is not None and x["show"]["s"] is not None and x["price"] == 0.05 and x["held"]["L"]["block"] == good and "held:2" in w.alerts.open()


def test_many_old_scores_at_once_are_a_message_with_a_sound(scored):
    """one subnet that waits is silent; when a fifth of them stand still, something is broken"""
    from dtao_live import alert_texts as T
    w = scored
    held = H.Held(("score",), 5, "x")
    w.svc.shown.held = {(SubnetId(1, REG), View.L30): held}
    w.svc.blocked()
    assert "mass:held" not in w.alerts.open()
    w.svc.shown.held = {(SubnetId(n, REG), View.L30): held for n in (1, 2)}
    w.svc.blocked()
    assert w.alerts.open()["mass:held"].text == "2 of 6 subnets: SN1, SN2"
    assert T.rule("mass:held").wait == 3 * 3600 and T.asks(T.Fact("mass:held", "", 0.0)) and not T.asks(T.Fact("held:1", "", 0.0))


def test_the_clean_up_leaves_the_last_settled_score(scored):
    w = scored
    good = w.chain.head
    w.state.stake[1002][2] -= 30_000 * RAO
    for _ in range(4):
        w.step(seconds=700)
    assert {h.block for h in w.svc.shown.held.values()} == {good}
    w.svc.clean_to = iter(())
    w.svc.clean()
    kept = {b for b, in w.source.store.conn.execute("SELECT block FROM score_read WHERE keep").fetchall()}
    assert good in kept


def result(old, block, grades, **k):
    """a new result without a score, whose checks have these grades (None = not known)"""
    checks = {name: CheckValue(None, None, "not read") if g is None else CheckValue(1.0, g) for name, g in zip(H.CHECKS, grades, strict=True)}
    return replace(old, **{"block": block, "grade": None, "why_unrated": "a possible link is not settled: X", **checks, **k})


class Past:
    """the stored results of one view, the newest last"""

    def __init__(self, *rows):
        self.rows = rows

    def last_with(self, _sid, _view, before, need, young=False):
        return next((r for r in reversed(self.rows) if r.block < before and r.grade is not None and (need == "grade" or getattr(r, need).value is not None)), None)


@pytest.fixture
def old(scored):
    r = next(r for r in scored.svc.outcome.results if (r.sid, r.view) == (SID, View.L30))
    return replace(r, grade=3, block=100_000, **{k: CheckValue(9.0, 4, as_of=99_000 if k == "cut" else None) for k in H.CHECKS})


@pytest.mark.parametrize(("grades", "held"), [((4, None, 3, 5), True), ((3, 3, 3, None), True), ((2, None, 4, 5), False), ((5, 5, 5, 1), False), ((None,) * 4, True)])
def test_a_check_that_got_worse_ends_the_hold(old, grades, held):
    """an owner who sells everything next to one undecided wallet must not keep the old score"""
    new = result(old, 100_300, grades)
    got = SV.shown(new.block, [new], {}, {}, Past(old))
    assert bool(got.held) is held and got.results[0].grade == (3 if held else None)
    assert bool(got.fell) is not held and ("fell:1" in got.problems()) is not held and got.problems({SID}) == {}
    if not held:
        assert got.results == [new]                                              # what we know is shown, the score says "pending"


def test_a_subnet_that_is_out_and_looks_worse_shows_nothing(old):
    new = result(old, 100_300, (1, 5, 5, 5), why_unrated="withheld: X holds less")
    got = SV.shown(new.block, [new], {SID: "X holds less"}, {}, Past(old))
    assert got.held == {} and got.withheld == {SID: "X holds less"} and got.results[0].lock.value is None and got.results[0].grade is None


def test_an_unread_pool_is_not_held(old):
    new = result(old, 100_300, (None,) * 4)
    assert SV.shown(new.block, [new], {SID: "the pool could not be read"}, {}, Past(old), [SID]).held == {}


def test_the_age_of_its_daily_value_ends_no_hold(old):
    for block in (99_000 + CY.KEEP_DAILY, 99_000 + 40 * CY.KEEP_DAILY):
        got = SV.shown(block, [result(old, block, (5, 5, None, 5))], {}, {}, Past(old))
        assert got.held[SID, View.L30].block == old.block and got.results[0].grade == 3


@pytest.mark.parametrize("rules", ["8.1-0f3c", None])
@pytest.mark.parametrize("age", [300, 1_440_000])
def test_a_score_never_ends_by_age_and_its_grades_have_the_limits_of_now(old, rules, age):
    """The last values stay with their date. Owner flow −2.5% can have been a 3 with other limits and is an 8 now: a page draws the hint beside it with the limits of now"""
    seeded = replace(old, rules=rules or old.rules, grade=3 if rules else 8, lock=CheckValue(20.0, 5), rug=CheckValue(1.0, 5), cut=CheckValue(95.0, 5 if rules else 10), flow=CheckValue(-2.5, 3 if rules else 8))
    new = result(old, old.block + age, (10, 10, None, 10))
    got = SV.shown(new.block, [new], {}, {}, Past(seeded))
    r = got.results[0]
    assert got.held[SID, View.L30].block == old.block and got.used == {old.block} and "held:1" in got.problems() and not got.fell
    assert (r.grade, r.flow.grade, r.flow.value, r.rules) == (8, 8, -2.5, old.rules)
    check = replace(new, grade=1, why_unrated=None)                               # one check that is missing in a score that is there
    got = SV.shown(new.block, [check], {}, {}, Past(seeded))
    assert (got.results[0].cut.value, got.results[0].cut.grade) == (95.0, 10)


@pytest.mark.parametrize("part, why", [("nothing_due", RULES.NOTHING_DUE_REASON), ("nothing_kept", RULES.NOTHING_KEPT_REASON)])
@pytest.mark.parametrize("graded", [True, False])
def test_a_check_with_a_grade_is_known_also_without_a_value(old, part, why, graded):
    """SN57, 133, 136, 139 on 1 Jan: "not due" became the 0% of the block before. With a score it would have stood for ever"""
    now = CheckValue(None, RULES.BEST, why, parts={part: 1.0})
    new = replace(old, block=old.block + 300, cut=now, **({"grade": 4} if graded else {"grade": None, "why_unrated": "new"}))
    got = SV.shown(new.block, [new], {}, {}, Past(replace(old, cut=CheckValue(0.0, 4))))
    assert got.results == [new] and not got.held and not got.used


@pytest.mark.parametrize("now, then", [(CheckValue(None, 10, "nothing due"), CheckValue(0.0, 0)), (CheckValue(None, 0, "nothing kept"), CheckValue(40.0, 4)), (CheckValue(40.0, 4), CheckValue(None, 10, "nothing due"))])
def test_the_owner_is_told_when_the_site_shows_another_state_than_the_newest_value(scored, old, monkeypatch, now, then):
    """SN57, 133, 136, 139 showed a number for two hours where "not due" had been worked out. Once can be chance, twice in a row cannot"""
    svc, said = scored.svc, []
    monkeypatch.setattr(svc, "alerts", lambda key, text, since=None: said.append((key, text)))
    new = replace(old, block=old.block + 300, cut=now)
    wrong, right = H.Shown([replace(new, cut=then)], {}, {(SID, View.L30): H.Held(("cut",), old.block, "x")}), H.Shown([new], {})
    for see in (wrong, right, wrong, wrong, right):
        svc.other_state([new], see)
    assert said == [("shown", None)] * 3 + [("shown", "SN1"), ("shown", None)]


def test_an_older_score_or_a_check_that_is_missing_is_no_other_state(old):
    """a whole older score stands with its own numbers and date; what has no grade is not known; another number is no other state"""
    new = replace(old, block=old.block + 300, cut=CheckValue(None, 10, "nothing due"))
    assert H.odd_states([new], H.Shown([old], {}, {(SID, View.L30): H.Held(("score",), old.block, "x")})) == []
    assert H.odd_states([new], H.Shown([old], {})) == [new]
    assert H.odd_states([replace(new, cut=CheckValue(None, None, "x"))], H.Shown([old], {})) == [] == H.odd_states([replace(new, cut=CheckValue(3.0, 0))], H.Shown([old], {}))
    assert H.odd_states([new], H.Shown([], {})) == []


@pytest.mark.parametrize("rules", ["7.2", "7.4", "7.5", "8.0"])
def test_an_owner_cut_lock_of_the_rules_before_8_1_is_never_held(old, rules):
    """it is another number: neither as a check that is missing in a new score, nor in a whole older score. Then the subnet says what is missing"""
    seeded = replace(old, rules=rules, cut=CheckValue(95.0, 5))
    got = SV.shown(old.block + 300, [replace(result(old, old.block + 300, (10, 10, None, 10)), grade=1, why_unrated=None)], {}, {}, Past(seeded))
    assert got.results[0].cut.value is None and not got.held
    got = SV.shown(old.block + 300, [result(old, old.block + 300, (10, 10, None, 10))], {}, {}, Past(seeded))
    assert got.results[0].grade is None and not got.held and "fell:1" in got.problems()


def test_an_old_score_that_would_need_a_check_it_does_not_have_is_told_as_such(old):
    """it was a 0 whatever the unread check is; with the limits of now that 0 is a 4"""
    seeded = replace(old, rules="8.1-0f3c", grade=0, lock=CheckValue(20.0, 5), rug=CheckValue(1.0, 5), cut=CheckValue(None, None, "x"), flow=CheckValue(-12.0, 0))
    new = result(old, old.block + 300, (5, 5, None, 5))
    got = SV.shown(new.block, [new], {}, {}, Past(seeded))
    assert got.results[0].grade is None and not got.held and "does not stand with the limits of now" in got.problems()["fell:1"][0]


def test_several_older_checks_name_the_lowest_block(old):
    older = replace(old, block=99_500, rug=CheckValue(7.0, 2))
    newer = replace(old, block=99_900, rug=CheckValue(None, None, "x"), grade=0)
    new = replace(result(old, 100_300, (0, None, 4, None)), grade=0, why_unrated=None)
    got = SV.shown(new.block, [new], {}, {}, Past(older, newer))
    assert got.held[SID, View.L30] == H.Held(("rug", "flow"), 99_500, "not available at this block") and got.results[0].rug.value == 7.0
    assert got.used == {99_500, 99_900}, "the clean-up leaves both"


@pytest.mark.parametrize(("sign", "text", "rule"), [("fresh_start", "former owner", True), ("owner_key_read", "an owner key was added", False)])
def test_a_daily_value_from_before_a_new_owner_key_is_not_used(scored, sign, text, rule):
    w = scored
    w.source.points.apply_detection([Member(SID, TR.ck(1888), Cls.OWNER_KEY, w.chain.head, None, sign)], [], w.source.points.detect_cursor())
    r = w.svc.cycle.rescore(SID)[View.L30]
    assert r.cut.value is None and text in r.cut.why_null and by_rule(r.cut.why_null) is rule


@pytest.mark.parametrize(("sign", "own"), [("fresh_start", False), ("coldkey_swap", True)])
def test_what_a_former_owner_had_is_never_held(scored, sign, own):
    """the owner changes, Owner cut lock has a value again, then another check cannot be read. After a coldkey swap it is the same owner"""
    w = scored
    points, head = w.source.points, w.chain.head
    last = next(r for r in w.svc.outcome.results if r.sid == SID and r.view is View.L30)
    new = replace(last, block=head + 2, grade=None, why_unrated="new")
    points.save_results([replace(new, view=v) for v in View])
    gone = CheckValue(None, None, "the list of wallets near 10% has no proof that is recent enough")
    lost = {"graded": replace(last, block=head + 310, grade=0, rug=gone), "young": replace(new, block=head + 310, rug=gone), "whole": replace(last, block=head + 310, grade=None, why_unrated="rug: x", rug=gone)}

    def held():
        return {k: bool(SV.shown(r.block, [r], {}, {}, points).held) for k, r in lost.items()}
    assert held() == dict.fromkeys(lost, True)
    points.apply_detection([Member(SID, TR.ck(1888), Cls.OWNER_KEY, head + 3, None, sign)], [], head + 3)
    assert held() == dict.fromkeys(lost, own)
    if not own:                                                                    # the new owner's own values count
        points.save_results([replace(last, block=head + 300, view=v) for v in View])
        assert SV.shown(head + 310, [lost["graded"]], {}, {}, points).held[SID, View.L30].block == head + 300


@pytest.mark.parametrize("by_hand", [True, False])
def test_a_score_made_under_a_hold_is_never_the_last_settled_one(scored, by_hand):
    """nor one that was made after an update with values of older rules"""
    w = scored
    good = w.chain.head
    if by_hand:
        w.source.points.hold("scores", "a test", good)
    else:
        w.svc.cycle.older_rules = lambda: True
    w.step()
    r = [r for r in w.source.points.results(w.chain.head) if r.sid == SID]
    assert all(x.grade is None or "hold was open" in x.why_unrated for x in r) and any(x.grade is not None for x in r) is by_hand
    assert by_hand or all(x.cut.value is None and x.cut.grade is None and x.cut.why_null == OLD_CUT for x in r), "never the rules of today beside the Owner cut lock of before"
    assert w.source.points.last_with(SID, View.L30, w.chain.head + 1, "grade").block == good and w.svc.audit().ok


def test_the_wallets_of_basket_gamma_and_lending_events_are_read(scored):
    from dtao_live.db.codec import encode
    w = scored
    hx = {i: "0x" + TR.raw(i).hex() for i in (71, 72, 73)}
    rows = [encode(5, 0, {"name": "Lending.BuyLongOpened", "args": {"who": hx[71], "netuid": 1, "liftedTao": 5, "liftedAlpha": 6}, "extrinsicIndex": 1}),
            encode(5, 1, {"name": "SubtensorModule.GammaTransferred", "args": {"netuid": 2, "origin_coldkey": hx[72], "destination_coldkey": hx[73], "amount": 5}, "extrinsicIndex": 1})]
    assert CY.wallets_in(rows[0]) == {TR.ck(71)} and CY.wallets_in(rows[1]) == {TR.ck(72), TR.ck(73)}
    assert w.source.store.names({r.name for r in rows})
    w.source.store.copy_rows(rows)
    got = w.svc.cycle._aside(4, 5)
    assert {ck for _b, ck in got[1]} == {TR.ck(71)} and {ck for _b, ck in got[2]} == {TR.ck(72), TR.ck(73)}


def test_registration_burns_change_neither_flow_also_when_an_older_release_counted_them(scored):
    """a runtime that writes burns down as gamma (605 did, 606 took it back) before our update: the kept Core flow holds an Owner flow with the burns. The first score after it has the right number in both, with the old value still in the table"""
    from dtao_live.db.codec import EXTRA_IDX, encode
    from dtao_live.events import MINING
    w = scored
    points, at = w.source.points, w.chain.head - 1

    def flows():
        return {r.view: (r.flow.parts["tao"], r.flow.value, r.core_flow.parts["owner"], r.core_flow.value) for r in points.results(w.chain.head) if r.sid == SID}
    legs = dict.fromkeys(CORE_LEGS, 0.0)
    for v in View:
        points.keep_check(SID, v, "core_flow", START + 1, CheckValue(5.0, None, parts=legs | {"owner": 700.0, "total": 700.0, "days": 30.0}), "hourly")
    w.step()
    before = flows()
    assert all(owner == tao for tao, _v, owner, _c in before.values())
    hot = {"netuid": 1, "hotkey": TR.ck(5)}
    rows = [encode(at, 900, {"name": "SubtensorModule.GammaMinted", "args": hot | {"coldkey": TR.ck(4), "tao": 700 * RAO, "alpha": 5, "value": 6, "gamma": 7}, "extrinsicIndex": 3}),
            encode(at, EXTRA_IDX + 9, {"name": "SubtensorModule.GammaSpent", "args": hot | {"service": MINING, "amount": 7}, "extrinsicIndex": 3})]
    assert w.source.store.names({r.name for r in rows})
    w.source.store.copy_rows(rows[:1])
    w.source.forget()
    w.step()
    assert {v: x[0] - before[v][0] for v, x in flows().items()} == dict.fromkeys(View, 700.0)       # without its pair it is a customer's
    w.source.store.copy_rows(rows[1:])
    w.source.forget()
    w.step()
    assert {v: (x[0], x[2]) for v, x in flows().items()} == {v: (x[0], x[2]) for v, x in before.items()}
    assert {v: (x[1], x[3]) for v, x in flows().items()} == {v: pytest.approx((x[1], x[3])) for v, x in before.items()}


def test_a_carried_list_keeps_the_numbers_of_its_proof(scored):
    w = scored
    start, first = w.chain.head, dict(w.svc.cycle.proofs)
    assert first and all(p[1] == start for p in first.values())
    w.step()
    assert w.svc.cycle.proofs == first                                          # not the circulating alpha of the later block
    w.step()
    w.svc.cycle.proofs.clear()                                                  # a restart
    w.step()
    assert w.svc.cycle.proofs == first and w.source.points.load_state(w.chain.head).near_proof[1]["block"] == start


def test_the_fee_of_a_sale_is_no_missing_trade():
    """StakeRemoved names the alpha after the pool's fee (33 of 65,535), the wallet loses the fee as well: 23 Dec, SN65, 68,462.195 alpha sold, the event says 68,427.721"""
    from dtao_live.checks import reconcile
    from dtao_live.model import Kind, Move
    a, b = (WalletPoint(TWO, block, "x", alpha) for block, alpha in ((1, 68_462_195_000_000), (9, 0)))
    sale = Move(TWO, 5, 0, "x", None, Kind.SELL, 68_427_721_000_000, 102_117_958_550)
    assert reconcile({"x": a}, {"x": b}, [sale], {}, (), 8) == []
    assert len(reconcile({"x": a}, {"x": b}, [replace(sale, alpha=68_300_000_000_000)], {}, (), 8)) == 1          # 0.24% is more than a fee
    assert len(reconcile({"x": a}, {"x": replace(b, alpha=a.alpha - 34 * RAO)}, [], {}, (), 8)) == 1              # the same loss without a sale


def test_a_restart_keeps_each_list_at_its_own_proof(scored):
    """SN1 was proven again in a later cycle, SN2 carries its list (23 Dec: one carried list took the fresh proofs of all others back to the start values, and
    21 subnets showed their last settled score after every restart)"""
    w = scored
    start = w.chain.head
    w.step()
    c = w.svc.cycle
    st = w.source.points.load_state(w.chain.head)
    assert all(st.near_proof[n]["carried"] for n in (1, 2))
    c.searched[1] = (SID, 0.0)                                                  # due again: its turn in the next cycle
    w.step()
    now = w.chain.head
    want = {n: p[1] for n, p in c.proofs.items()}
    assert (want[1], want[2]) == (now, start)
    c.proofs.clear()                                                            # a restart
    c._recall(now)
    assert {n: p[1] for n, p in c.proofs.items()} == want
    c._remember(w.source.points.load_state(start))                              # an older state never takes a newer proof away
    assert {n: p[1] for n, p in c.proofs.items()} == want


def test_the_audit_shows_life(scored, monkeypatch):
    w, beats = scored, []
    monkeypatch.setattr(SV.watch, "beat", beats.append)
    monkeypatch.setattr(SV.time, "sleep", lambda _s: None)
    w.svc.audit()
    assert len(beats) >= len(w.state.netuids[1:])
    n = len(beats)
    w.svc.wait(5)
    assert len(beats) == n + 1


def test_accounts_of_an_undecoded_event_in_both_spellings():
    from dtao_live.db.codec import encode
    r = encode(5, 1, {"name": "SubtensorModule.GammaTransferred", "args": {"netuid": 2, "a": TR.ck(72), "b": ["0x" + TR.raw(73).hex()]}, "extrinsicIndex": 1})
    assert r.raw is not None and CY.wallets_in(r) == {TR.ck(72), TR.ck(73)}


def test_a_score_that_a_worse_check_ended_is_one_message(scored, monkeypatch):
    w = scored
    monkeypatch.setattr(SV, "shown", lambda *_a: H.Shown([], {}, fell={(SID, View.L30): "a wallet is still being checked", (SID, View.L180): "a wallet is still being checked"}))
    monkeypatch.setattr(w.svc, "publish", lambda _out: None)
    for _ in range(20):
        w.step()
        w.svc.alerts.tick()
    assert len([t for t in w.said if t.startswith("fell:1: another check got worse meanwhile")]) == 1
    assert len(w.sent) == 1 and w.sent[0].startswith(f"🔴 {alert_texts.NAME}: SN1 has no score\n")
