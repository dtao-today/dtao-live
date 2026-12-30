"""PgSource (pairing from complete extrinsics, gamma, proxies), registration reads, SQD comparison, and the deploy files."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from dtao_live import bootstrap, events_check, reads, sqd, uids
from dtao_live.db import load_archive
from dtao_live.db.codec import ARCHIVE_NAMES, EXTRA_IDX, encode, from_chain
from dtao_live.db.store import EventStore
from dtao_live.events import MINING, moves_of_block
from dtao_live.detect import OwnerChange, archive_index
from dtao_live.model import Cls, Kind, Member, SubnetId
from dtao_live.owner_links import Change, Seen
from dtao_live.pgsource import PgSource
from dtao_live.settings import load
from dtao_live.tests.pgtest import BOTH, DSN, connect
from dtao_live.tests.test_db_store import AD, K, S, added, block, ev, h

SN = SubnetId(7, 5)
DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


@pytest.fixture(params=BOTH)
def src(request):
    return PgSource(EventStore(connect(request.param)))


def put(src, *blocks):
    src.store.commit_blocks(blocks, (blocks[-1].number, h(blocks[-1].number)))


def sold(who, alpha, n=7, xt=1):
    return ev(S + "StakeRemoved", [who, K[7], "5", str(alpha), n, "0"], xt)


def test_a_wallet_is_paired_from_the_whole_extrinsic(src):
    order = ev("LimitOrders.OrderExecuted", {"orderId": "0x1", "signer": K[2], "netuid": 7, "orderType": {"__kind": "LimitBuy"}, "amountIn": "9", "amountOut": "50"})
    events = [added(K[0], 50, 7, 1, 0), {**order, "eventIndex": 1}]
    put(src, block(10, events))
    whole = [m for m in moves_of_block(10, events, lambda n, _b: SN if n == 7 else None) if m.coldkey == AD[0]]
    assert src.moves(SN, [AD[0]], 0, 10) == whole and Kind.BUY not in {m.kind for m in whole}      # its own row alone would look like a buy
    assert [(m.kind, m.alpha) for m in src.moves(SN, [AD[2]], 0, 10)] == [(Kind.BUY, 50)]


def test_a_transfer_between_wallets_and_to_another_subnet(src):
    inside = [sold(K[0], 40), added(K[1], 40), ev(S + "StakeTransferred", [K[0], K[1], K[7], 7, 7, "5"])]
    across = [sold(K[1], 30, 7, 2), added(K[1], 12, 8, 2), ev(S + "StakeSwapped", [K[1], K[7], 7, 8, "5"], 2)]
    put(src, block(10, inside), block(11, across))
    assert [(m.kind, m.alpha, m.peer) for m in src.moves(SN, [AD[1]], 0, 11)] == [(Kind.XFER_IN, 40, AD[0]), (Kind.SELL, 30, None)]
    assert [(m.kind, m.alpha) for m in src.moves(SubnetId(8, 5), [AD[1]], 0, 11)] == [(Kind.BUY, 12)]
    assert src.moves(SubnetId(7, 10), [AD[1]], 0, 10) == []           # nothing of the registration block itself or before


def test_a_gamma_mint_is_counted_once_also_when_the_minter_is_on_the_list(src):
    mint = ev(S + "GammaMinted", {"netuid": 7, "coldkey": K[0], "hotkey": K[7], "tao": "900", "alpha": "5", "value": "1", "gamma": "1"})
    put(src, block(10, [mint, added(K[0], 3, 7, 1)]))
    ms = src.moves(SN, ["", AD[0]], 0, 10)
    assert sorted((m.kind.value, m.tao) for m in ms) == [("buy", 5), ("gamma_in", 900)]


def test_a_registration_burn_that_is_stored_already_is_no_gamma(src):
    """rows as every release since 0.2.10 stores them: the mint with its amounts, the spend as it came, each with a number of another kind"""
    def burn(place, tao, gamma, xt, service=MINING):
        at = {"netuid": 7, "hotkey": AD[5]}
        return [from_chain(place, {"extrinsic_idx": xt, "event": {"module_id": "SubtensorModule", "event_id": "GammaMinted", "attributes": at | {
                    "coldkey": AD[0], "daily_spend_cap": None, "tao": tao, "alpha": 5, "value": 1, "gamma": gamma}}}),
                from_chain(place + 1, {"extrinsic_idx": xt, "event": {"module_id": "SubtensorModule", "event_id": "GammaSpent", "attributes": at | {"service": service, "amount": gamma}}})]
    records = [*burn(3, 900, 11, 1), *burn(5, 40, 12, 2, AD[6]), *burn(7, 60, 13, 3)[:1], *burn(8, 70, 14, 4)]
    numbers = archive_index([e["name"] for e in records])
    rows = [encode(10, EXTRA_IDX + i if n is None else n, e | {"eventIndex": EXTRA_IDX + i if n is None else n}) for i, (e, n) in enumerate(zip(records, numbers, strict=True))]
    put(src, replace(block(10, []), rows=rows, event_count=len(rows)))
    assert [(r.name.split(".")[1], r.raw is None) for r in src.store.rows(10, 10)] == [("GammaMinted", True)] * 4 + [("GammaSpent", False)] * 3
    for want in (["", AD[0]], [""], None):                                       # the payer is on the list; only the subnet; every wallet of the subnet
        assert [(m.kind, m.tao) for m in src.moves(SN, want, 0, 10)] == [(Kind.GAMMA_IN, 40), (Kind.GAMMA_IN, 60)]
    assert src.moves(SN, [AD[0]], 0, 10) == []


def test_a_life_is_extended_and_forgotten(src):
    put(src, block(10, [added(K[0], 1)]))
    assert len(src.moves(SN, [AD[0]], 0, 10)) == 1
    put(src, block(11, [added(K[0], 2), added(K[1], 3, 7, 2)]))
    assert [m.alpha for m in src.moves(SN, [AD[0], AD[1]], 0, 11)] == [1, 2, 3] and [m.alpha for m in src.moves(SN, [AD[0]], 10, 11)] == [2]
    src.store.conn.execute("DELETE FROM stake_leg WHERE block = 10")
    assert len(src.moves(SN, [AD[0]], 0, 11)) == 2
    src.forget()
    assert [m.alpha for m in src.moves(SN, [AD[0]], 0, 11)] == [2]


def test_the_first_own_act_is_not_what_came_in(src):
    moved = ev(S + "StakeTransferred", [K[0], K[1], K[5], 7, 7, "1"])
    put(src, block(10, [added(K[0], 5)]), block(11, [sold(K[0], 2), added(K[1], 2), moved]), block(12, [added(K[1], 3, 9)]))
    assert src.first_acts([AD[0], AD[1], AD[2]], 11) == {AD[0]: (10, 0)}                      # K1 only received
    assert src.first_acts([AD[0], AD[1]], 12) == {AD[0]: (10, 0), AD[1]: (12, 0)}             # its own buy, on another subnet


def test_an_account_in_use_and_an_empty_one():
    head = reads.prefix("System", "Account")
    key = lambda ck: head + reads.key_account("Account", ck).removeprefix(reads.prefix("SubtensorModule", "Account"))  # noqa: E731
    info = lambda nonce, free: nonce.to_bytes(4, "little") + b"\1\0\0\0" * 3 + free.to_bytes(8, "little") + bytes(32)  # noqa: E731
    node = Uids({key(AD[0]): info(0, 5), key(AD[1]): info(3, 0), key(AD[2]): info(0, 0)})
    assert uids.was_used(reads.Link(node.connect), AD[:4]) == {AD[0]: True, AD[1]: True, AD[2]: False, AD[3]: False}
    with pytest.raises(reads.ReadError, match="too short"):
        uids.was_used(reads.Link(Uids({key(AD[0]): b"\1" * 8}).connect), AD[:1])


def test_transfers_swaps_and_standing_proxies(src):
    def proxy(name, to, n=1):
        return ev(f"Proxy.{name}", {"delegator": K[0], "delegatee": to, "proxyType": {"__kind": "Any"}, "delay": 0}, n)
    put(src, block(10, [ev("Balances.Transfer", {"from": K[0], "to": K[1], "amount": "7"}), proxy("ProxyAdded", K[1]), proxy("ProxyAdded", K[2])]),
        block(11, [proxy("ProxyRemoved", K[1]), ev(S + "ColdkeySwapped", {"oldColdkey": K[3], "newColdkey": K[4]})]))
    assert [(t.src, t.dst, t.amount) for t in src.tao_transfers([AD[1]], 0, 11)] == [(AD[0], AD[1], 7)]
    assert src.delegates(AD[0], 11) == ([(AD[2], "Any")], False) and src.delegates(AD[0], 10) == ([(AD[1], "Any"), (AD[2], "Any")], False) and src.delegates(AD[1], 11) == ([], False)
    assert [(s.block, s.old, s.new) for s in src.swaps(11)] == [(11, AD[3], AD[4])]


def test_acts_count_only_on_subnets_that_exist_and_from_their_registration_on(src):
    put(src, block(10, [sold(K[0], 5, 7), added(K[0], 5, 8, 2), added(K[0], 5, 9, 3)]), block(20, [added(K[0], 5, 7), added(K[1], 5, 8, 2)]), block(30, [added(K[0], 5, 8)]))
    now = lambda *regs: [reads.Subnet(SubnetId(n, reg), AD[4], AD[6], 1, AD[4]) for n, reg in regs]  # noqa: E731
    src.owners(now((7, 5), (8, 5), (9, 5)), (), 30, ())
    assert src.acts_on([AD[0], AD[1]], 30) == {AD[0]: {7: 10, 8: 10, 9: 10}, AD[1]: {8: 20}}
    src.owners(now((7, 5), (8, 20)), (), 30, ())
    assert src.acts_on([AD[0], AD[1]], 30) == {AD[0]: {7: 10, 8: 30}, AD[1]: {}}, "SN8 is another subnet now, SN9 is gone; the registration block itself is not counted"


def test_the_owner_of_a_removed_subnet_counts_no_more_and_a_former_owner_of_one_that_exists_does(src):
    src.points.owners_seen = lambda: [Seen(7, 5, 8, AD[1]), Seen(7, 5, 12, AD[2]), Seen(8, 5, 8, AD[3]), Seen(9, 5, 8, AD[4])]
    now = [reads.Subnet(SubnetId(7, 5), AD[2], AD[6], 1, AD[2]), reads.Subnet(SubnetId(8, 25), AD[5], AD[6], 1, AD[5]), reads.Subnet(SubnetId(9, 5), None, None, None)]
    got = [(e.netuid, e.reg_block, e.start, e.end, set(e.keys)) for e in src.owners(now, (), 30, ()).eras]
    assert got == [(7, 5, 5, 12, {AD[1]}), (7, 5, 12, None, {AD[2]}), (8, 25, 25, None, {AD[5]}), (9, 5, 5, None, {AD[4]})], "one that could not be read now still exists"


def test_an_owner_read_after_the_block_asked_for_is_not_known_yet(src):
    """SN89 on 28 Dec 2026: asked for an older block, the new key was there and the swap that made it the same owner was not, so it looked like a sale"""
    put(src, block(20, [ev(S + "ColdkeySwapped", {"oldColdkey": K[1], "newColdkey": K[2]})]), block(30, [added(K[5], 1)]))
    src.points.owners_seen = lambda: [Seen(7, 5, 8, AD[1]), Seen(7, 5, 25, AD[2])]
    eras = lambda hi, owner: [(e.start, e.end, set(e.keys)) for e in src.owners([reads.Subnet(SubnetId(7, 5), owner, AD[6], 1, owner)], src.swaps(hi), hi, ()).eras]  # noqa: E731
    assert eras(15, AD[1]) == [(5, None, {AD[1]})] and eras(30, AD[2]) == [(5, None, {AD[1], AD[2]})]
    src.points.owners_seen = lambda: []
    told = lambda hi, owner: [(e.start, e.end) for e in src.owners([reads.Subnet(SubnetId(7, 5), owner, AD[6], 1, owner)], (), hi, [Change(25, 7, AD[1], AD[3])]).eras]  # noqa: E731
    assert told(15, AD[1]) == [(5, None)] and told(30, AD[3]) == [(5, 25), (25, None)], "a change that comes with the release, too"


def test_a_new_proxy_is_no_owner_key_and_a_change_has_its_event_block(src):
    def proxy(to, n=1):
        return ev("Proxy.ProxyAdded", {"delegator": K[0], "delegatee": to, "proxyType": {"__kind": "Any"}, "delay": 0}, n)
    put(src, block(10, [proxy(K[1]), proxy(K[2])]), block(13, [ev(S + "SubnetOwnerChanged", {"netuid": 7, "oldColdkey": K[4], "newColdkey": K[0]})]))
    key = Member(SN, AD[1], Cls.OWNER_KEY, 1)
    now = reads.Subnet(SN, AD[0], AD[6], 1, AD[5])
    src.points.owner_changes = lambda _sid, _lo, _hi, _now: [(15, AD[4], AD[0], 9)]
    got = src.owner_read(now, 5, 15, (), [key, Member(SN, AD[2], Cls.PAID, 1)])
    assert got.keys == {AD[0], AD[5]} and got.changes == (OwnerChange(13, AD[4], AD[0], 9),)
    assert src.owner_read(now, 5, 15, (), []).keys == {AD[0], AD[5]}


def test_who_controls_a_pure_proxy_owner_is_an_owner_key(src):
    def proxy(name, to, kind, n=1):
        return ev(f"Proxy.{name}", {"delegator": K[0], "delegatee": to, "proxyType": {"__kind": kind}, "delay": 0}, n)
    made = ev("Proxy.PureCreated", {"pure": K[0], "who": K[1], "proxyType": {"__kind": "Any"}, "disambiguationIndex": 0})
    put(src, block(10, [made]), block(11, [proxy("ProxyAdded", K[2], "Any"), proxy("ProxyAdded", K[3], "Staking")]), block(12, [proxy("ProxyRemoved", K[1], "Any")]))
    now = reads.Subnet(SN, AD[0], AD[6], 1, AD[5])
    src.points.owner_changes = lambda _sid, _lo, _hi, _now: []
    assert src.owner_read(now, 5, 10, (), []).keys == {AD[0], AD[5], AD[1]}                   # its creator, although nobody was an owner key before
    assert src.owner_read(now, 5, 11, (), []).keys == {AD[0], AD[5], AD[1], AD[2]}            # an Any proxy, never the Staking one
    assert src.owner_read(now, 5, 12, (), []).keys == {AD[0], AD[5], AD[2]}
    assert src.owner_read(now, 5, 12, (), [Member(SN, AD[3], Cls.OWNER_KEY, 1)]).keys == {AD[0], AD[5], AD[2]}             # a row it has does not make it one


# ---- SQD comparison
def answer(blocks):
    def post(_url, body):
        q = json.loads(body)
        lines = [{"header": {"number": n}, "events": [{k: v for k, v in e.items() if k != "eventIndex"} for e in ev_]} for n, ev_ in blocks.items() if q["fromBlock"] <= n <= q["toBlock"]]
        if not lines or lines[-1]["header"]["number"] != q["toBlock"]:
            lines.append({"header": {"number": q["toBlock"]}})
        return "\n".join(map(json.dumps, lines[:1])).encode()              # one block per answer: the reader must go on by itself
    return post


def differing(src, post, lo=10, hi=13):
    pieces = events_check.sqd_events("https://x", lo, hi, ARCHIVE_NAMES, post)
    return [text for first, last, theirs in pieces for _n, text in events_check.compare(src, theirs, first, last)]


def test_stored_events_against_sqd(src):
    events = {10: [added(K[0], 5), ev("Balances.Transfer", {"from": K[0], "to": K[1], "amount": "3"})], 12: [sold(K[0], 2)]}
    put(src, *(block(n, events.get(n, [])) for n in range(10, 14)))
    assert differing(src, answer(events)) == []
    events[12] = [sold(K[0], 3)]
    assert differing(src, answer(events)) == ["block 12: 1 stored, 1 at SQD"]
    with pytest.raises(reads.ReadError):
        differing(src, lambda _u, _b: b"")


# ---- registration reads
class Uids:
    def __init__(self, table):
        self.table, self.seen = table, 0

    def connect(self):
        return self

    def close(self):
        pass

    def rpc_request(self, method, params):
        if method == "chain_getBlockHash":
            return {"result": h(params[0])}
        self.seen += 1
        t = {reads.NUMBER_KEY: int(params[1], 16).to_bytes(4, "little"), **self.table}
        return {"result": [{"block": params[1], "changes": [[k, None if t.get(k) is None else "0x" + t[k].hex()] for k in params[0]]}]}


def test_was_miner_reads_every_hotkey_of_the_coldkey():
    two = bytes([2 << 2]) + b"\1" * 32 + b"\2" * 32
    hot = reads.ss58(b"\2" * 32)
    node = Uids({reads.key_account("OwnedHotkeys", AD[0]): two, reads.key_account("OwnedHotkeys", AD[1]): b"\0", uids.uid_key(7, hot): b"\5\0"})
    asks = [(7, AD[0], 100), (8, AD[0], 100), (7, AD[1], 100), (7, AD[2], 100)]
    assert uids.was_miner(reads.Link(node.connect), asks) == dict(zip(asks, (True, False, False, False), strict=True))
    broken = Uids({reads.key_account("OwnedHotkeys", AD[0]): two[:-1]})
    assert uids.was_miner(reads.Link(broken.connect), asks[:1]) == {}                       # not decoded = not answered, never False


# ---- deploy files
def test_a_tcp_database_a_wrong_range_and_an_unknown_key_are_refused(tmp_path):
    good = (DEPLOY / "config.example.toml").read_text()
    for a, b, why in (("host=/var/run/postgresql", "host=10.0.0.5", "local socket"), ('publish_mode = "dry"', 'publish_mode = "dry"\ncycle_s = 5', "outside"),
                      ('publish_mode = "dry"', 'publish_mode = "dry"\nblob_token = "x"', "unknown settings")):
        p = tmp_path / "c.toml"
        p.write_text(good.replace(a, b, 1))
        with pytest.raises(SystemExit, match=why):
            load(p)


MINING_HEX = "0x" + b"modlsubtensrmining".ljust(32, b"\0").hex()


def mint_and_spend(form, gamma, xt, tao, service=None):
    """the events of one extrinsic, as SQD writes them (accounts as hex, amounts as text, no number of the event) or as the node does; service None: a mint alone"""
    hot = {"netuid": 7, "hotkey": K[5] if form == "sqd" else AD[5]}
    mint = hot | {"coldkey": K[0] if form == "sqd" else AD[0], "tao": tao, "alpha": 5, "value": 1, "gamma": gamma}
    if form == "sqd":
        mint = {k: str(v) if type(v) is int and k != "netuid" else v for k, v in mint.items()}
        spend = hot | {"service": service, "amount": str(gamma)}
        return [{"name": S + n, "args": a, "extrinsicIndex": xt} for n, a in (("GammaMinted", mint), ("GammaSpent", spend)) if n == "GammaMinted" or service]
    spend = hot | {"service": service and reads.ss58(bytes.fromhex(service[2:])), "amount": gamma}
    return [{"extrinsic_idx": xt, "event": {"module_id": "SubtensorModule", "event_id": n, "attributes": a}} for n, a in (("GammaMinted", mint | {"daily_spend_cap": None}), ("GammaSpent", spend)) if n == "GammaMinted" or service]


@pytest.mark.parametrize("silent_from", [None, 10_000, 0])
def test_registration_burns_of_the_past_are_no_gamma(src, tmp_path, silent_from):
    """a new installation reads its past from the portal, and from the archive node where the portal is silent for too long. With every mint of the days the windows reach it needs the spends too, or each
    registration counts as gamma that came in under a runtime that writes its burn down so (605 did, 606 took it back). silent_from: so far into the piece the portal says nothing, once; the next 500 blocks come from the node"""
    old = sqd.FIRST
    new = old + sqd.PIECE

    def events(form):
        def at(xt, tao, service=None):
            return mint_and_spend(form, 10 + xt, xt, tao, service)
        return {old + 10: at(1, 7_000, MINING_HEX),                                                  # before the days the windows reach: no spends are asked for
                new + 10: [*at(1, 900, MINING_HEX), *at(2, 40, K[6]), *at(3, 60)],                       # a burn, a customer at a service, a mint alone
                new + 10_010: [*at(1, 901, MINING_HEX), *at(2, 41, K[6]), *at(3, 61)]}
    of_portal, of_node, silent, asked = events("sqd"), events("node"), [silent_from is not None], []

    def portal(_url, body):
        q = json.loads(body)
        lo, hi, names = q["fromBlock"], q["toBlock"], q["events"][0]["name"]
        if silent[0] and lo == new + silent_from:
            silent[0] = False
            raise sqd.Silent("nothing for 30 minutes")
        if silent[0] and lo < new + silent_from <= hi:
            hi = new + silent_from - 1
        blocks = [n for n in of_portal if lo <= n <= hi and any(e["name"] in names for e in of_portal[n])]
        return "\n".join(json.dumps({"header": {"number": n}, "events": [e for e in of_portal.get(n, []) if e["name"] in names]}) for n in sorted({*blocks, hi})).encode()

    def ask(n, _what, _fn, tries):
        asked.append(n)
        return None, of_node.get(n, [])
    boot = SimpleNamespace(told=SimpleNamespace(clock=lambda: 0.0, say=print), ask=ask)
    sqd.pull_all(tmp_path, old, new + sqd.PIECE - 1, "https://sqd.example", portal, new, node=bootstrap.by_node(boot))
    assert asked == ([] if silent_from is None else list(range(new + silent_from, new + silent_from + sqd.BY_NODE)))
    for layer, folder in enumerate(sqd.folders(tmp_path)):
        for c in load_archive.chunks_of(folder, layer):
            load_archive.load_chunk(src.store, c)
    assert [r.name.split(".")[1] for r in src.store.rows(old, old + 20)] == ["GammaMinted"]
    assert [m.tao for m in src.moves(SubnetId(7, old - 1), None, new - 1, new + sqd.PIECE) if m.kind is Kind.GAMMA_IN] == [40, 60, 41, 61]


def test_on_postgres_every_name_is_there_before_the_loaders_start(tmp_path):
    """else the second one that needs a new name waits until the first one has finished its piece. Two real processes"""
    if not DSN:
        pytest.skip("NOT TESTED: no Postgres (set DTAO_TEST_DSN)")
    conn = connect("postgres")
    both = [sqd.Piece(sqd.FIRST + n * sqd.PIECE, sqd.FIRST + (n + 1) * sqd.PIECE - 1) for n in range(2)]
    of = {p.lo + 10: mint_and_spend("sqd", 11, 1, 900, MINING_HEX) for p in both}

    def portal(_url, body):
        q = json.loads(body)
        return "\n".join(json.dumps({"header": {"number": n}, "events": [e for e in of.get(n, []) if e["name"] in q["events"][0]["name"]]})
                         for n in sorted({*(n for n in of if q["fromBlock"] <= n <= q["toBlock"]), q["toBlock"]})).encode()
    sqd.pull_all(tmp_path, both[0].lo, both[1].hi, "https://sqd.example", portal, 0)
    base, extra = sqd.folders(tmp_path)
    before = []

    class Pool(load_archive.ProcessPoolExecutor):
        def __init__(self, workers, **k):
            before.append((workers, {n for n, in conn.execute("SELECT name FROM event_name").fetchall()}))
            super().__init__(workers, **k)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(load_archive, "ProcessPoolExecutor", Pool)
        load_archive.load(DSN, load_archive.plan([base], [extra]), 2)
    (workers, names), = before
    store = EventStore(conn)
    rows = store.rows(both[0].lo, both[1].hi)
    assert workers == 2 and S + "GammaSpent" in names and {r.name for r in rows} <= names and len(rows) == 4
    assert [m for m in PgSource(store).moves(SubnetId(7, sqd.FIRST - 1), None, both[0].lo - 1, both[1].hi) if m.kind is Kind.GAMMA_IN] == []
