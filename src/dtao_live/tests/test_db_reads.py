"""reads.py and holders.py on a fake node (no network): keys are built by the same public hashing the chain uses, values are SCALE bytes."""
from __future__ import annotations

import dataclasses
import json

import pytest

from dtao_live import holders, reads
from dtao_live.locks import pledged_now
from dtao_live.model import LENT_CASH, LockPoint
from dtao_live.publish import public_reason
from dtao_live.reads import ReadError

RAO = 10**9
HEAD, REG = 9_770_000, 5_000_000


def raw(i: int) -> bytes:
    return i.to_bytes(32, "big")


def ck(i: int) -> str:
    return reads.ss58(raw(i))


def h(block: int) -> str:
    return f"0x{block:064x}"


def u64(x: int | None) -> bytes | None:
    return None if x is None else int(x).to_bytes(8, "little")


class Node:
    """The chain's state in plain fields; `glitch` {method: [answers]} lets a test break the first answers of a method."""

    def __init__(self, netuids=(1, 2)):
        self.netuids = [0, *netuids]
        self.owner = {n: 1000 + n for n in netuids}
        self.hot = {n: 2000 + n for n in netuids}
        self.act: dict[int, int | None] = {n: REG + 10 for n in netuids}
        self.pool = {n: dict(tao=5_000 * RAO, a_in=100_000 * RAO, a_out=1_000_000 * RAO, burned=None, protocol=None) for n in netuids}
        self.stake = {self.owner[n]: {n: 100_000 * RAO} for n in netuids}        # coldkey number -> netuid -> rao
        self.big = {n: 3000 + n for n in netuids}                                # the subnet's large hotkey: everybody but the owner stakes to it
        self.big_owner = {n: 9_000 + n for n in netuids}
        for n in netuids:
            self.stake[9_000 + n] = {n: 900_000 * RAO}                           # a holder of everything else
        self.delegates_answer = True
        self.locks = [(self.owner[n], n, self.hot[n], 50_000 * RAO, HEAD) for n in netuids]
        self.modes = {(self.owner[n], n): False for n in netuids}
        self.longs: list[tuple[int, int, int]] = []                              # netuid, coldkey, collateral; a tenth of it is the TAO they took, half of it the alpha
        self.buys: list[tuple[int, int, int, int, int]] = []                     # netuid, coldkey, collateral, TAO and alpha it took: the buy-longs
        self.lost = set()                                                        # maps that give no answer
        self.lift_off = 0                                                        # what the chain's total of that TAO is off by
        self.pledges: list[tuple[int, int, int, int, int]] = []                   # netuid, coldkey, hotkey, mass, last_update of a lock behind a buy-long
        self.deposits: dict[tuple[int, int], int] = {}                            # (netuid, coldkey) -> rao put down to register miners
        self.off: dict[tuple[int, int], int] = {}
        self.positions: int | None = None
        self.connects = 0
        self.old_price = 40_000_000                                              # + netuid: price at a window start
        self.glitch: dict[str, list] = {}

    def connect(self):
        self.connects += 1
        return Sub(self)

    def hotkey(self, coldkey: int, u: int) -> int:
        return self.hot[u] if coldkey == self.owner[u] else self.big[u]

    def table(self, block: int) -> dict[str, bytes | None]:
        """every storage value of the fake chain"""
        count = len(self.longs) + len(self.buys) if self.positions is None else self.positions
        out: dict[str, bytes | None] = {reads.NUMBER_KEY: block.to_bytes(4, "little"),
                                        reads.prefix("Lending", "TotalPositions"): count.to_bytes(4, "little") if count else None}
        on: dict[tuple[int, int], int] = {}
        for c, per in self.stake.items():
            for u, a in per.items():
                on[u, self.hotkey(c, u)] = on.get((u, self.hotkey(c, u)), 0) + a
        for u in self.netuids[1:]:
            p = self.pool[u]
            items = {"NetworksAdded": b"\1", "NetworkRegisteredAt": u64(REG), "SubnetOwner": raw(self.owner[u]),
                     "SubnetOwnerHotkey": raw(self.hot[u]), "FirstEmissionBlockNumber": u64(self.act[u]), "SubnetTAO": u64(p["tao"]),
                     "SubnetAlphaIn": u64(p["a_in"]), "SubnetAlphaOut": u64(p["a_out"]), "SubnetProtocolAlpha": u64(p["protocol"]),
                     "TotalAlphaStaked": u64(on.get((u, self.hot[u]), 0) + on.get((u, self.big[u]), 0)), "SubnetworkN": b"\2\0"}
            out |= {reads.key_netuid("SubtensorModule", i, u): v for i, v in items.items()}
            out[reads.key_netuid("AlphaAssets", "AlphaBurned", u, "twox64")] = u64(p["burned"])
            for uid, hk in enumerate((self.hot[u], self.big[u])):
                out[reads.key_netuid("SubtensorModule", "Keys", u) + uid.to_bytes(2, "little").hex()] = raw(hk)
                out[reads.key_account("TotalHotkeyAlpha", ck(hk)) + u.to_bytes(2, "little").hex()] = u64(on.get((u, hk), 0))
            out[reads.key_account("Owner", ck(self.big[u]))] = raw(self.big_owner[u])
            out[reads.key_account("Owner", ck(self.hot[u]))] = raw(self.owner[u])
        out |= {reads.key_account("DecayingLock", ck(c)) + u.to_bytes(2, "little").hex(): bytes([v]) for (c, u), v in self.modes.items()}
        out |= {self.deposit_key(u, c): u64(a) for (u, c), a in self.deposits.items()}
        return out | self.totals() | {self.pledge_key(u, c): raw(hk) + u64(m) + bytes(16) + u64(last) for u, c, hk, m, last in self.pledges}

    def totals(self) -> dict[str, bytes]:
        """the chain's own sum of the locks per hotkey, pledged ones included; `off` {(netuid, hotkey): rao} makes it differ"""
        per: dict[tuple[str, int, int], float] = {}
        for c, u, hk, m, last in [*self.locks, *((c, u, hk, m, last) for u, c, hk, m, last in self.pledges)]:
            decays = self.modes.get((c, u), True)
            k = "DecayingHotkeyLock" if decays else "HotkeyLock", u, hk
            per[k] = per.get(k, 0) + reads.lock_now(m, not decays, HEAD - last, 934_866)
        for (u, hk), a in self.off.items():
            per["HotkeyLock", u, hk] = per.get(("HotkeyLock", u, hk), 0) + a
        return {self.total_key(i, u, hk): u64(m) + bytes(16) + u64(HEAD) for (i, u, hk), m in per.items()}

    @staticmethod
    def total_key(item: str, u: int, hk: int) -> str:
        return reads.key_netuid("SubtensorModule", item, u) + reads.key_account("Lock", ck(hk)).removeprefix(reads.prefix("SubtensorModule", "Lock"))

    @staticmethod
    def pledge_key(u: int, c: int) -> str:
        return reads.key_netuid("Lending", "BuyLongLockedCollateral", u) + reads.key_account("Lock", ck(c)).removeprefix(reads.prefix("SubtensorModule", "Lock"))

    @staticmethod
    def deposit_key(u: int, c: int) -> str:
        return reads.key_netuid("SubtensorModule", "ColdkeyMinerCollateral", u) + reads.key_account("Lock", ck(c)).removeprefix(reads.prefix("SubtensorModule", "Lock"))

    def keys(self, head: str) -> list[str]:
        if head == reads.prefix("Contracts", "ContractInfoOf"):                           # a chain has some; an empty list is no answer
            return [head + "00" * 8 + raw(77_777).hex()]
        if head == reads.prefix("SubtensorModule", "ColdkeyMinerCollateral"):
            return sorted(self.deposit_key(u, c) for u, c in self.deposits)
        if head == reads.prefix("Lending", "BuyLongLockedCollateral"):
            return sorted(self.pledge_key(u, c) for u, c, *_ in self.pledges)
        if head in (reads.prefix("SubtensorModule", i) for i in ("HotkeyLock", "DecayingHotkeyLock")):
            return sorted(k for k in self.totals() if k.startswith(head))
        if head == reads.prefix("SubtensorModule", "NetworksAdded"):
            return [reads.key_netuid("SubtensorModule", "NetworksAdded", u) for u in self.netuids]
        if head == reads.prefix("SubtensorModule", "StakingHotkeys"):
            return [head + "00" * 16 + raw(c).hex() for c in sorted(self.stake)]
        sizes = {reads.prefix("SubtensorModule", "Lock"): len(self.locks), reads.prefix("SubtensorModule", "DecayingLock"): len(self.modes),
                 reads.prefix("Lending", "LongPositions"): len(self.longs), reads.prefix("Lending", "BuyLongPositions"): len(self.buys),
                 reads.prefix("Lending", "LongCollateralTotal"): (nets := len({x[0] for x in (*self.longs, *self.buys)})), reads.prefix("Lending", "LongLiftTotal"): nets}
        return [f"{head}{j:08x}" for j in range(sizes.get(head, 0))]


