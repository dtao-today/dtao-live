"""Alerts to the owner's Telegram. What is told, how and in which words: alert_texts.py. Here: one incident = one message.

A loud problem opens an incident and sends its message, with sound. Problems of the same group (everything that makes the public numbers old is one group) join it.
When it is over for SETTLE_S, that same message is changed to "solved". Still open: one reminder after REMIND_S, then one a day. Back again within REOPEN_S: the
same message is opened again; a change makes no sound, so the reminder then comes after BACK_S already.
Everything else waits for one silent summary a day, and is not sent at all when nothing is open at that hour.

The watcher (watch.py) uses the same `Teller` with a file as its memory. While its incident is open, the service sends nothing of the group of the public numbers:
they have the same cause, and the watcher closes its message only when the service has none of them open (`SITE_FILE`).

The bot can be shared with other services: this file only ever calls sendMessage and editMessageText, never getUpdates. Token and chat id come from the host's config
and never reach a log line or an error text."""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from . import alert_texts as T
from .alert_texts import Fact, Incident, Tag
from .redact import clean

log = logging.getLogger("dtao.alerts")
REMIND_S, DAY_S = 3 * 3600, 86_400
BACK_S = 1800
SETTLE_S = 600
REOPEN_S = 6 * 3600
KEEP_S = 2 * DAY_S                        # a solved incident is remembered so long
PAUSE_S = 60                              # after a failed send the others wait: a dead bot must not hold up the service
NOTED_S = 3600                            # a quiet problem that was over sooner is only in the log
AFTER_S = 3600                            # quiet problems that open so soon after an incident belong to it
SITE_FILE = "site_problems.json"          # for the watcher: which problems of the public numbers are open
WATCHER_S = 600                           # a watcher that was not heard of for so long no longer speaks for the service
MAX_STORED = 900


@dataclass
class Open:
    text: str
    opened: float
    sent: float | None = None              # not used since 0.2.10 (the incident knows it); the column stays for the release before
    gone: float | None = None              # a quiet problem that is over and waits for the summary


class Memory(Protocol):
    def all(self) -> dict[str, Open]: ...
    def put(self, key: str, x: Open) -> None: ...
    def drop(self, key: str) -> None: ...
    def docs(self) -> dict[str, dict[str, Any]]: ...
    def keep(self, name: str, doc: dict[str, Any]) -> None: ...
    def forget(self, name: str) -> None: ...


class InMemory:
    def __init__(self) -> None:
        self.rows: dict[str, Open] = {}
        self.kept: dict[str, dict[str, Any]] = {}

    def all(self) -> dict[str, Open]:
        return dict(self.rows)

    def put(self, key: str, x: Open) -> None:
        self.rows[key] = x

    def drop(self, key: str) -> None:
        self.rows.pop(key, None)

    def docs(self) -> dict[str, dict[str, Any]]:
        return dict(self.kept)

    def keep(self, name: str, doc: dict[str, Any]) -> None:
        self.kept[name] = doc

    def forget(self, name: str) -> None:
        self.kept.pop(name, None)


class InTable:
    """open problems and the messages in the chat survive a restart: no second message, no lost reminder"""

    def __init__(self, conn: Any):
        self.conn = conn

    def all(self) -> dict[str, Open]:
        rows = self.conn.execute("SELECT key, text, extract(epoch FROM opened_at), extract(epoch FROM sent_at), extract(epoch FROM gone_at) FROM alert").fetchall()
        return {k: Open(t, float(o), None if s is None else float(s), None if g is None else float(g)) for k, t, o, s, g in rows}

    def put(self, key: str, x: Open) -> None:
        self.conn.execute("INSERT INTO alert (key, text, opened_at, sent_at, gone_at) VALUES (%s, %s, to_timestamp(%s), to_timestamp(%s), to_timestamp(%s)) "
                          "ON CONFLICT (key) DO UPDATE SET text = EXCLUDED.text, opened_at = EXCLUDED.opened_at, sent_at = EXCLUDED.sent_at, gone_at = EXCLUDED.gone_at",
                          (key, x.text, x.opened, x.sent, x.gone))

    def drop(self, key: str) -> None:
        self.conn.execute("DELETE FROM alert WHERE key = %s", (key,))

    def docs(self) -> dict[str, dict[str, Any]]:
        return {n: json.loads(d) for n, d in self.conn.execute("SELECT name, doc FROM alert_message").fetchall()}

    def keep(self, name: str, doc: dict[str, Any]) -> None:
        self.conn.execute("INSERT INTO alert_message (name, doc) VALUES (%s, %s) ON CONFLICT (name) DO UPDATE SET doc = EXCLUDED.doc", (name, json.dumps(doc)))

    def forget(self, name: str) -> None:
        self.conn.execute("DELETE FROM alert_message WHERE name = %s", (name,))


