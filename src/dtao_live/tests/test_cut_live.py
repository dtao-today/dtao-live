"""Owner cut lock and Core flow in live: the run of one day point on a fake chain, days made again for a wallet linked later, and what the cycle does
with the kept values. """
from __future__ import annotations

from dataclasses import replace

import pytest

from dtao_live import cut_live as CL
from dtao_live import detect_signs
from dtao_live import cut_reads as CR
from dtao_live import reads
from dtao_live import service as SV
from dtao_live.cut_days import Who
from dtao_live.cut_live import DailyChecks, DbEvents, covers_of
from dtao_live.cut_values import read_wallet_locks
from dtao_live.db.codec import encode
from dtao_live.lock_moves import FIRST
from dtao_live.model import Cls, Member, SubnetId, View
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect, as_owner
from dtao_live.tests.test_db_store import ev
from dtao_live.tests.test_service import REG, START, World, acc, event, pay

RAO, SM = TR.RAO, "SubtensorModule"
D0, D = 9_767_009, 9_774_209                       # two day points around the start of the fake chain
ACTIVE = 9_770_000
SID, W = SubnetId(1, REG), TR.ck(555)


def compact(n):
    return (n << 2 | 2).to_bytes(4, "little")


def weights(*parts):
    """SubnetEmissionWeights as the chain stores it: 0x14 = five numbers, then five u64 (SN140 at 9,774,209)"""
    return bytes([len(parts) << 2]) + b"".join(int(x * (2**64 - 1)).to_bytes(8, "little") for x in parts)


def lock_keys(node):
    """key -> value of the raw lock maps"""
    out = {}
    for c, n, hk, mass, last in node.locks:
        out[CR.key(f"LOCK|{TR.ck(c)}|{n}|{TR.ck(hk)}")] = int(mass).to_bytes(8, "little") + bytes(16) + int(last).to_bytes(8, "little")
    return out, {CR.key(f"DL|{TR.ck(c)}|{n}"): bytes([v]) for (c, n), v in node.modes.items()}


