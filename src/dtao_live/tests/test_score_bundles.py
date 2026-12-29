"""bundles.py and the event store: swaps of linked wallets, the reads file, store segments."""
from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path

import pytest

from dtao_live.bundles import Reads, carry_swaps, gamma_blocks, joined_keys, members_by_subnet, pairs_needed, rekey, score_all
from dtao_live.events import GAMMA_KEY, address, coldkey_swaps_of_block
from dtao_live.ledger import Ledger
from dtao_live.model import RAO, Cls, Kind, Member, Move, SubnetId, View
from dtao_live.pages.inputs import write_results
from dtao_live.score import flow_check

KEY, OLD, NEW, HOP = (address("0x" + c * 64) for c in "1234")
SID = SubnetId(5, 100)
SWAP = 5000
SWAPS = [(SWAP, OLD, NEW)]


def mv(ck: str, kind: Kind, block: int, peer: str | None = None, idx: int = 1) -> Move:
    return Move(SID, block, idx, ck, None, kind, 10 * RAO, RAO if kind is Kind.SELL else None, peer)


def paid(ck: str, block: int, sign: str = "") -> Member:
    return Member(SID, ck, Cls.PAID, block, sign=sign, evidence=((block, 1),))


# ---------------------------------------------------------------- swaps
def test_both_rows_of_a_swapped_wallet_become_one_under_the_new_key() -> None:
    rows, keys = carry_swaps([paid(OLD, 1000), paid(NEW, 1000, "coldkey_swap")], SWAPS)
    assert {m.coldkey for m in rows} == {NEW}
    assert keys == {NEW: {OLD: (0, SWAP), NEW: (SWAP, None)}}
    assert carry_swaps([paid(NEW, 1000, "coldkey_swap")], SWAPS)[1] == keys          # the old row may be closed


def test_a_swap_before_the_first_payment_or_into_the_owner_side_is_not_followed() -> None:
    assert carry_swaps([paid(OLD, SWAP + 1)], SWAPS)[0][0].coldkey == OLD
    rows, _ = carry_swaps([paid(OLD, 1000), Member(SID, NEW, Cls.OWNER_KEY, 100)], SWAPS)
    assert rows[0].coldkey == OLD


def test_the_trades_of_a_wallet_that_swapped_into_the_owner_side_are_the_owner_sides_own() -> None:
    """HOP -> OLD -> NEW, and NEW is linked. A key that has a row of its own is a wallet of its own"""
    into = [(SWAP - 1000, HOP, OLD), *SWAPS]
    linked = [Member(SID, NEW, Cls.CONTROLLED, 6000)]
    assert joined_keys(linked, {}, into) == {NEW: {NEW: (0, None), OLD: (0, None), HOP: (0, None)}}
    assert joined_keys([*linked, paid(OLD, 1000)], {}, into) == {} == joined_keys([paid(NEW, 6000)], {}, into)


def test_sales_of_every_key_count_but_transfers_out_only_in_the_tenure() -> None:
    _, keys = carry_swaps([paid(OLD, 1000)], SWAPS)
    ms = [mv(OLD, Kind.SELL, SWAP + 9), mv(OLD, Kind.XFER_OUT, SWAP + 9, KEY), mv(NEW, Kind.XFER_OUT, SWAP - 9, KEY), mv(NEW, Kind.XFER_OUT, SWAP + 9, KEY),
          mv(HOP, Kind.XFER_IN, 2000, OLD)]
    got = rekey(ms, keys)
    assert [(m.kind, m.block) for m in got[NEW]] == [(Kind.SELL, SWAP + 9), (Kind.XFER_OUT, SWAP + 9)]
    assert got[HOP][0].peer == NEW and OLD not in got


def test_pairs_name_every_key() -> None:
    assert pairs_needed({5: [paid(OLD, 1000), dataclasses.replace(paid(HOP, 1000), to_block=1500)]}, SWAPS) == sorted([(5, OLD), (5, NEW)])


# ---------------------------------------------------------------- the reads file
SD = {"netuid": 5, "reg_block": 100}


def pool(block: int) -> dict:
    return {"sid": SD, "block": block, "tao_in": 1000 * RAO, "alpha_in": 1000 * RAO, "alpha_out": 3000 * RAO, "alpha_burned": 0,
            "protocol_alpha": 1000 * RAO, "price_rao": RAO}


DOC = {
    "block": 2_000_000, "block_hash": "0xab", "subnets": {"5": {"sid": SD, "owner_coldkey": KEY, "owner_hotkey": "h", "hotkey_coldkey": KEY, "activation": 200}},
    "pools": {"5": pool(2_000_000)}, "starts": {"30": {"5": 1_784_000}, "180": {"5": 704_000}},
    "pool_starts": {"30": {"5": pool(1_784_000)}, "180": {"5": pool(704_000)}},
    "wallets": {f"5|{KEY}": {"sid": SD, "block": 2_000_000, "coldkey": KEY, "alpha": 400 * RAO, "collateral": 0,
                             "locks": [{"coldkey": KEY, "hotkey": "h", "locked": 300 * RAO, "releasing": 0}]}},
    "locks_on_owner": {"5": []}, "near": {"5": []}, "near_proof": {}, "missing": {}, "calls": {}}