class Chat(Protocol):
    """both raise when Telegram did not take it, for whatever reason that may pass"""
    def send(self, text: str, loud: bool, answer_to: int | None = None) -> int: ...
    def edit(self, message: int, text: str) -> bool: ...          # False = this message can never be changed


class Teller:
    """one incident and its message; knows whether Telegram takes anything"""

    def __init__(self, chat: Chat | None, tag: Tag, clock: Callable[[], float] = time.time):
        self.chat, self.tag, self.clock = chat, tag, clock
        self.undelivered_since: float | None = None
        self.error = ""
        self._tried = 0.0

    def follow(self, x: Incident | None, facts: Sequence[Fact], now: float) -> Incident | None:
        """facts = what is open in this group now. Returns the incident as it is after that; it changes only with what was delivered"""
        live = x is not None and x.solved is None
        mine = [f for f in facts if f.ripe or live and x is not None and f.key in x.keys]
        if not mine:
            if x is not None and live:
                x.good = x.good or now
                if now - x.good >= SETTLE_S:
                    self._solve(x, now)
            return None if x is not None and x.solved is not None and now - x.solved > KEEP_S else x
        if T.group(mine[0].key) == T.SUBNETS:
            top = T.subnets_fact(mine, now)
        else:
            top = min([*mine, *(f for f in facts if f.key in T.CAUSES)], key=lambda f: T.rank(f.key))
            top = replace(top, since=min(f.since for f in mine), asks=any(T.asks(f) for f in mine if f.ripe))            # the cause gives the words, but the sound is that of all that is open
        other = x is not None and bool(top.lines) and not {f.key for f in mine} & set(x.keys)          # other subnets than those of the solved message
        if x is None or x.solved is not None and (other or now - x.solved > REOPEN_S):
            n = self.send(T.problem(top, now, self.tag), T.asks(top))              # nothing for him to do: no sound. The reminder after REMIND_S always has something, and a sound
            if n is None:
                return x
            x = Incident(now, since=top.since, ids=[n], told=now, asked=T.asks(top))
            return self._words(x, top, mine, now)
        news = T.asks(top) and not x.asked                            # until now there was nothing to do for him: that needs a sound
        if x.solved is not None:                                        # back again
            y = replace(x, times=x.times + 1, back=now, solved=None, good=None, reminders=0, told=now)
            if not self._show(y, top, mine, now):
                return x
            x = y
        x.good = None
        if news:
            n = self.send(T.problem(top, now, self.tag), True, x.ids[0])
            if n is None:
                return x
            x.ids.append(n)
            x.told, x.asked = now, True
        if top.key != x.top or not {f.key for f in mine} <= set(x.keys):
            self._show(x, top, mine, now)
        wait = BACK_S if x.back is not None and not x.reminders else DAY_S if x.reminders else REMIND_S
        if all(f.key.startswith("held:") for f in mine):                     # its last score stays for as long as it takes: told once, then a line in the summary
            return x
        if now - x.told >= wait and (n := self.send(T.problem(top, now, self.tag, now - (x.back or x.since)), True, x.ids[0])) is not None:
            x.ids.append(n)
            x.told, x.reminders = now, x.reminders + 1
            x.asked = True
        return x

    @staticmethod
    def _words(x: Incident, top: Fact, mine: Sequence[Fact], now: float) -> Incident:
        x.top = top.key
        x.keys += [k for k in dict.fromkeys([*(() if top.lines else (top.key,)), *(f.key for f in mine)]) if k not in x.keys]
        if top.lines:
            x.cause, x.title, x.since = top.key, f"{T.names(x.keys)} without a new score", min(x.since, top.since)
        elif not x.cause or T.rank(top.key) < T.rank(x.cause):
            x.cause, x.title = top.key, T.title(top, now)
        return x

    def _show(self, x: Incident, top: Fact, mine: Sequence[Fact], now: float) -> bool:
        """changes the first message to what is wrong now"""
        if top.key != x.top or x.back == now:
            fact = top if x.back is None else replace(top, since=x.back)
            done = self.edit(x.ids[0], T.problem(fact, now, self.tag, back=x.back))
            if done is None:
                return False
            if not done:                                                 # the message is gone from the chat
                n = self.send(T.problem(fact, now, self.tag, back=x.back), T.asks(fact))
                if n is None:
                    return False
                x.ids[0] = n
        self._words(x, top, mine, now)
        return True

    def _solve(self, x: Incident, now: float) -> None:
        done = self.edit(x.ids[0], T.solved(x, now))
        if done is None or not done and self.send(T.solved(x, now), False) is None:
            return                                                       # tried again
        for n in x.ids[1:]:
            self.edit(n, T.solved_reminder(x, now))
        x.solved = now

    # ---- the way out
    def _out(self, what: Callable[[Chat], Any], text: str) -> Any:
        """None = not delivered: the same is due again at the next look"""
        if self.chat is None:
            log.warning("no Telegram configured: %s", T.plain(text).replace("\n", " | "))
            return 0
        now = self.clock()
        if self.undelivered_since is not None and now - self._tried < PAUSE_S:
            return None
        try:
            got = what(self.chat)
            self.undelivered_since, self.error = None, ""
            return got
        except Exception as e:  # noqa: BLE001 - an alert must never stop the service
            self.undelivered_since, self._tried = self.undelivered_since or now, now
            self.error = undelivered_text(str(e))
            log.error("alert not delivered: %s", self.error)
            return None

    def send(self, text: str, loud: bool, answer_to: int | None = None) -> int | None:
        got = self._out(lambda c: c.send(text, loud, answer_to), text)
        return None if got is None else int(got)

    def edit(self, message: int, text: str) -> bool | None:
        got = self._out(lambda c: c.edit(message, text), text)
        return True if self.chat is None else None if got is None else bool(got)

    def deaf_for(self) -> float:
        """seconds since the first message that could not be delivered; 0 = the last one was"""
        return 0.0 if self.undelivered_since is None else self.clock() - self.undelivered_since


