"""`python -m dtao_live.service check`: is everything there that the service needs? One line per item in plain words, never a key or an address. Changes nothing.

ok        fine
MISSING   needed now; the line says what to do
later     not needed yet; the line says before which step it is
The answer at the end says what is next; the steps are in INSTALL.md."""
from __future__ import annotations

import shutil
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import addon, disks
from .nodes import Node
from .redact import clean
from .settings import Settings, make_nodes, secret
from .watch import HEARTBEAT, MEMORY

OK, MISSING, LATER, WARNING = "ok", "MISSING", "later", "warning"          # warning: it works, but look at it
SEED, PRIVATE, PUBLIC = "the start values", "the private run", "going public"
RELEASE = Path(__file__).resolve().parents[2]
NUMBER_KEY = "0x26aa394eea5630e07c48ae0c9558cef702a5c1b19ab7a04f536c519aca4983ac"      # System.Number: the state of a block names its own number
NEEDED: frozenset[str] = frozenset()          # items that are missing, not "off", when config.toml says nothing about them: alerts, dead-man, blob, backups, watcher
HELP = {                                      # what to do, for the installation in containers; an add-on for another kind of host has its own (addon.py)
    "database": "Look at compose.yaml (INSTALL.md).",
    "not loaded": "run the bootstrap.",
    "load again": "Run the bootstrap again.",
    "start values": "The start values are not in: run the bootstrap.",
    "secrets": "secrets_dir",
    "local node": "",
    "one node": "There is no node behind the first one: add an archive node with external = true, or the numbers stop when the first one does.",
    "bot": "your Telegram bot",
    "test alert": "docker/dtao.sh service testalert",
    "dollar key": ". A demo key of CoinGecko is free.",
    "tell": "Open an issue.",
    "no backup": "There is no database backup yet: LAST_OK is not in backup_dir.",
    "old backup": ".",
    "no restore": "RESTORE_OK is not in backup_dir.",
    "not started": "The service has not run yet, and the watcher looks after it.",
    "no watcher": "The watcher does not run (python -m dtao_live.watch, every two minutes).",
    "no disk": "If the disk is there: the bootstrap puts the file .dtao-live-folder into it.",
    "no right": "Look at compose.yaml (INSTALL.md).",
    "connection": "Is it running, and is the dsn in config.toml right?",
}
LONG_AGO = 180 * 7200                         # the oldest state the scores ask for


@dataclass(frozen=True)
class Line:
    mark: str
    name: str
    text: str


class Todo(Exception):
    """not there yet: (what to do, the step it is needed before; "" = now)"""

    def __init__(self, text: str, before: str = ""):
        super().__init__(text)
        self.before = before


def line(name: str, fn: Callable[[], str]) -> Line:
    try:
        return Line(OK, name, fn())
    except Todo as e:
        return Line(LATER, name, f"{e} Needed before {e.before}.") if e.before else Line(MISSING, name, clean(str(e)))
    except (Exception, SystemExit) as e:  # noqa: BLE001 - every item is shown
        return Line(MISSING, name, f"{type(e).__name__}: {clean(str(e))[:240]}")


def given(s: Settings, name: str) -> bool:
    """the secret file has content"""
    try:
        return bool(name and secret(s, name))
    except SystemExit:
        return False


# ---- the items
def rules() -> str:
    from .reads import rules as load
    from .sign_inputs import known
    if load().lock_now(1000, True, 1) != 1000:
        raise Todo("The rule file gives a wrong value: the release is damaged, unpack it again.")
    return f"rule files load, {len(known().exchanges)} exchange wallets known"


def db_tests() -> str:
    """the file .dbtests says that every database test passed on this Postgres; who ran them writes it"""
    try:
        return f"all passed on this Postgres, {(RELEASE / '.dbtests').read_text().strip()}"
    except OSError:
        return "not run on this Postgres (README, Tests); the service does not need them"


def database(conn: Any) -> str:
    want = {"data_checksums": "on", "wal_level": "replica", "listen_addresses": ""}
    wrong = [f"{k} is '{v}' and not '{w}'" for k, w in want.items() if (v := conn.execute(f"SHOW {k}").fetchone()[0]) != w]
    if wrong:
        raise Todo(f"Postgres does not run with our settings ({'; '.join(wrong)}). {HELP['database']}")
    role, high = conn.execute("SELECT current_user, rolsuper OR rolcreatedb OR rolcreaterole FROM pg_roles WHERE rolname = current_user").fetchone()
    if high or role != "dtao_writer":
        raise Todo(f"The service signs in as '{role}'. The dsn in config.toml must have user=dtao_writer.")
    return f"local socket, checksums on, role {role} without extra rights"


