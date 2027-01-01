"""The service's config file (deploy/config.example.toml). Secrets are never in it: it names files inside `secrets_dir`."""
from __future__ import annotations

import logging
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from . import addon, limits, past
from .nodes import Alert, Node, Nodes, connector, pace
from .redact import remember

log = logging.getLogger("dtao.settings")


@dataclass(frozen=True)
class Settings:
    dsn: str
    secrets_dir: str
    endpoints: tuple[Mapping[str, Any], ...]
    sqd_url: str = "https://portal.sqd.dev/datasets/bittensor/stream"   # audit only: a second opinion on events; "" = off
    # chain
    witness_url: str = "wss://entrypoint-finney.opentensor.ai:443"     # public: asked for one block hash when two of our nodes name different ones; "" = nobody is
    max_lag: int = 10                  # [3..100] blocks a node may be behind the best one
    recover_polls: int = 5             # [1..50] good polls before going back to a better node
    timeout_s: float = 60.0            # [10..300] per request
    cross_check_every: int = 20        # [1..1000] with a backup node: compare every n-th block with it
    calls_s: float = 0.0               # [0.2..1000] at most so many requests a second, all nodes together; for a public node 5. 0 = no limit
    fetch_threads: int = 4             # [1..16] parallel block reads while following
    read_connections: int = 4          # [1..8] connections of one score read
    catchup_procs: int = 4             # [0..8] processes for catch-up (decoding is CPU work); 0 = threads
    # scoring
    cycle_s: int = 60                  # [60..900] from the start of one score block to the start of the next; a longer one is followed at once
    external_cycle_s: int = 120        # [120..3600] cycle while only the paid node works (about 150 calls each, estimate)
    rewards_per_epoch: bool = False    # Owner cut lock and Core flow with each epoch's rewards about a minute after it (cut_epochs.py); false = every hour, the older way
    poll_s: int = 12                   # [6..60] how often new blocks are fetched
    deep_every_s: int = 3600           # [600..86400] each subnet: control signs and full near-10% check, a few subnets per cycle
    audit_hour: int = 3                # [0..23] UTC
    search_on_acts: bool = True        # search a subnet for the owner's wallets in the score after an act that can make or end a link, not only every hour
    cheap_links: bool = True           # a new link reads the wallet's stake at its own acts, not every epoch of its old days (new_links.py)
    links_at_once: bool = True         # Owner cut lock and Core flow of a subnet with a new owner wallet or link are worked out in the next passes; false = with the next hour
    behind_max: int = 30               # [10..300] blocks behind the head: no scoring
    # publishing: both switches are off after an install
    publish_mode: str = "dry"          # dry = files in publish_dir; blob = Vercel Blob
    publish_prices: bool = False
    publish_scores: bool = False
    publish_details: bool = False      # sn/<netuid>.json, the live subnet pages; up to 2,000,000 uploads a month (at most 10 dollars), see uploads_month
    publish_dir: str = "/data/out"
    blob_api: str = "https://vercel.com/api/blob"
    live_min_s: int = 60               # live.json never more often than this: up to 43,200 uploads a month
    price_s: int = 30                  # [30..900] prices.json: price, market cap and price change alone; at least 120 while only the paid node works
    page_ask_s: int = 15               # [10..60] so often an open page asks for prices.json; it goes up right behind every live.json then. 0 = off: the page asks every minute, the older way
    usd_price: bool = True             # the dollar line under the market cap (usd.py): TaoMarketCap, else CoinGecko (only when the file with the key has one), else the chain
    usd_key_file: str = "coingecko_key"
    detail_min_s: int = 300            # a subnet file; every 15 minutes when the month's uploads run short (publish.file_interval)
    packs: int = 0                     # [8..30] the subnet files in so many packs, all new every pack_every_s (packs.py); 0 = single files, the older way. The site must know them first
    publish_trail: bool = True         # trail/<netuid>-<version>.json, the whole trail of the owner's alpha for the tracing page; goes with publish_scores
    charts: bool = False               # price charts of the subnet pages and the table, new every hour (price_chart.py)
    trends: bool = True                # the values of every day for the card "Alignment trends", new once a day (trends.py); goes with publish_scores. A site that does not know them ignores them
    owner_positions: bool = False      # the open longs and shorts of the owner side in the subnet files (owner_positions.py). The site must know them first
    subnet_names: bool = True          # the chain's name of each subnet in live.json (names.py). A site that does not know the field ignores it
    pack_every_s: int = 60             # [60..900] 15 packs a minute are 657,000 uploads a month
    page_jobs: int = 2                 # [1..4] processes that make the subnet pages side by side, about 350 MB each
    blob_token_file: str = ""
    file_sets: bool = True             # with packs: scores, subnet pages and wallet files of a block go up as one set and the pages change all at once (file_sets.py); needs the page builder, which is not part of this repository. false = each for itself
    uploads_month: int = 2_000_000     # [10000..2000000] our own limit of uploads a month; subnet files slow down before it and stop there, live.json does not. 0.2.17 does not know this name
    blob_puts_month: int = 1_000_000   # [10000..1000000] the name of this limit up to 0.2.17: less than 1,000,000 still counts, as a lower limit of your own
    deadman_url_file: str = ""
    telegram_token_file: str = ""
    telegram_chat: str = ""
    alert_user_id: int = 0             # whom a message with sound calls by name: his Telegram user id, a number; 0 = nobody
    alert_user_name: str = ""          # the name shown there
    alert_summary_hour: int = 7        # [0..23] UTC: the silent summary of the day, only when something is open
    # grades
    limits_file: str = limits.FILE     # beside the config file: the limits of the grades (limits.py). Without the file: the built-in ones
    # host
    data_dir: str = "/data/work"
    status_dir: str = "/data/status"
    backup_dir: str = ""               # where your own backups touch LAST_OK; "" = none
    watch_dir: str = ""                # what the watcher (watch.py, systemd only) remembers, on another disk than the data; "" = no watcher
    backup_max_h: int = 30             # [24..200] alert when the last backup is older
    disk_warn_gb: int = 50             # [10..500] free on a disk we write to: alert
    disk_stop_gb: int = 42             # [5..500] on the disk of the database: the service stops before it is full