class Alerts:
    """callable as (key, text) = open or update, (key, None) = good again; since = when it began, if the caller knows. tick(): reminders, "solved", the summary"""

    def __init__(self, memory: Memory, chat: Chat | None, clock: Callable[[], float] = time.time, tag: Tag | None = None, summary_hour: int = 7,
                 data_dir: str | None = None, watch_file: str | None = None):
        self.memory, self.clock, self.summary_hour = memory, clock, summary_hour
        self.teller = Teller(chat, tag or Tag(), clock)
        self.site_file = Path(data_dir) / SITE_FILE if data_dir else None
        self.watch_file = Path(watch_file) if watch_file else None
        self._told_watcher: list[str] | None = None
        self._born = clock()

    def __call__(self, key: str, text: str | None, since: float | None = None) -> None:
        now, x, r = self.clock(), self.memory.all().get(key), T.rule(key)
        if text is None:
            if x is None or x.gone is not None:
                return
            log.info("good again: %s", key)
            if r.how == T.DAILY and now - x.opened >= max(r.wait, NOTED_S):
                self.memory.put(key, replace(x, gone=now))
            else:
                self.memory.drop(key)
            self._tell_watcher(now)
            return
        text = clean(text)[:MAX_STORED]
        if x is None or x.gone is not None and now - x.gone > SETTLE_S:
            x = Open("", since or now)
        if x.text != text:
            log.warning("%s: %s", key, text)
        self.memory.put(key, Open(text, x.opened))
        if r.how == T.LOUD and r.group != T.SUBNETS:                      # those come one by one, and are one message: at the end of the round
            self._group(T.group(key), now)
            self._tell_watcher(now)

    def open(self) -> dict[str, Open]:
        """what is open now"""
        return {k: x for k, x in self.memory.all().items() if x.gone is None}

    def note(self, key: str, text: str) -> None:
        """for information: a line in the next summary that is sent for another reason"""
        log.info("%s: %s", key, text)
        now = self.clock()
        at = f"{key}:{now:.0f}"
        if (had := self.memory.all().get(at)) is not None:                       # two of the same second
            text = had.text if text in had.text else f"{had.text}; {text}"
        self.memory.put(at, Open(clean(text)[:MAX_STORED], now, gone=now))

    def tick(self) -> None:
        now = self.clock()
        groups = {T.group(k) for k in self.open() if T.rule(k).how == T.LOUD} | {n.removeprefix("incident:") for n in self.memory.docs() if n.startswith("incident:")}
        for g in sorted(groups):
            self._group(g, now)
        self._tell_watcher(now)
        self._summary(now)

    def deaf_for(self) -> float:
        return self.teller.deaf_for()

    def _group(self, name: str, now: float) -> None:
        x = self._incident(name)
        doc = None if x is None else asdict(x)
        if name == T.SITE and (x is None or x.solved is not None) and (w := self._watcher(now)) is not None and w.solved is None:
            return                                                       # the message of the watcher stands for these too
        after = 0.0
        if name == T.SUBNETS:                                            # old scores are what a bigger incident leaves behind: they wait for its end, and then their own time
            big = [i for i in (self._incident(T.SITE), self._watcher(now)) if i is not None]
            if any(i.solved is None for i in big):
                return
            after = max([self._born, *(i.good or 0.0 for i in big)])
        facts = [Fact(k, o.text, o.opened, now - max(o.opened, after) >= T.rule(k).wait) for k, o in self.open().items() if T.rule(k).how == T.LOUD and T.group(k) == name]
        new = self.teller.follow(x, facts, now)
        if new is None:
            if doc is not None:
                self.memory.forget(f"incident:{name}")
        elif asdict(new) != doc:
            self.memory.keep(f"incident:{name}", asdict(new))

    def _incident(self, name: str) -> Incident | None:
        doc = self.memory.docs().get(f"incident:{name}")
        return None if doc is None else Incident(**doc)

    # ---- with the watcher
    def _watcher(self, now: float) -> Incident | None:
        """its incident; None also when it does not run: then nobody else speaks"""
        try:
            assert self.watch_file is not None
            if now - self.watch_file.stat().st_mtime > WATCHER_S:
                return None
            doc = json.loads(self.watch_file.read_text()).get("incident")
            return Incident(**doc) if doc else None
        except (AssertionError, OSError, ValueError, TypeError, AttributeError):
            return None

    def _tell_watcher(self, now: float) -> None:
        if self.site_file is None:
            return
        keys = sorted(k for k, x in self.open().items() if T.group(k) == T.SITE and T.rule(k).how == T.LOUD and (now - x.opened >= T.rule(k).wait or k in T.CAUSES))
        if keys == self._told_watcher:
            return
        try:
            tmp = self.site_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(keys))
            os.replace(tmp, self.site_file)
            self._told_watcher = keys
        except OSError as e:                                             # a full disk has its own alert
            log.warning("the watcher could not be told: %s", type(e).__name__)

    # ---- once a day
    def _summary(self, now: float) -> None:
        docs, at = self.memory.docs(), datetime.fromtimestamp(now, UTC)
        today = at.date().isoformat()
        if (last := docs.get("summary", {}).get("day")) == today or at.hour < self.summary_hour:
            return
        if last is None:                                                 # just installed: begins with the next day
            self.memory.keep("summary", {"day": today})
            return
        rows = {k: x for k, x in self.memory.all().items() if T.rule(k).how == T.DAILY}
        incidents = [Incident(**d) for n, d in docs.items() if n.startswith("incident:")] + ([w] if (w := self._watcher(now)) else [])
        windows = [(x.since, (x.good or now) + AFTER_S) for x in incidents if T.group(x.cause) in (T.SITE, "watch")]

        def own(x: Open) -> bool:
            """not just what an incident left behind"""
            return now - x.opened >= DAY_S or not any(a <= x.opened <= b for a, b in windows)
        due = [Fact(k, x.text, x.opened) for k, x in rows.items() if x.gone is None and now - x.opened >= T.rule(k).wait and own(x)]
        if held := [Fact(k, x.text, x.opened) for k, x in self.open().items() if k.startswith("held:") and now - x.opened >= REMIND_S]:
            due.append(T.held_line(held, now))
        over = [(Fact(k, x.text, x.opened), x.gone - x.opened) for k, x in rows.items() if x.gone is not None and not k.startswith("links") and own(x)]
        links = [x.text for k, x in sorted(rows.items()) if k.startswith("links")]
        text = T.summary(due, over, links, sum(x.solved is None and not all(k.startswith("held:") for k in x.keys) for x in incidents), now)
        if text is not None and self.teller.send(text, False) is None:
            return
        for k, x in rows.items():
            if x.gone is not None:
                self.memory.drop(k)
        self.memory.keep("summary", {"day": today})