def history(conn: Any) -> str:
    from .db.migrate import files, plan
    have = dict(conn.execute("SELECT number, sha256 FROM schema_migration").fetchall())
    todo = [p.name for _n, p, _sha in plan(have, files())]
    n, events = conn.execute("SELECT count(*), coalesce(sum(events), 0) FROM archive_range").fetchone()
    if not n:
        raise Todo(f"The event history is not loaded: {HELP['not loaded']}", SEED)
    if todo:
        raise Todo(f"The load is not complete ({', '.join(todo)} is not applied). {HELP['load again']}")
    at = conn.execute("SELECT block FROM sync_cursor WHERE name = 'events'").fetchone()
    return f"{int(events):,} events, complete to block {at[0]:,}" if at else "loaded"


def start_values(conn: Any) -> str:
    members = conn.execute("SELECT count(*) FROM member").fetchone()[0]
    at = conn.execute("SELECT block FROM sync_cursor WHERE name = 'cut'").fetchone()
    if not members or at is None:
        raise Todo(HELP["start values"], PRIVATE)
    return f"{members:,} wallet rows, daily checks to block {at[0]:,}"


def one_node(n: Node) -> str:
    """answers, and has the old state we will ask it for (the state itself says which block it is)"""
    n.head = n.finalized()
    old = n.head - (min(n.keep_blocks, LONG_AGO) if n.keep_blocks else LONG_AGO)
    try:
        raw = n.link().rpc("old state", "state_getStorage", [NUMBER_KEY, n.hash_of(old)], lambda v: None if v else "empty")
        same = int.from_bytes(bytes.fromhex(raw[2:]), "little") == old
    except Exception as e:  # noqa: BLE001
        raise Todo(f"It answers (block {n.head:,}), but has no state of block {old:,}: set keep_blocks in config.toml to what it really keeps. {clean(str(e))[:100]}") from None
    if not same:
        raise Todo(f"It answers with the state of another block when asked for {old:,}. Do not use this node.")
    return f"block {n.head:,}, has the state back to {old:,}" + (", paid" if n.external else "")


def _reachable_by_now(s: Settings, e: Any) -> bool:
    """its address is set, so a failure is the node's and not an open step"""
    return not e.get("url_file") or given(s, e["url_file"])


def nodes(s: Settings, make: Callable[[Settings], Any]) -> list[Line]:
    out, heads = list[Line](), dict[int, int]()
    for e in s.endpoints:
        name = f"node '{e.get('name')}'"

        def ask(e: Any = e) -> str:
            if any(x in e.get("url", "") for x in PLACEHOLDERS):
                raise Todo("Put the address of this node into config.toml ([[endpoints]], url), or delete the block.")
            if e.get("url_file") and not given(s, e["url_file"]):
                raise Todo(f"Put the address with its key into {HELP['secrets']}/{e['url_file']} (one line, wss://...).")
            n = make(_only(s, e)).nodes[0]
            text = one_node(n)
            if any(x in e.get("url", "") for x in ("//localhost", "//127.")) and not may_reach_local():
                raise Todo(HELP["local node"])
            heads[len(out)] = n.head or 0
            return text
        out.append(line(name, ask))
    if not any(e.get("external") for e in s.endpoints):
        out.append(Line(MISSING, "nodes", HELP["one node"]))
    if any(x.mark == OK and not e.get("external") for x, e in zip(out, s.endpoints, strict=False)):
        out = [Line(WARNING, x.name, f"{x.text} Scores, prices and pages go on without it; only the old days of newly linked wallets wait.")
               if i < len(s.endpoints) and x.mark == MISSING and s.endpoints[i].get("external") and _reachable_by_now(s, s.endpoints[i]) else x for i, x in enumerate(out)]
    for i, head in heads.items():
        if out[i].mark == OK and (late := max(heads.values()) - head) > s.max_lag:
            out[i] = Line(WARNING, out[i].name, f"It is {late:,} blocks behind (at {head:,}): it is stuck, or still catches up. The service uses the next node, and this one again once it is there.")
    return out


PLACEHOLDERS = ("OWN_NODE_IP", "SECOND_NODE_IP", "REMOTE-NODE")


def may_reach_local() -> bool:
    """is the service allowed to ask a node on this machine? A sandbox of the host can forbid it (addon.py)"""
    return True


def _only(s: Settings, e: Any) -> Settings:
    from dataclasses import replace
    return replace(s, endpoints=(e,))