LIMITS = {"calls_s": (0.2, 1000), "max_lag": (3, 100), "recover_polls": (1, 50), "timeout_s": (10, 300), "cross_check_every": (1, 1000), "fetch_threads": (1, 16), "read_connections": (1, 8),
          "catchup_procs": (0, 8), "cycle_s": (60, 900), "external_cycle_s": (120, 3600), "deep_every_s": (600, 86400), "audit_hour": (0, 23), "alert_summary_hour": (0, 23),
          "behind_max": (10, 300), "poll_s": (6, 60), "uploads_month": (10_000, 2_000_000), "blob_puts_month": (10_000, 1_000_000), "backup_max_h": (24, 200),
          "disk_warn_gb": (10, 500), "disk_stop_gb": (5, 500), "live_min_s": (60, 3600), "price_s": (30, 900), "page_ask_s": (10, 60), "packs": (8, 30), "pack_every_s": (60, 900), "page_jobs": (1, 4), "detail_min_s": (300, 86400)}

MAY_BE_OFF = ("page_ask_s", "packs", "calls_s")   # 0 switches it off


DEFAULTS: dict[str, Any] = {}                     # an add-on's own defaults, for what the config file does not say


def most_uploads(s: Settings) -> int:
    """our own limit of uploads a month"""
    return s.uploads_month if s.blob_puts_month >= LIMITS["blob_puts_month"][1] else min(s.uploads_month, s.blob_puts_month)


def load(path: str | Path, watcher: bool = False) -> Settings:
    """the watcher goes on when data_dir does not answer: it must live to tell"""
    raw = DEFAULTS | tomllib.loads(Path(path).read_text())
    known = {f.name for f in fields(Settings)}
    if unknown := sorted(raw.keys() - known):
        raise SystemExit(f"STOP: unknown settings {unknown}")
    if missing := [k for k in ("dsn", "endpoints") if not raw.get(k)]:
        raise SystemExit(f"STOP: settings {missing} are missing")
    raw["secrets_dir"] = os.environ.get("CREDENTIALS_DIRECTORY") or raw.get("secrets_dir", "")
    raw["endpoints"] = tuple(raw["endpoints"])
    for k, (lo, hi) in LIMITS.items():
        if k in raw and not lo <= raw[k] <= hi and not (k in MAY_BE_OFF and raw[k] == 0):
            raise SystemExit(f"STOP: {k} = {raw[k]} is outside {lo}..{hi}")
    if type(raw.get("alert_user_id", 0)) is not int or raw.get("alert_user_id", 0) < 0 or type(raw.get("alert_user_name", "")) is not str:
        raise SystemExit("STOP: alert_user_id is a number without quotes, alert_user_name a name in quotes")
    if raw.get("publish_mode", "dry") not in ("dry", "blob"):
        raise SystemExit("STOP: publish_mode is 'dry' or 'blob'")
    if "host=/" not in raw["dsn"]:
        raise SystemExit("STOP: the database is reached through its local socket only (dsn needs host=/...)")
    s = Settings(**raw)
    limits.begin(Path(path).parent / s.limits_file, s.data_dir)
    try:
        past.begin(s.data_dir)
    except SystemExit as e:
        if not watcher:
            raise
        log.warning("%s", e)
    return s


def secret(s: Settings, name: str) -> str:
    """content of a file in secrets_dir; the name must be a plain file name"""
    if not name or Path(name).name != name:
        raise SystemExit("STOP: a secret is named by its file name only")
    try:
        text = (Path(s.secrets_dir) / name).read_text().strip()
    except OSError as e:
        raise SystemExit(f"STOP: secret file {name}: {e.strerror}") from None
    if not text:
        raise SystemExit(f"STOP: secret file {name} is empty")
    return remember(text)


def make_nodes(s: Settings, alert: Alert = lambda _k, _t: None) -> Nodes:
    """[{name, url | url_file, keep_blocks, external}], in order of preference"""
    out = []
    pace(s.calls_s)
    for e in s.endpoints:
        if unknown := e.keys() - {"name", "url", "url_file", "keep_blocks", "external"}:
            raise SystemExit(f"STOP: endpoint {e.get('name')}: unknown {sorted(unknown)}")
        url = e.get("url") or secret(s, e.get("url_file", ""))
        url = url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        if not url.startswith(("ws://", "wss://")):
            raise SystemExit(f"STOP: endpoint {e['name']}: not a ws address")
        out.append(Node(e["name"], connector(url, s.timeout_s), int(e.get("keep_blocks", 0)), bool(e.get("external", False)), s.read_connections))
    others = [Node("witness", connector(s.witness_url, min(s.timeout_s, 20.0)), external=True)] if s.witness_url else []
    return Nodes(out, alert, max_lag=s.max_lag, recover_polls=s.recover_polls, witnesses=others)


addon.into(globals())