class CutWorld(World):
    """a chain that also answers what the day parts ask for. The owner's hotkey earns dividends and mines with UID 0 on another hotkey."""

    def __init__(self, conn, folder):
        super().__init__(conn, folder, netuids=(1, 2), start=D - 40)
        node, table, keys = self.state, self.state.table, self.state.keys
        node.locks.append((555, 1, 3001, 7_000 * RAO, REG + 200))
        node.modes[555, 1] = False
        node.stake[555] = {1: 10_000 * RAO}
        self.missing: set[str] = set()                   # labels the node cannot answer
        self.weights = lambda _block: weights(0, 0, 0.18, 0.41, 0.41)

        def more(block):
            out = table(block)
            locks, modes = lock_keys(node)
            for n in node.netuids[1:]:
                own, hot = TR.ck(node.owner[n]), TR.ck(node.hot[n])
                vals = {f"EW|{n}": self.weights(block), f"AO|{n}": TR.u64(RAO),
                        f"INC|{n}": compact(2) + (16_384).to_bytes(2, "little") + (49_151).to_bytes(2, "little"), f"E|{n}": TR.u64(block // 360 * 360),
                        f"PA|{n}": TR.u64(block * 1000), f"OH|{own}": bytes([2 << 2]) + TR.raw(node.hot[n]) + TR.raw(6000 + n), f"UID|{n}|{TR.ck(6000 + n)}": b"\0\0",
                        f"AD|{n}|{hot}": TR.u64(3 * RAO), f"DT|{hot}": (6554).to_bytes(2, "little"), f"TS|{n}|{hot}": (100).to_bytes(16, "little") + bytes(8),
                        f"SH|{n}|{hot}|{own}": (60).to_bytes(16, "little") + bytes(8), f"SH|{n}|{hot}|{W}": (10).to_bytes(16, "little") + bytes(8)}
                out |= {CR.key(k): v for k, v in vals.items() if k not in self.missing}
            out |= {CR.key(f"OH|{W}"): bytes([1 << 2]) + TR.raw(7001), CR.key(f"UID|1|{TR.ck(7001)}"): b"\1\0"}
            return out | locks | modes
        node.table = more
        node.keys = lambda head: sorted(k for m in lock_keys(node) for k in m if k.startswith(head)) if head[34:66] in (
            reads.prefix(SM, "Lock")[34:], reads.prefix(SM, "DecayingLock")[34:]) else keys(head)
        node.act = {n: ACTIVE for n in node.netuids[1:]}
        emitted = [event("IncentiveAlphaEmittedToMiners") | {"extrinsic_idx": None} for _ in node.netuids[1:]]
        for n, e in zip(node.netuids[1:], emitted, strict=True):
            e["event"]["attributes"] = {"netuid": n, "emissions": [100 * RAO, 300 * RAO]}
        self.chain.events[D - 15] = emitted
        self.svc.checks = DailyChecks(self.source, self.nodes, frozenset(), lambda: self.now)
        self.svc.checks._born = lambda _d: {}                    # this world has locks from before its first day, which a real subnet cannot have
        self.source.points.set_cut_cursor(D0)

    def made_locks(self, store):
        """every lock was made by events, behind the first lock of the chain"""
        for i, (c, n, hk, mass, _at) in enumerate([*self.state.locks, (555, 1, 3001, 7_000 * RAO, 0)]):
            store.copy_rows([encode(FIRST + 1 + i, j, ev(f"{SM}.{name}", args, i=j)) for j, (name, args) in enumerate((
                ("StakeLocked", {"coldkey": acc(c), "hotkey": acc(hk), "netuid": n, "amount": str(mass)}), ("PerpetualLockUpdated", {"coldkey": acc(c), "netuid": n, "enabled": True})))])

    def seed(self, store):
        self.made_locks(store)
        super().seed(store)

    def to(self, block, **k):
        return self.step(blocks=block - self.chain.head, **k)

    def checks_at(self, block=D):
        """name -> view -> value"""
        return {name: {v.value: x[1] for v, x in self.source.points.kept_checks(SID, name, block).items()} for name in ("cut", "core_flow")}


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    return CutWorld(connect(request.param), tmp_path)


@pytest.fixture
def routers(monkeypatch):
    """whoever has the row of a payment router stays one here: these tests are about its days and its stake. Who is one: test_rule_set.py"""
    monkeypatch.setattr(detect_signs, "routers_of", lambda s: {ck: detect_signs.Sign("payout_router", 0, (), "held") for ck in s.was_router})


def link(w, cls=Cls.CONTROLLED):
    w.source.points.apply_detection([Member(SID, W, cls, 9_771_500, None, "first_tao", ((9_771_500, 1),), "made")], [], w.source.points.detect_cursor())


def test_a_day_point_gives_both_checks_and_the_cycle_uses_them(w):
    assert w.to(D - 10, deep=True) and w.source.points.cut_cursor() == D0 and w.view(1)[3] is None
    assert w.to(D + 6)
    assert w.source.points.cut_cursor() == D, w.svc.checks.note
    p = w.source.points.day_parts(SID, ACTIVE, D)[0].parts
    owner = TR.ck(1001)
    assert (p["new_alpha"], round(p["owner_slot"] / RAO)) == ((D - ACTIVE) * RAO, round(0.18 * (D - ACTIVE)))
    assert f"mined:{owner}" not in p and p["mined_unknown"] == pytest.approx(300 * RAO, rel=1e-3) and p[f"take:{owner}"] > 0 and p["pieces"] == 3        # 9,770,609, 9,772,409 and both ends
    assert p[f"lock:{owner}"] == p[f"lock_start_perm:{owner}"] == 50_000 * RAO and f"covers:{W}" not in p
    got = w.checks_at()
    assert got["cut"]["L30"].value == 0.0 and got["cut"]["L30"].grade == 1 and got["core_flow"]["K180"].value is not None
    assert w.view(1)[3] == 0.0 and w.svc.outcome.results[0].cut.as_of == D
    assert w.svc.audit().ok and w.source.store.conn.execute("SELECT min(block) FROM cut_read").fetchone()[0] == D


def day_with(w, change):
    """the parts and the gaps of the day [ACTIVE, D] when the chain's emission weights are `change(block)`"""
    w.weights = change
    w.to(D + 6, deep=True)
    return w.source.points.day_parts(SID, ACTIVE, D)[0].parts, w.svc.checks.gaps.get(1, "")


def test_the_real_bytes_of_the_emission_weights():
    raw = bytes.fromhex("14" + "00" * 16 + "142e142e142e142e") + weights(0.41, 0.41)[1:]
    v = CR.Values({5: {"EW|140": raw, "X|1": raw[:-1], "INC|1": bytes([2 << 2, 1, 0, 2, 0]), "INC|2": bytes([2 << 2, 1, 0, 2])}})
    assert [round(x / 2**64, 2) for x in v.vector(5, "EW|140", 8)] == [0, 0, 0.18, 0.41, 0.41] and v.vector(5, "INC|1") == [1, 2]
    for label, width in (("X|1", 8), ("INC|2", 2)):
        with pytest.raises(CR.NotRead, match="has .* bytes"):
            v.vector(5, label, width)


def test_impossible_emission_weights_give_no_value(w):
    p, why = day_with(w, lambda _b: weights(0, 0, 0.08, 0.41, 0.2))
    assert p["owner_slot"] is None and p["miner_tao"] is None and "emission weights" in why
    got = w.checks_at()
    assert got["cut"]["L30"].value is None and got["core_flow"]["L30"].value is None


def test_weights_that_change_without_an_event_give_no_value(w):
    p, why = day_with(w, lambda b: weights(0, 0, 0.18, 0.41, 0.41) if b < D - 100 else weights(0, 0.18, 0, 0.41, 0.41))
    assert p["owner_slot"] is None and "no event set them" in why


def test_a_day_that_could_not_be_worked_out_is_made_again(w):
    p, _why = day_with(w, lambda _b: weights(0, 0, 0.08, 0.41, 0.2))
    assert p["owner_slot"] is None
    w.weights = lambda _b: weights(0, 0, 0.18, 0.41, 0.41)              # the node answers rightly again
    e = [event("IncentiveAlphaEmittedToMiners") | {"extrinsic_idx": None} for _ in (1, 2)]
    for n, x in enumerate(e, 1):
        x["event"]["attributes"] = {"netuid": n, "emissions": [100 * RAO, 300 * RAO]}
    w.chain.events[D + 7000] = e
    w.to(D + 7206)
    assert w.source.points.cut_cursor() == D + 7200, w.svc.checks.note
    days = w.source.points.day_parts(SID, ACTIVE, D + 7200)
    assert [(x.from_block, x.to_block, round(x.parts["owner_slot"] / RAO)) for x in days] == [(ACTIVE, D, round(0.18 * (D - ACTIVE))), (D, D + 7200, 1296)]
    assert w.checks_at(D + 7200)["cut"]["L30"].value == 0.0 and w.svc.checks.gaps == {}


def test_weights_that_change_with_their_event_are_right(w):
    new = weights(0, 0.18, 0, 0.41, 0.41)
    e = event("SubnetEmissionWeightsSet") | {"extrinsic_idx": 1}
    e["event"]["attributes"] = {"netuid": 1, "weights": [int.from_bytes(new[i:i + 8], "little") for i in range(1, 41, 8)]}
    w.chain.events[D - 20] = [e]
    p, why = day_with(w, lambda b: weights(0, 0, 0.18, 0.41, 0.41) if b < D - 20 else new)
    assert p["owner_slot"] / RAO == pytest.approx(0.18 * (D - 20 - ACTIVE)) and p[f"owner_rate:{ACTIVE}"] > 0 == p[f"owner_rate:{D - 20}"] and "weights" not in why


def test_a_wallet_linked_later_with_a_lock_from_before_the_window(w):
    w.to(D + 6, deep=True)
    owner = TR.ck(1001)
    assert w.view(1)[3] == 0.0
    link(w)
    assert w.svc.cycle.rescore(SID)[View.L30].cut.value == 0.0                      # the last daily value stays until the day is made again
    assert w.svc.checks.due(w.chain.head) == D and w.step()
    p = w.source.points.day_parts(SID, ACTIVE, D)[0].parts
    assert p[f"covers:{W}"] == p[f"covers_lock:{W}"] == 1 and p[f"lock_start_perm:{W}"] == p[f"lock:{W}"] == 7_000 * RAO
    assert p[f"mined:{W}"] == pytest.approx(300 * RAO, rel=1e-3) and p["mined_unknown"] == pytest.approx(0, abs=1) and p[f"take:{owner}:{W}"] < 0
    cut = w.checks_at()["cut"]["L30"]
    assert cut.value == 0.0 and not [x for x in cut.rows if x["coldkey"] == W and x.get("new_locks")]        # the old lock is no new lock
    assert w.view(1)[3] == 0.0 and w.svc.checks.due(w.chain.head) is None

    with as_owner(w.source.store.conn) as conn:                                       # the same day made from nothing has the same parts
        conn.execute("DELETE FROM day_part WHERE netuid = 1")
        conn.execute("DELETE FROM kept_check WHERE netuid = 1")
    w.step()
    again = w.source.points.day_parts(SID, ACTIVE, D)[0].parts
    assert again.keys() == p.keys() and all(again[k] == pytest.approx(p[k]) for k in p)


def test_a_paid_wallet_linked_later_needs_no_new_chain_values_for_old_days(w):
    w.to(D + 6, deep=True)
    link(w, Cls.PAID)
    asked = []
    keep = w.source.points.keep_cut_values
    w.source.points.keep_cut_values = lambda b, v: (asked.append((b, sorted(v))), keep(b, v))
    w.svc.checks.step(w.chain.head, 60)
    assert w.source.points.day_parts(SID, ACTIVE, D)[0].parts[f"covers_lock:{W}"] == 1
    assert not [x for x in asked if any(k.startswith(("INC", "AD", "SH")) for k in x[1])]


def test_the_chains_cut_of_a_pledged_lock_reads_as_an_unlock(w):
    who = TR.ck(1001)
    w.chain.events[D - 12] = [event("LendingBuyLongLockReduced") | {"extrinsic_idx": None}]
    w.chain.events[D - 12][0]["event"]["attributes"] = {"coldkey": who, "hotkey": TR.ck(2001), "netuid": 1, "amount": 700 * RAO}
    w.to(D - 10, deep=True)
    got = DbEvents(w.source, D - 10).lock_events(1, [who], D0, D - 10)
    assert [(e.block, e.kind, e.coldkey, e.amount) for e in got] == [(D - 12, "unlock", who, 700 * RAO)]


def test_a_lock_that_is_pledged_during_the_day_is_neither_released_nor_new(w):
    w.to(D - 10, deep=True)
    node = w.state
    node.locks[0] = (1001, 1, 2001, 20_000 * RAO, REG + 100)                        # 30,000 of its 50,000 went into a buy-long, without a lock event
    node.stake[1001][1] -= 30_000 * RAO
    node.longs.append((1, 1001, 30_000 * RAO))
    node.pledges.append((1, 1001, 2001, 30_000 * RAO, REG + 100))
    w.states.passed = lambda _sid: None
    w.svc.checks.step(w.chain.head, 0)
    w.to(D + 6)
    p, owner = w.source.points.day_parts(SID, ACTIVE, D)[0].parts, TR.ck(1001)
    assert p[f"lock:{owner}"] == 50_000 * RAO
    cut = w.checks_at()["cut"]["L30"]
    assert cut.value == 0.0 and cut.parts["new_locks"] == 0 and cut.parts["lock_release"] == 0
    assert next(iter(w.svc.outcome.state.wallets[1, owner].locks)).pledged == 30_000 * RAO


@pytest.mark.parametrize("linked", ["before", "after"])
def test_a_wallet_whose_whole_lock_is_pledged_is_found_at_the_start_and_at_the_end(w, linked):
    """SN114, 5FHrQMjz: nothing of it is left in the Lock map, only Lending.BuyLongLockedCollateral has it. Read at the window start, at the day point,
    around a transfer, and again for a wallet that is linked later."""
    node = w.state
    node.locks[:] = [x for x in node.locks if x[0] != 555]
    node.stake[555] = {1: 3_000 * RAO}
    node.longs.append((1, 555, 7_000 * RAO))
    node.pledges.append((1, 555, 3001, 7_000 * RAO, REG + 200))
    if linked == "before":
        w.to(D - 10, deep=True)
        link(w)
        w.states.passed = lambda _sid: None
    w.to(D + 6, deep=linked == "after")
    if linked == "after":
        link(w)
        assert w.step()
    p = w.source.points.day_parts(SID, ACTIVE, D)[0].parts
    assert p[f"lock_start_perm:{W}"] == p[f"lock:{W}"] == 7_000 * RAO and p[f"lock_start_rel:{W}"] == 0 and p[f"lock_mode:{W}"] == 1, w.svc.checks.note
    cut = w.checks_at()["cut"]["L30"]
    assert cut.value == 0.0 and cut.parts["new_locks"] == 0 and cut.parts["lock_release"] == 0
    got = read_wallet_locks(w.node.link(), [(1, W, D - 3)], lambda _b: None)[D - 3]
    assert CR.Values({5: got}).doc(5, f"LOCKS|1|{W}") == {"at": [7_000 * RAO, 7_000 * RAO], "permanent": True}


def test_the_mode_of_an_empty_lock_at_the_window_start_is_read_when_the_day_lacks_it(w):
    """the days of our start folder know the amounts at their start and not the mode. SN106 got no value, SN9 18.2 instead of 14.2 (replay of 23 Dec)"""
    node = w.state
    node.locks[:] = [x for x in node.locks if x[0] != 555]                         # nothing locked; permanent since before the window (node.modes)
    w.to(D + 6, deep=True)
    link(w, Cls.PAID)
    assert w.step()
    name, points = f"lock_start_mode:{W}", w.source.points
    part = points.day_parts(SID, ACTIVE, D)[0]
    assert part.parts[f"lock_start_perm:{W}"] == 0 and part.parts[name] == 1
    points.add_day_parts([replace(part, parts={k: v for k, v in part.parts.items() if k != name})])
    with as_owner(w.source.store.conn) as conn:
        conn.execute("DELETE FROM kept_check WHERE netuid = 1")
    assert w.step() and points.day_parts(SID, ACTIVE, D)[0].parts.get(name) == 1, w.svc.checks.note


def test_out_of_time_keeps_what_was_read_and_no_value(w):
    w.to(D - 10, deep=True)
    w.chain.head = D + 6
    w.nodes.poll()
    w.svc.catch_up()
    ticks = iter(range(0, 10**9, 7))
    w.svc.checks.clock = lambda: next(ticks)
    calls = 0
    while not w.svc.checks.step(D + 6, 10):
        assert w.source.points.cut_cursor() == D0 and w.checks_at() == {"cut": {}, "core_flow": {}}
        calls += 1
        assert calls < 60, w.svc.checks.note
    assert calls > 2 and w.checks_at()["cut"]["L30"].value == 0.0


def test_an_unread_value_is_no_value_and_no_zero(w):
    w.missing.add("E|1")                                                            # the epoch counter is absent: no epoch of the day is seen
    w.to(D - 10, deep=True)
    w.state.locks[:] = []                                                           # no lock on the whole chain: a failed read, never "nothing locked"
    w.to(D + 6)
    assert w.source.points.cut_cursor() == D0 and "lock maps empty" in w.svc.checks.note and w.view(1)[3] is None


def test_new_locks_of_the_day_and_a_payout_to_a_miner(w):
    w.to(D - 10, deep=True)
    w.state.locks[0] = (1001, 1, 2001, 50_300 * RAO, REG + 100)
    locked = {"coldkey": acc(1001), "hotkey": acc(2001), "netuid": 1, "amount": 300 * RAO}
    w.chain.events.setdefault(D - 5, []).append(event("StakeLocked") | {"event": {"module_id": SM, "event_id": "StakeLocked", "attributes": locked}})
    pay(w, 1, 1001, 777, 200, D - 4)
    table = w.state.table
    before = {CR.key(f"LOCK|{TR.ck(1001)}|1|{TR.ck(2001)}"): (50_000 * RAO).to_bytes(8, "little") + bytes(16) + (REG + 100).to_bytes(8, "little")}
    miner = {reads.key_account("OwnedHotkeys", TR.ck(777)): b"\4" + TR.raw(778), CR.key(f"UID|1|{TR.ck(778)}"): b"\7\0"}
    w.state.table = lambda b: table(b) | miner | (before if b < D - 5 else {})
    w.to(D + 6)
    p = w.source.points.day_parts(SID, ACTIVE, D)[0].parts
    assert p[f"payroll:{TR.ck(1001)}"] == 200 * RAO
    cut = w.checks_at()["cut"]["L30"]
    assert cut.parts["new_locks"] == pytest.approx(300) and cut.value == pytest.approx(100 * 300 / cut.parts["net_kept"])


def test_an_unsettled_wallet_takes_the_grade_out_unless_the_kept_value_does_not_depend_on_it(w, monkeypatch):
    monkeypatch.setattr("dtao_live.score.NEW_DAYS", 0)                                # it trades for a few days only
    def add(ck, sign):
        w.source.points.apply_detection([Member(SID, ck, Cls.PENDING, 9_771_500, None, sign)], [], w.source.points.detect_cursor())
    w.to(D + 6, deep=True)
    base = w.svc.cycle.rescore(SID)[View.L30].grade
    add(TR.ck(888), "undecided_control")                                            # holds nothing, locked nothing: the cut lock is the same either way
    assert base is not None and w.svc.cycle.rescore(SID)[View.L30].grade is None    # but nobody has shown that yet
    assert w.svc.checks.step(w.chain.head, 60)
    assert w.source.points.kept_checks(SID, "cut", D)[View.L30][2]["settled"] == [TR.ck(888)]
    assert w.step() and w.svc.cycle.rescore(SID)[View.L30].grade == base            # the next cycle has read its holding too: shown again
    assert w.source.points.day_parts(SID, ACTIVE, D)[0].parts[f"covers:{TR.ck(888)}"] == 1


def test_a_link_that_a_coldkey_swap_carried_stands_under_the_new_key():
    rows = [Member(SID, "O", Cls.OWNER_KEY, 1), Member(SID, "P", Cls.PAID, 5, None, "direct_payment", ((5, 1),))]
    who = Who.at(rows, 20, [(9, "P", "Q"), (25, "Q", "R")])
    assert who.linked == {"O", "Q"} and who.side_keys == {"O"} and Who.at([rows[0], replace(rows[1], cls=Cls.CONTROLLED)], 20, [(9, "P", "Q")]).side_keys == {"O", "P"} and Who.at(rows, 8, [(9, "P", "Q")]).linked == {"O", "P"}


@pytest.mark.usefixtures("routers")
def test_a_router_whose_window_start_was_read_on_another_day(w):
    """after the seed every start lock is known, so nobody had read the locks of the window start that the router's stake read needs"""
    w.source.points.apply_detection([Member(SID, W, Cls.ROUTER, ACTIVE, None, "payout_router")], [], w.source.points.detect_cursor())
    w.to(D + 6, deep=True)
    p = w.source.points.day_parts(SID, ACTIVE, D)[0].parts
    assert p[f"router_balance_start:{W}"] is not None and p[f"router_balance:{W}"] is not None
    with as_owner(w.source.store.conn) as conn:
        conn.execute("DELETE FROM cut_read WHERE block < %s", (D,))
    assert w.svc.checks._run(D, lambda: True), w.svc.checks.note
    assert w.source.points.day_parts(SID, ACTIVE, D)[0].parts[f"router_balance_start:{W}"] == p[f"router_balance_start:{W}"]


def test_the_control_wallet_of_router_stakes_is_not_one_with_a_pledged_lock(w):
    from dtao_live import cut_values
    from dtao_live.cut_reads import LOCKS, Values
    seen = []
    old, cut_values.read_stakes = cut_values.read_stakes, lambda _r, cks, _missing, control: (seen.append(control), {c: {} for c in cks})[1]
    try:
        doc = {"locks": {"1|A": [90.0e9, 0, []], "1|B": [60.0e9, 0, []]}, "modes": {}, "pledged": {"1|A": 80.0e9}}
        cut_values.read_stake_rows(w.node.link(), D - 40, None, ["R"], Values({D - 40: {LOCKS: __import__("json").dumps(doc).encode()}}))
    finally:
        cut_values.read_stakes = old
    assert (seen[0].coldkey, seen[0].least) == ("B", 60 * RAO - 10**6)


def paid_lock_leaves(w, late):
    """W, a paid wallet with a releasing lock of 7,000, sends 8,000 of its 10,000 away: half of the lock goes along and no lock event says so"""
    w.state.locks[-1] = (555, 1, 3001, 7_000 * RAO, D0 - 10)
    w.state.modes[555, 1] = True
    w.source.store.copy_rows([encode(D0 - 10, 0, ev(SM + ".PerpetualLockUpdated", {"coldkey": acc(555), "netuid": 1, "enabled": False}))])
    w.to(D - 10, deep=True)
    pay(w, 1, 1001, 555, 5_000, D - 8)
    paid = Member(SID, W, Cls.PAID, D - 8, None, "direct_payment", ((D - 8, 2),))

    def found():
        w.source.points.apply_detection([paid], [], w.source.points.detect_cursor())
    if not late:
        found()
    pay(w, 1, 555, 999, 8_000, D - 4)
    table = w.state.table
    key = CR.key(f"LOCK|{W}|1|{TR.ck(3001)}")

    def lock(mass, last):
        return {key: int(mass * RAO).to_bytes(8, "little") + bytes(16) + last.to_bytes(8, "little")}
    left = reads.rules().lock_now(7_000 * RAO, False, D - 4 - D0 + 10) / RAO / 2
    w.state.table = lambda b: table(b) | (lock(7_000, D0 - 10) if b < D - 4 else lock(left, D - 4))
    w.to(D + 6)
    if late:
        found()
        w.svc.checks.step(w.chain.head, 60)
    return w.source.points.day_parts(SID, ACTIVE, D)[0].parts


@pytest.mark.parametrize("late", [False, True])
def test_a_lock_that_left_a_paid_wallet_with_a_transfer_is_known(w, late):
    p = paid_lock_leaves(w, late)
    assert {k: v for k, v in p.items() if k.startswith("lock_ev:")} == {f"lock_ev:{D - 4}:0:move:{W}": pytest.approx(reads.rules().lock_now(7_000 * RAO, False, D - 4 - D0 + 10) / 2, rel=1e-6)}
    cut = w.checks_at()["cut"]["L30"]
    assert cut.grade == 5 and cut.parts["payroll"] == 5_000, "judged: the 5,000 alpha went to a miner, linked or not"


def test_a_paid_wallet_that_never_locked_asks_for_nothing(w):
    link(w, Cls.PAID)
    w.state.locks[-1] = (556, 1, 3001, 7_000 * RAO, REG + 200)
    w.state.modes = {(556, 1): False}
    w.to(D - 10, deep=True)
    pay(w, 1, 555, 999, 8_000, D - 4)
    w.to(D + 6)
    assert not [k for k in w.source.points.day_parts(SID, ACTIVE, D)[0].parts if k.startswith("lock_ev:")]
    assert w.source.store.conn.execute("SELECT count(*) FROM cut_read WHERE block BETWEEN %s AND %s", (D - 5, D - 4)).fetchone()[0] == 0


def test_a_former_owner_inside_the_window_is_one_message_and_no_reminder(w):
    from dtao_live.former_owner import HOLDS
    w.source.points.apply_detection([Member(SID, TR.ck(888), Cls.OWNER_KEY, ACTIVE + 100, None, HOLDS)], [], w.source.points.detect_cursor())
    w.to(D + 6, deep=True)
    w.svc.care()
    got = w.checks_at()
    assert got["cut"]["L30"].value is None and got["cut"]["L30"].why_null.startswith("former owner") and got["core_flow"]["L30"].value is None
    for _ in range(3):
        w.now += 90_000
        w.svc.care()
    sent = [t for t in w.said if "former owner" in t]
    assert len(sent) == 1 and "SN1 has no Owner cut lock" in sent[0] and not [t for t in w.sent if "former" in t or "after a change of owner" in t]


def test_the_first_pass_on_the_host_has_every_value(w):
    """`dtao-live once`: no time limit, so the first score block already has the last day point's values"""
    from dtao_live.service import all_checks
    w.chain.head = D + 6
    w.nodes.poll()
    assert w.svc.catch_up()
    all_checks(w.svc)
    assert w.source.points.cut_cursor() == D and w.svc.checks.due(D + 6) is None
    assert w.step(blocks=1, deep=True) and w.view(1)[3] == 0.0


def test_the_newest_block_is_the_day_point_itself(w):
    """the daily check read and stored its state, and then the score of the same pass did: the service ended with a duplicate key (block 9,817,409)"""
    w.to(D)
    assert w.svc.outcome.block == D == w.source.points.last_state_block() and w.source.points.cut_cursor() == D0
    w.to(D + 6)
    assert w.source.points.cut_cursor() == D and w.checks_at()["cut"]


def test_the_start_values_are_proven_against_the_published_scores(w):
    from dtao_live.seed import differences
    w.to(D + 6, deep=True)
    want = {str(s.netuid): {v.value: {"grade": None} | {k: {"value": None} for k in ("lock", "rug", "cut", "flow", "core_flow")} for v in View} for s in w.source.subnets(D)}
    n, bad = differences(w.source, D, want)
    assert n == 2 * 4 * 6 and bad
    for text in bad:
        sn, view, name = text.split(":")[0].split()
        value = float(text.rsplit(" ", 1)[1])
        if name == "grade":
            want[sn[2:]][view]["grade"] = value
        else:
            want[sn[2:]][view][name]["value"] = value
    assert differences(w.source, D, want) == (n, [])
    want["2"]["L30"]["lock"]["value"] += 0.5
    assert [x.split(":")[0] for x in differences(w.source, D, want)[1]] == ["SN2 L30 lock"]


def test_a_start_folder_of_mixed_files_is_refused(tmp_path):
    import hashlib
    import json

    from dtao_live import seed
    for name in seed.NEEDED:
        (tmp_path / name).write_text(name)
    with pytest.raises(SystemExit, match="START.json is missing"):
        seed.checked(tmp_path)
    (tmp_path / "START.json").write_text(json.dumps({"made_at": "now", "files": {n: hashlib.sha256(n.encode()).hexdigest() for n in seed.NEEDED}}))
    assert seed.checked(tmp_path)["made_at"] == "now"
    (tmp_path / "day_parts.jsonl.gz").write_text("of another run")
    with pytest.raises(SystemExit, match="day_parts.jsonl.gz is not the file"):
        seed.checked(tmp_path)


def test_who_and_covers():
    rows = [Member(SID, "O", Cls.OWNER_KEY, 1), Member(SID, "P", Cls.PAID, 5), Member(SID, "X", Cls.PAID, 1, 3), Member(SID, "U", Cls.PENDING, 1)]
    who = Who.at(rows, 4)
    assert covers_of(who) == {"keys": ["O"], "side": ["O"], "linked": ["O"], "maybe": ["U"]} and Who.at(rows, 5).linked == {"O", "P"}


def test_starts_before_the_chain_are_not_a_problem():
    assert CR.grid(D0, D)[0] <= D0 and CR.grid(D0, D)[-1] == D and all(b - a <= CR.GRID for a, b in zip(CR.grid(D0, D), CR.grid(D0, D)[1:], strict=False))
    assert CR.day_point(START) == D0


def test_a_day_point_that_is_done_is_not_worked_out_again(w):
    """three subnets without trading had no kept value, so the day point stayed due and every pass read it again"""
    w.state.act[2] = D + 100                                  # SN2 is registered but did not trade before D
    assert w.to(D + 6, deep=True) and w.source.points.cut_cursor() == D
    assert SubnetId(2, REG) in w.source.subnets(D) and not w.source.points.kept_checks(SubnetId(2, REG), "cut", D)
    assert w.svc.checks.due(D + 6) is None and w.svc.checks.step(D + 6, 45) is False
    w.svc.checks._run = lambda *_a: pytest.fail("worked out again")
    w.step()
    w.step()


def test_a_day_point_that_never_gets_done_is_one_message_and_no_more_reads(w):
    """whatever the reason: the same day point with the same wallet lists is worked out three times at most"""
    w.to(D + 6, deep=True)
    runs, real = [], w.svc.checks._run
    w.svc.checks._run = lambda d, go_on: runs.append(d) or real(d, go_on)
    w.svc.checks.changed = lambda sid, _d: sid == SID          # a fault in the code: it never counts as done
    for _ in range(8):
        w.step()
        w.svc.care()
    assert runs == [D] * CL.MOST_RUNS and w.source.points.cut_cursor() == D
    said = [t for t in w.said if "worked out" in t]
    assert len(said) == 1 and "SN1" in said[0] and "again and again" in said[0]
    SV.all_checks(w.svc)                                       # the command ends too
    w.to(D + CR.DAY + 6)                                       # the next day point is tried as usual
    assert runs[CL.MOST_RUNS:CL.MOST_RUNS + 1] == [D + CR.DAY]


def test_a_new_wallet_list_is_no_loop(w):
    w.to(D + 6, deep=True)
    for i in range(CL.MOST_RUNS + 2):                                                 # linked and not linked, in turn
        points = w.source.points
        if i % 2 == 0:
            row = Member(SID, W, Cls.CONTROLLED, 9_771_500 + 10 * i, None, "first_tao", ((9_771_500 + 10 * i, 1),), "made")
            points.apply_detection([row], [], points.detect_cursor())
        else:
            points.apply_detection([], [replace(row, to_block=row.from_block + 5)], points.detect_cursor())
        w.source.forget()
        w.step()
    assert w.svc.checks.stuck is None and w.svc.checks.due(w.chain.head) is None


@pytest.mark.parametrize("restart", [False, True])
def test_the_cycle_after_the_daily_step_still_knows_the_large_holders(w, restart):
    """the daily step stores a state without the lists near 10%, and the next cycles showed Rug risk "pending" until the next deep pass"""
    w.to(D - 10, deep=True)
    if restart:
        w.svc.cycle.proofs.clear()
    w.to(D + 6)
    r = {r.view: r for r in w.svc.outcome.results if r.sid == SID}
    assert w.source.points.cut_cursor() == D and r[View.L30].rug.value is not None and w.svc.shown.held == {}
    w.to(D + 20)
    assert w.svc.shown.held == {} and w.source.points.load_state(D + 20).near_proof[1]["block"] == D - 10