def alerts(s: Settings) -> str:
    if not s.telegram_token_file and "alerts" not in NEEDED:
        return "off (no telegram_token_file in config.toml): messages are in the log and on the status page"
    if not given(s, s.telegram_token_file):
        raise Todo(f"Put the token of {HELP['bot']} into {HELP['secrets']}/telegram_token.")
    if not s.telegram_chat.lstrip("-").isdigit():
        raise Todo('Put the chat id into config.toml: telegram_chat = "123456789".')
    who = f"problems call {s.alert_user_name or 'you'}" if s.alert_user_id else "nobody is called by name in a message: alert_user_id is not set"
    return f"token and chat id are there, {who}. {HELP['test alert']} sends one message"


def dead_man(s: Settings) -> str:
    if not s.deadman_url_file and "dead-man" not in NEEDED:
        return "off (no deadman_url_file in config.toml)"
    name = s.deadman_url_file or "deadman_url"
    if not given(s, name):
        raise Todo(f"Put the check-in address into {HELP['secrets']}/{name}.", PRIVATE)
    if not s.deadman_url_file:
        raise Todo('The address is there, but config.toml does not name it: deadman_url_file = "deadman_url".')
    if not secret(s, name).startswith("https://"):
        raise Todo("The check-in address must begin with https://.")
    return "check-in address is there"


def blob(s: Settings) -> str:
    from .publish import BlobSink
    if s.publish_mode == "dry" and not s.blob_token_file and "blob" not in NEEDED:
        return "not used: the files stay in publish_dir"
    name = s.blob_token_file or "blob_token"
    if not given(s, name):
        raise Todo(f"Put the token of the Blob store into {HELP['secrets']}/{name}.", "" if s.publish_mode == "blob" else PUBLIC)
    try:
        sink = BlobSink(secret(s, name), s.blob_api)
    except Exception as e:  # noqa: BLE001
        raise Todo(f"{e}. Copy it again from the store's page.") from None
    return f"token is there; the public file will be {sink.public}/live.json"


def dollar(s: Settings) -> Line:
    if not s.usd_price:
        return Line(OK, "dollar price", "switched off (usd_price = false)")
    if not given(s, s.usd_key_file):
        return Line(LATER, "dollar price", f"from TaoMarketCap, every 30 seconds. No CoinGecko key: it compares and steps in. Put it into {HELP['secrets']}/{s.usd_key_file}{HELP['dollar key']}")
    return Line(OK, "dollar price", "from TaoMarketCap, every 30 seconds; the CoinGecko key is there to compare")


def window_pools(conn: Any) -> Line:
    """the pools of the last 180 days, which the scores take from the database (pool_grid.py)"""
    from .db.points import Points
    from .db.store import EventStore
    from .pool_grid import KEEP, holes
    points = Points(EventStore(conn))
    if (at := points.last_state_block()) is None:
        return Line(LATER, "own pools", f"They come with the first start. Needed before {PRIVATE}.")
    bad = holes(points.grid_blocks(at - KEEP), points.load_state(at).starts, at)
    if bad:
        some = ", ".join(f"SN{n} blocks {a:,} to {b:,}" for n, (a, b) in list(bad.items())[:4])
        return Line(WARNING, "own pools", f"{len(bad)} subnet(s) have a gap in the last 180 days: {some}. While a window starts in it, its Owner flow is \"pending\". {HELP['tell']}")
    return Line(OK, "own pools", "no gap in the last 180 days: window starts need no archive")


def switches(s: Settings) -> str:
    if s.publish_mode == "dry":
        if s.publish_prices or s.publish_scores:
            raise Todo('publish_prices or publish_scores is on, but publish_mode is "dry": nothing would be uploaded.')
        return f"PRIVATE: files go to {s.publish_dir}, nothing is uploaded"
    return f"PUBLIC: prices {'on' if s.publish_prices else 'off'}, scores {'on' if s.publish_scores else 'off'}"


def backups(s: Settings, now: float) -> str:
    if not s.backup_dir and "backups" not in NEEDED:
        return "off (backup_dir is empty): what is lost can be fetched again with the bootstrap"
    age = _age_h(s.backup_dir, "LAST_OK", now)
    if age is None:
        raise Todo(HELP["no backup"], PRIVATE)
    if age > s.backup_max_h:
        raise Todo(f"The last backup is {age:.0f} hours old{HELP['old backup']}")
    tested = _age_h(s.backup_dir, "RESTORE_OK", now)
    if tested is None:
        raise Todo(f"A backup is there, but restoring it was never tried: {HELP['no restore']}", PRIVATE)
    return f"last backup {age:.0f} h ago, restore tried {tested / 24:.0f} days ago"


