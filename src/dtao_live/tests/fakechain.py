"""A chain in memory and nodes that serve it, each with its own faults. Used by the follower, repair and service tests."""
from __future__ import annotations

from dtao_live import follower as F
from dtao_live import reads
from dtao_live.nodes import Node, Nodes

S = "SubtensorModule."
K = ["0x" + f"{i:02x}" * 32 for i in range(1, 9)]


def h(n: int, fork: int = 0) -> str:
    return f"0x{fork:02x}{n:062x}"


def stake(who: int, alpha: int, n: int = 7, name: str = "StakeAdded") -> dict:
    return {"extrinsic_idx": 1, "event": {"module_id": "SubtensorModule", "event_id": name, "attributes": [K[who], K[7], 5, alpha, n, 0]}}


class Chain:
    def __init__(self, start: int, head: int, spec: int = 600):
        self.start, self.head, self.default_spec = start, head, spec
        self.events: dict[int, list[dict]] = {}
        self.specs: dict[int, int] = {}

    def records(self, n: int) -> list[dict]:
        return [{"extrinsic_idx": None, "event": {"module_id": "System", "event_id": "ExtrinsicSuccess", "attributes": []}}, *self.events.get(n, [])]

    def spec(self, n: int) -> int:
        return max((b, s) for b, s in {0: self.default_spec, **self.specs}.items() if b <= n)[1]


class Sub:
    """the client of one node"""

    def __init__(self, node: FakeNode):
        self.n = node

    def close(self) -> None:
        pass

    def rpc_request(self, method, params):
        self.n.calls += 1
        if self.n.down:
            raise ConnectionError(f"connect to {self.n.url} failed")
        return {"result": getattr(self, method)(*params)}

    def chain_getFinalizedHead(self):
        return self.n.hash(self.n.chain.head - self.n.lag)

    def chain_getHeader(self, at):
        return {"number": hex(int(at[4:], 16))}

    def chain_getBlockHash(self, block):
        return self.n.hash(block)

    def state_getStorage(self, key, at):
        assert key == reads.prefix("Timestamp", "Now")
        return "0x" + (1_700_000_000_000 + 12_000 * int(at[4:], 16)).to_bytes(8, "little").hex()

    def state_queryStorageAt(self, keys, at):
        n = int(at[4:], 16)
        c = self.n.chain
        count = len(self.n.records(n))
        gone = n in self.n.no_state or (self.n.keep and n < c.head - self.n.keep)
        values = {} if gone else {
            reads.NUMBER_KEY: n.to_bytes(4, "little"), F.EVENTS: bytes([count << 2]) + n.to_bytes(4, "little") if n not in self.n.empty else None,
            F.COUNT: len(c.records(n)).to_bytes(4, "little"), F.PARENT: bytes.fromhex(self.n.hash(n - 1)[2:]), F.UPGRADE: F_compact(c.spec(n)),
            F.NOW: (1_700_000_000_000 + 12_000 * n).to_bytes(8, "little")}
        return [{"block": at, "changes": [[k, None if values.get(k) is None else "0x" + values[k].hex()] for k in keys]}]


def F_compact(x: int) -> bytes:
    return (x << 2 | 1).to_bytes(2, "little") if x < 2**14 else (x << 2 | 2).to_bytes(4, "little")


class FakeNode(Node):
    def __init__(self, chain: Chain, name="own", external=False, keep=0):
        super().__init__(name, lambda: Sub(self), keep_blocks=keep, external=external)
        self.chain, self.url, self.keep = chain, f"wss://{name}.example/secret-key", keep
        self.down, self.lag, self.calls, self.fork = False, 0, 0, 0
        self.empty: set[int] = set()                  # blocks whose event list comes back empty
        self.no_state: set[int] = set()
        self.wrong: dict[int, list[dict]] = {}        # other events than the chain has
        self.short: set[int] = set()                  # one event of the block is left out

    def hash(self, n: int) -> str:
        return h(n, self.fork)

    def records(self, n: int) -> list[dict]:
        r = self.wrong.get(n, self.chain.records(n))
        return r[:-1] if n in self.short else r


def decoder(nodes: list[FakeNode]):
    """stands for the metadata decoder: finds the node by its connection"""
    def decode(link, _hash, _spec, raw):
        return link.sub().n.records(int.from_bytes(raw[1:5], "little"))
    return decode


def world(start=100, head=130, names=("own", "paid"), alert=lambda _k, _t: None, **k):
    chain = Chain(start, head)
    nodes = [FakeNode(chain, n, external=n == "paid") for n in names]
    k.setdefault("clock", lambda: 1_700_000_000 + 12 * chain.head + 20)             # the head of the chain is 20 s old
    return chain, nodes, Nodes(nodes, alert, **k), decoder(nodes)