OWNER = Member(SID, KEY, Cls.OWNER_KEY, 100)


def run(doc: dict, members: list[Member] | None = None) -> dict:
    return score_all(Reads(doc), {5: members if members is not None else [OWNER]}, [], lambda *_a: [])[5]


def changed(**over) -> dict:
    return {**copy.deepcopy(DOC), **over}


def test_a_complete_reads_file_gives_values() -> None:
    r = run(DOC)[View.L30]
    assert (r.block, r.lock.value) == (2_000_000, pytest.approx(15.0))
    assert r.flow.value is None and "trail" in (r.flow.why_null or ""), "a reads file has no events, so nobody can follow the owner's alpha"
    assert r.rug.parts["unlocked"] == pytest.approx(100)


@pytest.mark.parametrize(("over", "check", "word"), [
    ({"near": {"5": None}, "missing": {"near:5": "not proven"}}, "rug", "not proven"),
    ({"locks_on_owner": {"5": None}, "missing": {"locks": "lock maps empty"}}, "lock", "lock maps empty"),
    ({"pools": {"5": None}, "missing": {"pool:5": "alpha_out is zero"}}, "lock", "alpha_out"),
    ({"wallets": {}, "missing": {f"wallet:5:{KEY}": "stake not read"}}, "lock", "stake not read")])
def test_a_gap_in_the_reads_reaches_the_check_with_its_reason(over: dict, check: str, word: str) -> None:
    c = getattr(run(changed(**over))[View.L30], check)
    assert c.value is None and word in (c.why_null or "")


def test_a_gap_of_another_subnet_changes_nothing() -> None:
    assert run(changed(missing={"pool:55": "x", "near:55": "x", f"wallet:55:{KEY}": "x"}))[View.L30].rug.value is not None


def test_never_started_subnet_has_a_flow_of_zero_since_its_registration() -> None:
    none = {"30": {"5": None}, "180": {"5": None}}
    b = Reads(changed(starts=none, pool_starts=none, missing={"pool_start_30:5": "trading never started"})).bundle(SID, [OWNER], [], lambda *_a: [])
    b.ledgers = {False: Ledger(), True: Ledger()}
    assert b.window_start[30] == 100 and flow_check(b, View.K30).value == 0


def test_an_old_reads_file_is_refused() -> None:
    doc = copy.deepcopy(DOC)
    del doc["pools"]["5"]["protocol_alpha"]
    with pytest.raises(ValueError, match="protocol_alpha"):
        run(doc)


def test_members_file_forms_and_the_results_writer(tmp_path: Path) -> None:
    row = dataclasses.asdict(paid(OLD, 1000))
    text = json.loads(json.dumps([row]))
    assert members_by_subnet({"members": text}) == members_by_subnet({"5": text}) == {5: [paid(OLD, 1000)]}
    write_results(tmp_path / "r.json", 2_000_000, "0xab", {5: run(DOC)})
    assert set(json.loads((tmp_path / "r.json").read_text())["results"]["5"]) == {"L30", "L180", "K30", "K180"}


# ---------------------------------------------------------------- the event store
def test_swap_event_in_both_shapes() -> None:
    old, new = "0x" + "2" * 64, "0x" + "3" * 64
    for args in ({"oldColdkey": old, "newColdkey": new}, [old, new, "1"]):
        assert coldkey_swaps_of_block(9, [{"name": "SubtensorModule.ColdkeySwapped", "args": args}]) == [(9, 0, OLD, NEW)]


def test_gamma_blocks_of_the_last_180_days_per_leg() -> None:
    end, lo = 2_000_000, 2_000_000 - 180 * 7200

    def g(block: int, kind: Kind, source: str) -> Move:
        return Move(SID, block, 0, GAMMA_KEY, None, kind, 0, 1, source=source)
    life = [g(lo, Kind.GAMMA_IN, "GammaMinted"), *[g(lo + 1, Kind.GAMMA_IN, "GammaMinted")] * 2, g(end, Kind.GAMMA_IN, "GammaEmissionMinted"),
            g(end, Kind.GAMMA_OUT, "GammaEmissionMinted")]
    got = gamma_blocks([SID], end, lambda _s, cks, a, b: [m for m in life if m.coldkey in cks and a < m.block <= b])
    assert got == {"5": {"gamma_in_mint": [lo + 1], "gamma_in_routed": [end], "gamma_out": [end]}}


def test_the_bundle_names_the_block_of_the_start_call() -> None:
    def opened(activation):
        doc = changed()
        doc["subnets"]["5"]["activation"] = activation
        return Reads(doc).bundle(SubnetId(5, 100), [], [], lambda *_a: []).opened
    assert (opened(200), opened(None)) == (199, None)