def _age_h(folder: str, name: str, now: float) -> float | None:
    try:
        return (now - (Path(folder) / name).stat().st_mtime) / 3600
    except OSError:
        return None


def watcher(s: Settings, now: float) -> str:
    """only once the service has run: without the timer nobody says that the service is down"""
    if not s.watch_dir and "watcher" not in NEEDED:
        return "off (watch_dir is empty)"
    if _age_h(s.data_dir, HEARTBEAT, now) is None:
        raise Todo(HELP["not started"], PUBLIC)
    age = _age_h(s.watch_dir, MEMORY, now)
    if age is None or age > 0.25:
        raise Todo(HELP["no watcher"])
    return "looks after the service every 2 minutes"


BEFORE_LOAD = {"": 45, "database": 45, "backups": 10}            # as bootstrap.needs


def disk(s: Settings, name: str, loaded: bool, free: Callable[[str], Any] = shutil.disk_usage) -> str:
    gb, need = disks.free_gb(s, free)[name], s.disk_warn_gb if loaded else BEFORE_LOAD[name]
    if gb < need:
        raise Todo(f"Only {gb:.0f} GB are free, {need} GB are needed{'' if loaded else ' for the load'}.")
    return f"{gb:.0f} GB free"


def folders(s: Settings) -> str:
    for d, what in ((s.data_dir, "database"), *([(s.backup_dir, "backups")] if s.backup_dir else [])):
        if not disks.there(d):
            raise Todo(f"{disks.gone(d, what)}. Mount it (findmnt, df -h). {HELP['no disk']}")
    for d in (s.data_dir, s.status_dir, s.publish_dir):
        probe = Path(d) / ".check"
        try:
            probe.write_text("x")
            probe.unlink()
        except OSError as e:
            raise Todo(f"The service cannot write in {d} ({e.strerror}). {HELP['no right']}") from None
    return "the service can write its files"


# ---- all of it
def run(s: Settings, connect: Callable[[Settings], Any], make: Callable[[Settings], Any] = make_nodes, now: float | None = None,
        free: Callable[[str], Any] = shutil.disk_usage) -> list[Line]:
    now = time.time() if now is None else now
    out = [line("release", rules), line("database tests", db_tests)]
    try:
        conn = connect(s)
    except Exception as e:  # noqa: BLE001
        out.append(Line(MISSING, "database", f"No connection: {clean(str(e))[:160]}. {HELP['connection']}"))
        loaded = False
    else:
        out += [line("database", lambda: database(conn)), line("event history", lambda: history(conn)), line("start values", lambda: start_values(conn))]
        loaded = out[-2].mark == OK
        if out[-1].mark == OK:
            try:
                out.append(window_pools(conn))
            except Exception as e:  # noqa: BLE001 - every item is shown
                out.append(Line(WARNING, "own pools", f"could not be looked at: {type(e).__name__}"))
    out += nodes(s, make)
    out += [line("alerts", lambda: alerts(s)), line("dead-man check", lambda: dead_man(s)), line("Blob store", lambda: blob(s)), line("publishing", lambda: switches(s)), dollar(s),
            line("backup", lambda: backups(s, now)), line("watcher", lambda: watcher(s, now)), *(line(f"disk of the {n}" if n else "disk", lambda n=n: disk(s, n, loaded, free)) for n in disks.places(s)), line("folders", lambda: folders(s))]
    return out


def verdict(lines: Iterable[Line]) -> str:
    lines = list(lines)
    bad = [x.name for x in lines if x.mark == MISSING]
    if bad:
        return f"NOT READY: {len(bad)} item(s) are missing now: {', '.join(bad)}."
    for step in (SEED, PRIVATE, PUBLIC):
        if open_ := [x.name for x in lines if x.mark == LATER and x.text.endswith(f"before {step}.")]:
            return f"Ready up to {step}. Before {step}: {', '.join(open_)}."
    n = sum(x.mark == WARNING for x in lines)
    return f"ALL THERE, with {n} warning{'s' if n > 1 else ''}." if n else "ALL THERE."


def show(lines: list[Line]) -> int:
    width = max(len(x.name) for x in lines)
    for x in lines:
        print(clean(f"  {x.mark:<8} {x.name:<{width}}  {x.text}", addresses=False))
    print(verdict(lines))
    return int(any(x.mark == MISSING for x in lines))


addon.into(globals())