def undelivered_text(error: str) -> str:
    """Telegram's answer in words the owner can act on"""
    for code, text in (("HTTP 401", "the bot token is wrong"), ("HTTP 404", "the bot token is wrong"), ("HTTP 400", "the chat id is wrong"),
                       ("HTTP 403", "the bot may not write to this chat: open the chat with the bot and press Start, or add it to the group")):
        if code in error:
            return f"{clean(error)}: {text}"
    return clean(error)


class Telegram:
    """the bot's side of one chat"""

    def __init__(self, token: str, chat: str, timeout: float = 15.0):
        self._token, self._chat, self._timeout = token, chat, timeout

    def _call(self, method: str, body: dict[str, Any]) -> dict[str, Any]:
        """Telegram's answer, also when it says no (`ok` false, `error_code`, `description`)"""
        body = {"chat_id": self._chat, "link_preview_options": {"is_disabled": True}, **body}
        req = urllib.request.Request(f"https://api.telegram.org/bot{self._token}/{method}", json.dumps(body).encode(), {"content-type": "application/json"})  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as r:  # noqa: S310 - fixed https address
                return dict(json.load(r))
        except urllib.error.HTTPError as e:
            try:
                said = str(json.load(e).get("description", ""))
            except Exception:  # noqa: BLE001 - no words, then only the number counts
                said = ""
            return {"ok": False, "error_code": e.code, "description": said.lower()}
        except Exception as e:  # noqa: BLE001 - some errors carry the address, and the token is in it: only the kind goes on
            raise RuntimeError(f"Telegram: {type(e).__name__}") from None

    @staticmethod
    def _no(got: dict[str, Any]) -> RuntimeError:
        return RuntimeError(f"Telegram: HTTP {got.get('error_code', '?')}")

    def send(self, text: str, loud: bool, answer_to: int | None = None) -> int:
        body: dict[str, Any] = {"text": text, "parse_mode": "HTML", "disable_notification": not loud}
        if answer_to:
            body["reply_parameters"] = {"message_id": answer_to, "allow_sending_without_reply": True}
        got = self._call("sendMessage", body)
        if not got.get("ok") and "parse" in got.get("description", ""):      # better without markup than not at all
            log.error("Telegram did not take the HTML of a message")
            got = self._call("sendMessage", {**{k: v for k, v in body.items() if k != "parse_mode"}, "text": T.plain(text)})
        if not got.get("ok"):
            raise self._no(got)
        return int(got["result"]["message_id"])

    def edit(self, message: int, text: str) -> bool:
        got = self._call("editMessageText", {"message_id": message, "text": text, "parse_mode": "HTML"})
        if got.get("ok") or "not modified" in got.get("description", ""):
            return True
        if got.get("error_code") == 400:
            return False
        raise self._no(got)


def ping(url: str, timeout: float = 10.0) -> bool:
    """dead-man check-in: the outside service raises the alarm when these stop"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 - address from the root-only config
            return bool(200 <= r.status < 300)
    except Exception as e:  # noqa: BLE001 - as above: the address is a secret
        log.warning("dead-man check-in failed: %s", type(e).__name__)
        return False
