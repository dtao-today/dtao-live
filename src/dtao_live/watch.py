"""The watcher: a small program with its own timer (every 2 minutes), without the database. It tells you when the service itself cannot: it does not
start, crashes again and again, stopped for good, hangs, or the disk of its data is not mounted. What it knows is in one file (watch.json in watch_dir),
so that it works without the disk of the data; every message goes straight to Telegram.

    python -m dtao_live.watch --config FILE

It reads what systemd says about dtao-live.service, the service's heartbeat file and the reason the service left behind (last_error).
Only for an installation as the systemd unit dtao-live; with containers their restart policy does this work. Stopped by hand (`systemctl stop`) is no problem. One message, changed to "solved" after 10 good minutes; the words and the rules are those of alerts.py. A service that
stood still and restarted itself (hung.py) is told too. When this machine is down or Telegram is broken, the dead-man check outside says so."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import addon, disks, hung
from .alert_texts import Fact, Incident, Tag
from .alerts import SITE_FILE, Telegram, Teller
from .redact import clean, safe_output
from .settings import Settings, load, secret

UNIT = "dtao-live.service"
STARTING_S = 300                             # so long it may fail to start before it is a problem
ALIVE_S = 300                                # over is a problem only when the last sign of life is at most so old
SILENT_S = 900                               # so long without a sign of life although it runs
START_S, START_LONG_S = 1800, 7200           # the first round after an update or a long stop: told after half an hour, a case for a restart after two
CALM_S = 900                                 # so long without a new restart: not a crash loop
HEARTBEAT, LAST_ERROR, MEMORY = "heartbeat", "last_error", "watch.json"


def database() -> str:
    """the unit of Postgres, for the command in a message"""
    return "postgresql"


def beat(data_dir: str) -> None:
    """the service's sign of life"""
    try:
        (Path(data_dir) / HEARTBEAT).touch()
    except OSError:
        pass                                 # a full disk has its own alert


def leave_reason(data_dir: str, text: str) -> None:
    """the last words of the service, for the message of the watcher"""
    try:
        (Path(data_dir) / LAST_ERROR).write_text(clean(text)[:600])
    except OSError:
        pass


def clear_reason(data_dir: str) -> None:
    try:
        (Path(data_dir) / LAST_ERROR).unlink(missing_ok=True)
    except OSError:
        pass


def problem(unit: Mapping[str, str], silent_s: float | None, why: str, mem: dict[str, Any], now: float, up_s: float | None = None) -> Fact | None:
    """what is wrong now and since when; `mem` keeps the restarts seen. up_s = how long this run of the service lasts"""
    state, restarts = unit.get("ActiveState", "?"), int(unit.get("NRestarts") or 0)
    if restarts > mem.get("restarts", restarts):
        mem["crashed"], mem["crashes"] = now, mem.get("crashes", 0) + restarts - mem["restarts"]
        mem.setdefault("crashing_since", now)
    mem["restarts"] = restarts
    if now - mem.get("crashed", 0) > CALM_S:
        mem.pop("crashing_since", None)
        mem.pop("crashes", None)
    alive = now - (silent_s or 0)
    if state == "failed":
        return Fact("watch:full" if "GB free" in why else "watch:stopped", why, alive)
    if state == "inactive":
        return None                          # stopped by hand, or never started
    if state != "active":
        mem.setdefault("crashing_since", now)
        mem["crashed"], mem["crashes"] = now, mem.get("crashes", 0) + 1
    if now - mem.get("crashing_since", now) >= STARTING_S and mem["crashes"] >= 3:
        return Fact("watch:crash", why, mem["crashing_since"])
    if state == "active" and silent_s is not None and silent_s > SILENT_S:
        first = up_s is not None and silent_s > up_s - 60               # no sign of life after its first one: it still starts
        if not first:
            return Fact("watch:hung", "", alive)
        if silent_s > START_S:
            return Fact("watch:starting" if silent_s <= START_LONG_S else "watch:hung", "", alive)
    return None


def restarted(folder: Path, mem: dict[str, Any]) -> Fact | None:
    """the service ended itself because it stood still (hung.py), and we have not told it yet"""
    rows = hung.past(folder)
    if not rows or rows[-1][0] <= mem.get("hung", 0):
        return None
    return Fact("watch:restarted", rows[-1][1], rows[-1][0] - hung.HUNG_S)


def unit_state() -> dict[str, str]:
    out = subprocess.run(["systemctl", "show", UNIT, "-p", "ActiveState,NRestarts,Result,ActiveEnterTimestampMonotonic"], capture_output=True, text=True, timeout=30, check=True).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def look(s: Settings, unit: Mapping[str, str], teller: Teller, now: float, monotonic: float | None = None) -> Fact | None:
    folder, own = Path(s.data_dir), Path(s.watch_dir)
    try:
        mem = json.loads((own / MEMORY).read_text())
    except (OSError, ValueError):
        mem = {}
    for old in ("told", "text", "good"):                 # of the release before
        mem.pop(old, None)
    if "hung" not in mem:                                # what happened before the first look is no news
        mem["hung"] = max([r[0] for r in hung.past(folder)], default=0)
    try:
        silent: float | None = now - (folder / HEARTBEAT).stat().st_mtime
    except OSError:
        silent = None
    try:
        why = clean((folder / LAST_ERROR).read_text())
    except OSError:
        why = ""
    entered = int(unit.get("ActiveEnterTimestampMonotonic") or 0) / 1e6
    fact = problem(unit, silent, why, mem, now, None if not entered or monotonic is None else monotonic - entered)
    lost = not disks.there(s.data_dir)               # also when the unit is "inactive": systemd does not even try to start it without its disk
    x = Incident(**mem["incident"]) if mem.get("incident") else None
    if lost:
        since = mem.setdefault("lost", now)
        fact = Fact(f"watch:disk:{database()}", f"{disks.gone(s.data_dir, 'database')}", since)
    else:
        mem.pop("lost", None)
        news = restarted(folder, mem)
        if fact is None:
            fact = news
        if fact is None and x is not None and x.solved is None and (site_problems(folder) or silent is None or silent > ALIVE_S):
            fact = Fact(x.top, "", x.since)                          # its numbers are still old, or it shows no life yet: the same incident
    if unit.get("ActiveState") == "inactive" and not lost:
        if x is not None:
            x.good = None                            # stopped by hand, for example for a repair: nothing to say, and not "solved" either
    else:
        x = teller.follow(x, [fact] if fact else [], now)
        if x is not None and x.solved is None and not teller.undelivered_since and (rows := hung.past(folder)):
            mem["hung"] = max(mem["hung"], rows[-1][0])
    mem["incident"] = None if x is None else asdict(x)
    tmp = own / (MEMORY + ".tmp")
    tmp.write_text(json.dumps(mem))
    os.replace(tmp, own / MEMORY)
    return fact


def site_problems(folder: Path) -> list[str]:
    """what the service says is open now about the public numbers (alerts.py)"""
    try:
        return [str(k) for k in json.loads((folder / SITE_FILE).read_text())]
    except (OSError, ValueError, TypeError):
        return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    s = load(ap.parse_args(argv).config, watcher=True)
    teller = Teller(Telegram(secret(s, s.telegram_token_file), s.telegram_chat), Tag(s.alert_user_id, s.alert_user_name))
    fact = look(s, unit_state(), teller, time.time(), time.monotonic())
    print(f"{fact.key}: {fact.text}" if fact else "nothing to report")
    if teller.error:
        print(teller.error)
        return 1
    return 0


addon.into(globals())

if __name__ == "__main__":
    safe_output()
    sys.exit(main())