class Sub:
    """The few methods of SubstrateInterface that reads.py uses."""

    def __init__(self, node: Node):
        self.n = node

    def close(self):
        pass

    def rpc_request(self, method, params):
        if self.n.glitch.get(method):
            answer = self.n.glitch[method].pop(0)
            if answer is not None:
                return answer
        return {"result": getattr(self, method)(*params)}

    def chain_getFinalizedHead(self):
        return h(HEAD)

    def chain_getBlockHash(self, block):
        return h(block)

    def chain_getHeader(self, at):
        return {"number": hex(int(at, 16))}

    def state_queryStorageAt(self, keys, at):
        table = self.n.table(int(at, 16))
        return [{"block": at, "changes": [[k, None if (v := table.get(k)) is None else "0x" + v.hex()] for k in keys]}]

    def state_getKeysPaged(self, head, page, start, _at):
        keys = self.n.keys(head)
        i = keys.index(start) + 1 if start else 0
        return keys[i:i + page]

    def state_call(self, method="", data="0x", _at=None):
        nets = self.n.netuids[1:]
        if method.endswith("_price_all"):
            return "0x" + (len(nets) << 2 | 1).to_bytes(2, "little").hex() + "".join(u.to_bytes(2, "little").hex() + u64(self.n.old_price + u).hex() for u in nets) \
                if len(nets) > 63 else "0x04"                          # a short list has another form here: the readers must refuse it
        return "0x" + u64(self.n.old_price + int.from_bytes(bytes.fromhex(data[2:]), "little")).hex() if method else None

    def query_map(self, pallet, item, block_hash, page_size):
        self.rpc_request("state_getKeysPaged", [reads.prefix(pallet, item), page_size, None, block_hash])
        if item in self.n.lost:
            raise ConnectionError("no answer")
        if item == "Lock":
            return [((ck(c), u, ck(hk)), {"locked_mass": m, "conviction": 0, "last_update": last}) for c, u, hk, m, last in self.n.locks]
        if item == "DecayingLock":
            return [((ck(c), u), v) for (c, u), v in self.n.modes.items()]
        if item == "LongPositions":
            return [((u, ck(c)), {"collateral": a, "lifted_tao": a // 10, "lifted_alpha": a // 2}) for u, c, a in self.n.longs]
        if item == "BuyLongPositions":
            return [((u, ck(c)), {"collateral": a, "lifted_tao": t, "lifted_alpha": l}) for u, c, a, t, l in self.n.buys]
        if item == "LongLiftTotal" and self.n.buys:
            return [(u, sum(t for n, _c, _a, t, _l in self.n.buys if n == u) + self.n.lift_off) for u in {b[0] for b in self.n.buys}]
        if item == "LongCollateralTotal" and self.n.buys:
            return [(u, sum(a for n, _c, a, *_ in self.n.buys if n == u)) for u in {b[0] for b in self.n.buys}]
        if item == "LongLiftTotal":
            return [(u, sum(a // 10 for n, _c, a in self.n.longs if n == u) + self.n.lift_off) for u in {n for n, _c, _a in self.n.longs}]
        return [(u, sum(a for n, _c, a in self.n.longs if n == u)) for u in {n for n, _c, _a in self.n.longs}]

    def query(self, _pallet, _item, block_hash=None):
        self.rpc_request("state_call", [])
        return 934_866

    def runtime_call(self, _api, method, params, block_hash):
        self.rpc_request("state_call", [])
        if self.n.glitch.get(method):
            return self.n.glitch[method].pop(0)
        if method == "current_alpha_price_all":
            return [{"netuid": u, "price": 50_000_000} for u in self.n.netuids[1:]]
        if method == "current_alpha_price":
            return 50_000_000
        if method == "get_delegate":
            if not self.n.delegates_answer:
                raise TimeoutError("no answer")
            return {"nominators": [(ck(c), [(u, a) for u, a in per.items() if ck(self.n.hotkey(c, u)) == params[0]])
                                   for c, per in self.n.stake.items()]}
        by = {ck(c): (c, per) for c, per in self.n.stake.items()}
        return [(c, [{"netuid": u, "hotkey": ck(self.n.hotkey(by[c][0], u)), "stake": a // 2} for u, a in by[c][1].items()] * 2
                 if c in by else []) for c in params[0]]


def read(node, pairs=(), **k):
    return reads.read_state(node.connect, "finalized", pairs, **k)


def test_no_question_has_more_keys_than_a_node_takes():
    """a node since 604 refuses more than 1,000; the library asks for the values of a map in pages of the size it is given"""
    sizes = []

    class Counts(Sub):
        def state_queryStorageAt(self, keys, at):
            sizes.append(len(keys))
            return super().state_queryStorageAt(keys, at)

        def query_map(self, pallet, item, block_hash, page_size):
            sizes.append(page_size)
            return []
    node = Node()
    node.buys = [(1, 1, 5)]
    link = reads.Link(lambda: Counts(node))
    r = reads.PinnedReader(link, reads.pin(link, HEAD))
    keys = [f"0x{i:064x}" for i in range(2_000)]
    assert r.storage(keys).keys() == set(keys)
    batches = [n for n in sizes if n > 1]
    assert max(batches) == 900 and sum(batches) == 2_000 + len(batches)
    sizes.clear()
    with pytest.raises(reads.ReadError):
        r.map("Lending", "BuyLongPositions")
    assert sizes and max(sizes) == 900


def test_known_storage_keys():
    assert reads.prefix("System", "Number") == "0x26aa394eea5630e07c48ae0c9558cef702a5c1b19ab7a04f536c519aca4983ac"
    assert reads.prefix("System", "Events") == "0x26aa394eea5630e07c48ae0c9558cef780d41e5e16056765bc8461851072c9d7"


def test_full_read():
    node = Node()
    st = read(node, [(1, ck(1002))])
    assert (st.block, st.block_hash, sorted(st.subnets)) == (HEAD, h(HEAD), [1, 2])
    s = st.subnets[1]
    assert (s.sid.reg_block, s.owner_coldkey, s.owner_hotkey, s.hotkey_coldkey) == (REG, ck(1001), ck(2001), ck(1001))
    assert st.pools[1].circulating == 1_000_000 * RAO and st.pools[1].price_rao == 50_000_000
    w = st.wallets[1, ck(1001)]                       # owner keys are read without being asked for
    assert w.alpha == 100_000 * RAO and w.locks == (LockPoint(ck(1001), ck(2001), 50_000 * RAO, 0),)
    assert st.wallets[1, ck(1002)].alpha == 0         # the chain answered for the wallet: a real zero
    assert st.locks_on_owner[1] == list(w.locks)
    assert st.near[1] == sorted([ck(1001), ck(9001)]) and st.near_proof[1]["complete"]
    assert st.starts[30][1] == HEAD - 216_000 and st.pool_starts[30][1].block == HEAD - 216_000
    assert st.missing == {}
    json.dumps(reads.to_json(st))


def test_protocol_alpha_is_read_at_the_block_and_at_the_window_starts():
    node = Node()
    node.pool[1] |= {"protocol": 40_000 * RAO, "burned": 10_000 * RAO}
    st = read(node)
    assert (st.pools[1].protocol_alpha, st.pools[1].circulating) == (40_000 * RAO, 950_000 * RAO)
    assert st.pool_starts[30][1].protocol_alpha == st.pool_starts[180][1].protocol_alpha == 40_000 * RAO
    assert st.pools[2].protocol_alpha == 0             # absent, and a second read on a fresh connection says the same


def test_releasing_lock_is_decayed_to_the_block():
    node = Node()
    node.modes[1001, 1] = True
    node.locks[0] = (1001, 1, 2001, 50_000 * RAO, HEAD - 934_866)
    x = read(node).locks_on_owner[1][0]
    assert x.locked == x.releasing == pytest.approx(50_000 * RAO / 2.718281828, rel=1e-8)


def buy_long(node, c, u, pledged, bought, last=HEAD):
    """a buy-long as the chain keeps it: the pledged lock leaves the Lock map and the stake; the position's collateral = pledged + bought"""
    node.stake[c][u] -= pledged
    node.buys.append((u, c, pledged + bought, (pledged + bought) // 10, (pledged + bought) // 2))
    node.pledges.append((u, c, node.hotkey(c, u), pledged, last))


def test_a_lock_that_backs_a_buy_long_is_still_a_lock():
    node = Node()
    node.locks[0] = (1001, 1, 2001, 20_000 * RAO, HEAD)
    buy_long(node, 1001, 1, 30_000 * RAO, 4_000 * RAO)
    st = read(node)
    w = st.wallets[1, ck(1001)]
    assert w.locks == (LockPoint(ck(1001), ck(2001), 50_000 * RAO, 0, 30_000 * RAO),) and st.locks_on_owner[1] == list(w.locks)
    assert (w.alpha, w.collateral) == (70_000 * RAO, 34_000 * RAO)                                     # the pledged part is inside the collateral
    assert w.alpha + w.collateral - w.locks[0].locked == 54_000 * RAO and st.missing == {}             # 50,000 were free before, plus 4,000 bought


def test_the_whole_lock_is_pledged_and_the_stake_is_smaller_than_it():
    node = Node()
    node.locks[0] = (1002, 2, 2002, 50_000 * RAO, HEAD)                                                 # subnet 1 has no ordinary lock left
    del node.locks[1:]
    node.stake[1001][1] = 60_000 * RAO
    buy_long(node, 1001, 1, 60_000 * RAO, 0)
    w = read(node).wallets[1, ck(1001)]
    assert (w.alpha, w.locks[0].locked, w.locks[0].pledged) == (0, 60_000 * RAO, 60_000 * RAO)


def test_a_pledged_lock_that_is_released_decays_like_the_others():
    node = Node()
    node.modes[1001, 1] = True
    node.locks[0] = (1001, 1, 2001, 1_000 * RAO, HEAD)
    buy_long(node, 1001, 1, 30_000 * RAO, 0, last=HEAD - 934_866)
    x = read(node).locks_on_owner[1][0]
    left = 30_000 * RAO / 2.718281828
    assert x.pledged == pytest.approx(left, rel=1e-8) and x.locked == x.releasing == pytest.approx(1_000 * RAO + left, rel=1e-8)


def test_a_pledge_without_a_position_or_in_another_form_is_not_trusted():
    node = Node()
    node.pledges.append((1, 1001, 2001, 5 * RAO, HEAD))                                                 # no position holds it
    st = read(node, near="off")
    assert st.wallets[1, ck(1001)] is None and "pledged" in st.missing[f"wallet:1:{ck(1001)}"]
    table = node.table
    node.table = lambda b: table(b) | {node.pledge_key(1, 1001): b"\1" * 60}
    with pytest.raises(ReadError, match="another form"):                                                # the whole map: no score of any subnet can be right
        read(node, near="off")


def test_a_lock_that_is_missing_against_the_chains_own_totals_gives_no_value():
    node = Node()
    buy_long(node, 1001, 1, 30_000 * RAO, 0)
    node.locks[0] = (1001, 1, 2001, 20_000 * RAO, HEAD)
    assert read(node, near="off").missing == {}
    totals = node.totals()
    node.totals = lambda: totals
    node.pledges.clear()                                                                                # both connections say: nobody pledged
    st = read(node, near="off")
    why = st.missing[f"wallet:1:{ck(1001)}"]
    assert st.wallets[1, ck(1001)] is None and st.locks_on_owner[1] is None and "30,000.000 more" in why and ck(2001) in why
    assert st.wallets[2, ck(1002)] is not None and st.locks_on_owner[2]                                 # the other subnet adds up


def test_the_totals_may_differ_by_rounding_only():
    node = Node()
    node.off[1, 2001] = 500_000
    assert read(node, near="off").missing == {}
    node.off[1, 2001] = -2 * RAO
    assert "2.000 less" in read(node, near="off").missing[f"wallet:1:{ck(1001)}"]


def test_an_empty_pledge_map_counts_only_when_a_second_connection_says_so():
    node = Node()
    buy_long(node, 1001, 1, 30_000 * RAO, 0)
    node.locks[0] = (1001, 1, 2001, 20_000 * RAO, HEAD)
    keys, seen = node.keys, []

    def once_empty(head):
        if head == reads.prefix("Lending", "BuyLongLockedCollateral") and not seen:
            seen.append(1)
            return []
        return keys(head)
    node.keys = once_empty
    with pytest.raises(ReadError, match="second"):
        read(node, near="off")
    node.pledges.clear()
    node.longs.clear()
    assert read(node, near="off").missing == {}                                                         # before runtime 601, or nobody pledged


def test_activation_after_window_start_and_never_active():
    node = Node()
    node.act = {1: HEAD - 5000, 2: None}
    st = read(node)
    assert st.starts[180][1] == st.starts[30][1] == HEAD - 5000 == st.pool_starts[30][1].block
    assert st.pool_starts[30][2] is None and "never" in st.missing["pool_start_30:2"]


def test_zero_that_cannot_be_zero_is_reread_on_a_fresh_connection_then_missing():
    node = Node()
    node.pool[2]["tao"] = 0
    st = read(node)
    assert st.pools[2] is None and "tao_in" in st.missing["pool:2"] and st.pools[1] is not None
    assert node.connects >= 2


def test_one_bad_answer_heals():
    node = Node()
    node.glitch["state_queryStorageAt"] = [{"result": []}]
    st = read(node)
    assert st.missing == {} and node.connects >= 2


def test_state_of_another_block_is_refused():
    r = reads.PinnedReader(reads.Link(Node().connect), reads.Pin(HEAD, h(HEAD - 1)))
    with pytest.raises(reads.ReadError, match="not the pinned block"):
        r.storage([reads.key_netuid("SubtensorModule", "SubnetTAO", 1)])


def test_unread_wallet_is_none_not_zero():
    node = Node()
    node.glitch["get_stake_info_for_coldkeys"] = [None] * 40
    with pytest.raises(reads.Lost, match="the stake of no wallet .* answered"):
        read(node, near="off")
    node.glitch["get_stake_info_for_coldkeys"] = [None] * 40
    r, why = reads.PinnedReader(reads.Link(node.connect), reads.Pin(HEAD, h(HEAD))), {}
    from dtao_live.stakes import Control, read_stakes
    assert read_stakes(r, [ck(1001)], why, Control(ck(1001), 1, 5)) == {ck(1001): None} and "answered" in why[f"stake:{ck(1001)}"]


def lying(node, liar, times):
    """the first `times` stake answers that name `liar` say it has nothing"""
    true, left = Sub.runtime_call, [times]

    class Liar(Sub):
        def runtime_call(self, api, method, params, block_hash):
            rows = true(self, api, method, params, block_hash)
            if method == "get_stake_info_for_coldkeys" and ck(liar) in params[0] and left[0]:
                left[0] -= 1
                return [(c, [] if c == ck(liar) else x) for c, x in rows]
            return rows
    node.connect = lambda: Liar(node)
    return node


def largest_lock(node, n):
    """the owner of subnet n becomes the control wallet"""
    node.locks[n - 1] = (1000 + n, n, 2000 + n, 60_000 * RAO, HEAD)
    return node


def test_prices_of_old_blocks_come_from_the_raw_answers():
    for nets in ((1, 2), tuple(range(1, 80))):                        # one call per subnet; the list of all subnets
        st = read(Node(nets), near="off")
        assert st.pools[1].price_rao == 50_000_000 and st.pool_starts[30][2].price_rao == 40_000_002 and st.missing == {}
    good = bytes([2 << 2]) + b"\1\0" + u64(7) + b"\2\0" + u64(8)
    assert reads.price_list(good) == {1: 7, 2: 8}
    for bad in (good[:-1], good + b"\0", bytes([2 << 2]) + good[11:] + good[1:11], b"\0"):
        with pytest.raises(reads.ReadError):
            reads.price_list(bad)


def test_an_owner_answered_once_as_empty_is_never_a_zero():
    st = read(lying(largest_lock(Node(), 2), 1001, 1), near="off")    # inside a good batch: the second read has the stake
    assert st.wallets[1, ck(1001)] is None and "two reads differ" in st.missing[f"wallet:1:{ck(1001)}"]


def test_an_empty_answer_counts_when_a_fresh_connection_says_the_same():
    node = Node()
    st = read(node, [(1, ck(4242))], near="off")
    assert st.wallets[1, ck(4242)].alpha == 0 and node.connects >= 2


def test_an_answer_in_which_the_control_wallet_is_empty_is_refused():
    """a wallet with less stake than its lock is not read, never 0; the others are read against the next largest lock. When three in a row fail, it is the node"""
    st = read(lying(largest_lock(Node(), 1), 1001, 10**6), [(2, ck(9002))], near="off")
    assert st.wallets[1, ck(1001)] is None and "control wallet holds 0" in st.missing[f"wallet:1:{ck(1001)}"] and st.wallets[2, ck(9002)].alpha > 0
    node = Node(tuple(range(1, 6)))
    node.stake = {k: {} for k in node.stake}
    with pytest.raises(reads.Lost, match="control"):
        read(node, [(2, ck(9002))], near="off")


def test_a_node_that_does_not_answer_says_nothing_about_the_control_wallet(monkeypatch):
    from dtao_live import stakes
    real, asked = stakes.read_stakes, []

    def once_no_answer(r, coldkeys, why_not, control, by_hotkey):
        asked.append(control.coldkey)
        if len(asked) == 1:
            why_not.update(dict.fromkeys(coldkeys, "TimeoutError: no answer"))
            return dict.fromkeys(coldkeys)
        return real(r, coldkeys, why_not, control, by_hotkey)
    monkeypatch.setattr(stakes, "read_stakes", once_no_answer)
    st = read(largest_lock(Node(), 1), near="off")
    assert asked[0] == ck(1001) != asked[1] and st.wallets[1, ck(1001)].alpha > 0 and not any(k.startswith("stake:") for k in st.missing)


def test_no_control_wallet_no_holdings():
    node = Node()
    node.modes = {}
    with pytest.raises(ReadError, match="lock maps empty"):
        read(node, [(1, ck(9001))])


def test_a_subnet_without_a_registration_block_stays_with_nulls_and_the_reason():
    node = Node()
    table = node.table
    node.table = lambda block: table(block) | {reads.key_netuid("SubtensorModule", "NetworkRegisteredAt", 1): None}
    st = read(node, [(1, ck(9001))])
    s = st.subnets[1]
    assert s.sid.reg_block == reads.REG_UNREAD and s.owner_coldkey is None and s.activation is None
    assert st.pools[1] is None and st.near[1] is None and st.locks_on_owner[1] is None and st.wallets[1, ck(9001)] is None
    assert st.pool_starts[30][1] is None and "NetworkRegisteredAt" in st.missing["pool:1"] and "NetworkRegisteredAt" in st.missing["near:1"]
    assert st.pools[2] is not None and st.near[2] is not None


def test_parallel_reads_give_the_same_state():
    nodes = [Node(tuple(range(1, 40))) for _ in range(2)]
    for node in nodes:
        node.act = {n: HEAD - 1000 - n for n in range(1, 40)}
        node.stake |= {20_000 + i: {1 + i % 39: RAO} for i in range(900)}
    pairs = [(1 + i % 39, ck(20_000 + i)) for i in range(900)]
    one, four = (reads.to_json(read(node, pairs, workers=w)) for node, w in zip(nodes, (1, 4), strict=True))
    assert one["calls"] == four["calls"] and one == four


def test_one_odd_lock_or_position_takes_out_only_its_own_subnet():
    """audit of 28 Dec 2026: one lock on SN2 with last_update 0, and no subnet had a new score"""
    node = Node()
    node.locks.append((1002, 2, 2002, 1 * RAO, 0))
    st = read(node)
    assert st.wallets[2, ck(1002)] is None and "last_update 0" in st.missing[f"wallet:2:{ck(1002)}"] and st.locks_on_owner[2] is None
    assert st.wallets[1, ck(1001)].alpha and st.locks_on_owner[1] and st.near[1]
    node = Node()
    node.buys = [(1, 1001, 7 * RAO, RAO, RAO), (2, 1002, 5 * RAO, RAO, RAO)]
    real = Sub.query_map

    class Odd(Sub):
        def query_map(self, pallet, item, block_hash, page_size):
            return [(k, {"x": 1} if item == "BuyLongPositions" and k[0] == 2 else v) for k, v in real(self, pallet, item, block_hash, page_size)]
    node.connect = lambda: Odd(node)
    st = read(node)
    assert st.wallets[1, ck(1001)].collateral == 7 * RAO and st.pools[1].circulating and st.near[1]
    assert st.wallets[2, ck(1002)] is None and st.pools[2].circulating is None and st.near[2] is None and "do not add up" in st.missing[f"wallet:2:{ck(1002)}"]


def test_collateral_counts_and_is_checked_against_the_books():
    node = Node()
    node.buys = [(1, 1001, 7 * RAO, RAO, RAO)]
    assert read(node).wallets[1, ck(1001)].collateral == 7 * RAO
    node.positions = 2                                 # the chain counts one more than we can read
    with pytest.raises(ReadError, match="chain counts 2"):
        read(node)


def test_alpha_lent_to_longs_does_not_circulate():
    """it left the pool and nobody holds it"""
    node = Node()
    before = read(node).pools[1]
    node.buys = [(1, 1001, 10_000 * RAO, 0, 5_000 * RAO), (1, 1002, 2_000 * RAO, 0, 1_000 * RAO), (2, 1001, 8 * RAO, 0, 4 * RAO)]     # no TAO to pay back
    st = read(node)
    assert before.lent_alpha == 0 and st.pools[1].lent_alpha == 6_000 * RAO and st.pools[2].lent_alpha == 4 * RAO
    assert st.pools[1].circulating == before.circulating - 6_000 * RAO and st.pools[1].price_rao == before.price_rao
    assert st.near_proof[1]["line"] == int(0.08 * st.pools[1].circulating)          # large holders are searched with the new line
    node.lift_off = 1
    node.buys = node.buys[:2]                                                       # the total of subnet 1 is off by 1 rao, subnet 2 has no longs
    st = read(node)
    assert st.pools[1].lent_alpha is None and st.pools[1].circulating is None and st.pools[1].mcap is None and st.pools[1].price_rao == before.price_rao           # not known is not 0
    assert "LongLiftTotal" in st.missing["lent:1"] and st.near[1] is None and "not known" in st.missing["near:1"]
    assert st.pools[2].circulating is not None and st.near[2] is not None and reads.trading(st, 1) == "open"                     # nothing else suffers


def test_what_buy_longs_must_sell_to_pay_back():
    """each loan alone in the pool of the block, at most the free part of its collateral (LOCKS_LONGS_AUDIT_A.md, HIGH-1)"""
    node = Node()                                                                      # pool: 5,000 TAO, 100,000 alpha
    node.buys = [(1, 1001, 40_000 * RAO, 1_000 * RAO, 3_000 * RAO), (1, 9_001, 60_000 * RAO, 2_500 * RAO, 7_000 * RAO), (2, 1001, 9_000 * RAO, 5_000 * RAO, 1 * RAO)]
    node.pledges = [(1, 1001, 2001, 25_000 * RAO, HEAD)]
    st = read(node)
    p, me = st.pools[1], st.wallets[1, ck(1001)]
    assert me.repay(p) == 15_000 * RAO                                                 # 25,000 by the pool, but only 15,000 of the 40,000 are not locked
    assert p.repay_alpha == 15_000 * RAO + 60_000 * RAO                                # 100,000 by the pool, capped
    assert st.pools[2].repay_alpha == 9_000 * RAO                                      # as much TAO as the pool holds: all of it
    assert p.circulating == p.alpha_out - p.alpha_burned - p.protocol_alpha - p.lent_alpha - 75_000 * RAO and p.mcap == p.price_rao * p.circulating // RAO and read(node).near_proof[1]["line"] == int(0.08 * p.circulating)
    unknown = dataclasses.replace(p, repay_alpha=None)
    assert unknown.circulating is None and unknown.mcap is None and unknown.price_rao
    node.buys, node.longs = [], [(1, 1001, 7 * RAO)]                                    # a cash long: whose alpha that is, is not decided
    st = read(node)
    assert st.pools[1].repay_alpha is None and st.pools[1].circulating is None and st.pools[2].repay_alpha == 0
    assert st.missing["lent:1"] == st.missing["near:1"] == LENT_CASH and "lent:2" not in st.missing                  # the reason is the true one, not "could not be read"
    assert public_reason(LENT_CASH) == "an open long of a kind we do not count yet"


@pytest.mark.parametrize("releasing", [True, False])
def test_the_price_step_knows_the_pledged_lock_as_the_score_does(releasing):
    """a releasing lock is smaller at the block than when it was written, so more of the collateral can be sold"""
    node = Node()
    node.buys = [(1, 1001, 40_000 * RAO, 4_000 * RAO, 3_000 * RAO)]
    node.pledges, node.modes[1001, 1] = [(1, 1001, 2001, 25_000 * RAO, HEAD - 300_000)], releasing
    want = read(node).wallets[1, ck(1001)].locks[-1].pledged
    r = reads.PinnedReader(reads.Link(node.connect), reads.Pin(HEAD, h(HEAD)))
    assert pledged_now(r) == {(1, ck(1001)): want} and (want < 19_000 * RAO if releasing else want == 25_000 * RAO)


def test_positions_of_another_form_or_unread_are_no_score_and_never_0():
    """a value that every subnet needs: the last scores stay with their time"""
    for gone in ("collateral", "lifted_alpha", "lifted_tao"):
        node = Node()
        node.buys = [(1, 1001, 40_000 * RAO, 1_000 * RAO, 3_000 * RAO)]
        real = Sub.query_map

        class Other(Sub):
            def query_map(self, pallet, item, block_hash, page_size, gone=gone, real=real):
                return [(k, {f"{a}_v2" if a == gone else a: b for a, b in v.items()} if isinstance(v, dict) else v) for k, v in real(self, pallet, item, block_hash, page_size)]
        node.connect = lambda node=node, Other=Other: Other(node)
        with pytest.raises(reads.Lost, match=gone):
            read(node)
    node = Node()
    node.longs, node.lost = [(1, 1001, 10_000 * RAO)], {"LongPositions"}
    with pytest.raises(ReadError, match="LongPositions"):
        read(node)


def test_the_price_comes_from_the_pool_when_the_price_answer_cannot_be_read(monkeypatch):
    node, real = Node(), Sub.runtime_call
    monkeypatch.setattr(Sub, "runtime_call", lambda self, api, method, params, block_hash: [{"netuid": x["netuid"], "alpha_price": x["price"]} for x in got]
                        if isinstance(got := real(self, api, method, params, block_hash), list) and method == "current_alpha_price_all" else got)
    st = read(node)
    for n in (1, 2):
        p = st.pools[n]
        assert p.price_rao == round(p.tao_in * 10**9 / p.alpha_in) and reads.FROM_POOL["why"].startswith(f"since block {HEAD}, KeyError")
    monkeypatch.setattr(Sub, "runtime_call", real)
    assert read(node).pools[1].price_rao == 50_000_000 and reads.FROM_POOL == {}


# ---- holders near 10%
def crowd(node, n=20, each=30_000):
    """subnet 1: 100k owner, 200k wallet 777, the rest over n wallets of which none is near the line"""
    node.stake[9001][1] = 0
    node.stake |= {7000 + i: {1: each * RAO} for i in range(n)}
    node.stake[777] = {1: 200_000 * RAO}
    node.pool[1]["a_out"] = (100_000 + 200_000 + n * each) * RAO


def test_candidates_prove_the_list_without_naming_calls():
    node = Node()
    crowd(node)
    node.delegates_answer = False
    st = read(node, candidates={1: [ck(777), *(ck(7000 + i) for i in range(18))]})      # 2 x 30k of 900k stay unread: under 8%
    assert st.near[1] == sorted([ck(1001), ck(777)]) and st.wallets[1, ck(777)].alpha == 200_000 * RAO
    assert st.near_proof[1]["unseen"] == 60_000 * RAO and st.near_proof[1]["complete"]


def test_too_few_candidates_is_no_proof():
    node = Node()
    crowd(node)
    node.delegates_answer = False
    st = read(node, candidates={1: [ck(7000 + i) for i in range(20)]})                   # the 200k wallet is on no list
    assert st.near[1] is None and "200000 alpha not explained" in st.missing["near:1"] and st.near[2] is not None
    assert "no answer" in next(v for k, v in st.missing.items() if k.startswith("delegate:"))


def test_the_owner_of_a_large_hotkey_is_read_without_being_a_candidate():
    node = Node()                                      # 9001 has only rewards: no stake event, on no list; it owns the large hotkey
    node.delegates_answer = False
    st = read(node)
    assert st.near[1] == sorted([ck(1001), ck(9001)]) and st.missing == {}


def test_one_hotkey_named_by_the_chain_fills_the_rest():
    node = Node()
    crowd(node)
    st = read(node)                                    # no candidates at all
    assert st.near[1] == sorted([ck(1001), ck(777)]) and st.near_proof[1]["complete"]


def test_full_walk_is_the_last_resort():
    node = Node()
    crowd(node)
    node.delegates_answer = False
    assert ck(777) in read(node, near="full").near[1]


def test_a_wallet_known_in_part_that_could_reach_the_line_keeps_the_list_open():
    b = holders.Book(total=1000, line=80, held={"a": {"h1": 70}, "b": {"h1": 900}}, whole={"b"})
    assert b.unseen == 30 and b.open_wallets() == ["a"] and not b.complete
    b.whole.add("a")
    assert b.complete and b.near() == ["b"]


def test_more_stake_than_the_chain_counts_is_no_proof():
    assert holders.Book(total=1_000_000, line=80_000, held={"a": {"h": 1_001_000}}, whole={"a"}).complete          # rounding size
    assert not holders.Book(total=1_000_000, line=80_000, held={"a": {"h": 1_200_000}}, whole={"a"}).complete


def test_the_command_writes_the_state_and_its_timing(tmp_path, monkeypatch, capsys):
    import sys
    import types
    from types import SimpleNamespace

    from dtao_live.seed import state_of
    monkeypatch.setitem(sys.modules, "fake_connect", types.ModuleType("fake_connect"))
    sys.modules["fake_connect"].connect = Node().connect
    a = SimpleNamespace(pairs=tmp_path / "p.json", out=tmp_path / "o.json")
    a.pairs.write_text(json.dumps([[1, ck(1002)]]))
    assert reads.main([str(HEAD), "--pairs", str(a.pairs), "--out", str(a.out), "--connect", "fake_connect:connect", "--workers", "2"]) == 0
    doc = json.loads(a.out.read_text())
    assert doc["timing"]["workers"] == 2 and "state_queryStorageAt" in doc["timing"]["wire_s"] and "near-lists proven 2/2" in capsys.readouterr().out
    timing = doc.pop("timing")
    assert timing["wall_s"] >= 0 and reads.to_json(state_of(doc)) == doc


def test_missing_is_one_line_per_kind():
    st = reads.State(1, h(1), missing={f"near:{n}": f"why {n}" for n in range(1, 40)} | {"locks": "timeout"})
    lines = reads.missing_summary(st)
    assert len(lines) == 2 and lines[0].startswith("locks x1") and "near x39: 1, 2," in lines[1] and lines[1].endswith("why 1")


def test_call_budget_145_subnets_3000_pairs():
    node = Node(tuple(range(1, 146)))
    node.act = {n: HEAD - 1000 - n if n <= 30 else REG for n in range(1, 146)}
    for i in range(3000):
        node.stake[20_000 + i] = {1 + i % 145: RAO}
    st = read(node, [(1 + i % 145, ck(20_000 + i)) for i in range(3000)], candidates={n: [ck(9_000 + n)] for n in range(1, 146)})
    print("calls", sum(st.calls.values()), st.calls)
    assert not st.missing
    assert sum(st.calls.values()) - 4 * 30 <= 85       # 30 young subnets: 4 calls each for their own start block


def test_the_prices_of_a_subnet_before_trading_cost_no_extra_read():
    """current price from the pool read, the price at the window start from the read of the traded subnets; only for windows that began after its registration"""
    a, b = Node(tuple(range(1, 71))), Node(tuple(range(1, 71)))                  # so many that the chain's price list is read, as in reality
    for n in (a, b):
        n.pool[2]["a_out"] = 0
    b.act[2] = None
    traded, idle = read(a), read(b)
    assert idle.idle_prices == {2: 50_000_000} and idle.pools[2] is None and reads.trading(idle, 2) == "not_started"
    assert set(idle.idle_starts) <= {30, 180} and all(per == ({2: 40_000_002} if REG <= HEAD - d * 7200 else {}) for d, per in idle.idle_starts.items())
    assert idle.idle_starts and not traded.idle_starts.get(30) and sum(idle.calls.values()) <= sum(traded.calls.values())
    assert reads.trading(traded, 2) is None                                      # trading began and the pool looks empty: not known, whatever the price says


# ---- alpha put down to register miners
DEPOSITS = reads.prefix("SubtensorModule", "ColdkeyMinerCollateral")


def test_the_miner_deposit_of_a_wallet_is_read_and_a_wallet_without_a_row_has_none():
    node = Node()
    node.deposits = {(1, 1001): 610 * RAO, (2, 1002): 5, (2, 4242): 7}
    st = read(node)
    assert {k: w.miner_deposit for k, w in st.wallets.items()} == {(1, ck(1001)): 610 * RAO, (2, ck(1002)): 5, **{k: 0 for k in st.wallets if k[1] not in (ck(1001), ck(1002))}} and st.missing == {}
    # the key as the chain has it: SN24, 5DDLMeaM..., block 9,796,252 (audit of 25 Dec)
    assert reads.key_netuid("SubtensorModule", "ColdkeyMinerCollateral", 24)[len(DEPOSITS):] == "1800"


def test_a_deposit_that_cannot_be_read_is_not_known_and_never_0():
    node = Node()
    node.deposits = {(1, 1001): 610 * RAO, (2, 1002): 5}
    table = node.table
    node.table = lambda b: table(b) | {node.deposit_key(1, 1001): b"\1" * 16}                                # another form: only this subnet
    st = read(node, near="off")
    assert [st.wallets[n, ck(1000 + n)].miner_deposit for n in (1, 2)] == [None, 5] and "deposits:1" in st.missing and "deposits:2" not in st.missing
    node.table, keys = table, node.keys

    def broken(head):
        if head == DEPOSITS:
            raise ConnectionError("no answer")
        return keys(head)
    node.keys = broken
    st = read(node, near="off")
    assert {w.miner_deposit for w in st.wallets.values()} == {None} and "deposits" in st.missing and all(st.wallets.values())
    node.keys = lambda head: [] if head == DEPOSITS else [head + "00"] if head == reads.prefix("SubtensorModule", "MinerCollateral") else keys(head)
    st = read(node, near="off")
    assert "hotkeys do" in st.missing["deposits"]                                                              # the node lost the map


def test_a_young_subnet_with_many_empty_hotkeys_does_not_end_the_read(monkeypatch):
    """its 60 registered hotkeys hold nothing, and only this subnet was asked for. It is not proven complete, all others are read"""
    class Young(Node):
        def table(self, block):
            out = super().table(block)
            out[reads.key_netuid("SubtensorModule", "SubnetworkN", 2)] = (60).to_bytes(2, "little")
            for uid in range(60):
                hot = 50_000 + uid if uid else self.hot[2]
                out[reads.key_netuid("SubtensorModule", "Keys", 2) + uid.to_bytes(2, "little").hex()] = raw(hot)
                out[reads.key_account("TotalHotkeyAlpha", ck(hot)) + (2).to_bytes(2, "little").hex()] = None
                out[reads.key_account("Owner", ck(hot))] = raw(60_000 + uid)
            out[reads.key_netuid("SubtensorModule", "TotalAlphaStaked", 2)] = u64(1000 * RAO)
            return out
    node = Young((1, 2))
    node.stake.pop(9002)
    node.stake[node.owner[2]] = {}
    node.locks = [x for x in node.locks if x[1] != 2]
    node.pool[2]["a_out"] = 1000 * RAO
    monkeypatch.setattr(reads, "GUARD_FROM", [HEAD])
    st = read(node, [(1, ck(node.owner[1])), (2, ck(node.owner[2]))], candidates={1: [ck(9001)]})
    assert st.near[1] is not None and st.near.get(2) is None and "not proven complete" in st.missing["near:2"] and reads.EMPTY == {}
