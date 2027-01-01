"""What the owner reads in Telegram: one table, alert key -> how it is told and in which words, and the functions that make a message of it.

  LOUD    a message of its own: the site shows something wrong or old, or he has to do something. With sound and his tag when he can do something, now or because it is still open
          after three hours; without both when there is nothing to do yet
  DAILY   no message of its own: one line in the silent summary of the day, when it is still open then
  LOG     only in the log and on the status page

Telegram HTML. Written for somebody who is no programmer and reads it at night: what is wrong, what visitors see, what the service does itself, and only when he
has to act: what, with one command to paste. Whatever comes from data is cut first and escaped then; it never carries markup of its own."""
from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from . import addon, held_words

LOUD, DAILY, LOG = "loud", "daily", "log"
BAD, GOOD, CALM = "🔴", "✅", "🔵"
NAME = "dtao-live"                           # the bot can be shared with other services: every message says whose it is
MAX_TITLE, MAX_DETAIL, MAX_TEXT = 140, 220, 1500
MAX_KINDS = 4                                # of subnets without a new score: lines in one message
MAX_LINES = 12                               # of a summary
SUBNETS = "subnets"                          # one incident for all single subnets without a new score
SITE = "site"                                # one incident for everything that makes the public numbers old: they have one cause most of the time

OLD = "There are no new numbers since {since}."
FINE = "The site is live."
FORWARD = "Open an issue with this message: somebody has to look at it."
CODE = "Open an issue with this message: this needs a change in the code."
LATER = "Try a restart; the command can take up to 8 minutes. If this message is not solved half an hour later, open an issue."
LOOK = "Open an issue with this message: somebody should look whether the rules need an update."
RESTART = "docker/dtao.sh restart"
CHECK = "docker/dtao.sh check"


@dataclass(frozen=True)
class Rule:
    how: str
    why: str                                 # why it is loud, daily or log only
    title: str                               # {text} = what the caller said, {subnets} = the subnets named in it
    site: str = FINE                         # {since}
    does: str = ""
    you: str = ""                            # "" = he has nothing to do
    run: str = ""                            # the command for it. {last} = the end of the key
    wait: int = 0                            # seconds before it is told: what is over by then is only in the log
    group: str = ""                          # the incident it belongs to; "" = the first word of its key
    what: str = ""                           # its name under "Affected"
    detail: bool = False                     # the caller's words as well: they are needed to act
    sound: bool = False                      # with a sound from the first message on, also when he has nothing to do


# the order inside SITE is the order of the causes: the first one that is open gives the message its words
RULES: dict[str, Rule] = {
    # ---- from the watcher (watch.py): the service itself cannot say these
    "watch:disk": Rule(LOUD, "nothing runs without this disk", "The disk of the database is not mounted", OLD, "Nothing is written until it is back.",
                       "Mount the disk and start again:", "mount -a && systemctl start {last} dtao-live", group="watch", detail=True),
    "watch:stopped": Rule(LOUD, "the service does not come back by itself", "The service has stopped", OLD, "It does not start again by itself, because a restart would only repeat the fault.",
                          "Open an issue with this message first. When the cause is gone:", "systemctl start dtao-live", group="watch", detail=True),
    "watch:full": Rule(LOUD, "the service does not come back by itself", "The service has stopped, because a disk is nearly full", OLD, "It stopped before the disk was full, so nothing is damaged.",
                       "Free some space, then:", "systemctl start dtao-live", group="watch", detail=True),
    "watch:crash": Rule(LOUD, "the site is old and restarts do not help", "The service does not stay up", OLD, "It is started again every minute.",
                        "This shows which part fails. Open an issue with the answer:", CHECK, group="watch", detail=True),
    "watch:hung": Rule(LOUD, "the site is old and the service does not notice", "The service stands still", OLD, "It could not help itself this time.", "Restart it. The command can take up to 8 minutes:", RESTART, group="watch"),
    "watch:starting": Rule(LOUD, "the site is old", "The service needs long to start", OLD, "After an update or a long stop it reads old days first; that can take an hour. Please do not restart it.", group="watch"),
    "watch:restarted": Rule(LOUD, "the site was old for a quarter of an hour or more", "The service stood still and has restarted itself", OLD,
                            "It reads the missing blocks and goes on by itself.", group="watch"),
    # ---- the public numbers
    "nodes:none": Rule(LOUD, "the site is old", "No chain node answers", OLD, "The service asks all nodes again every few seconds and goes on as soon as one answers.",
                       "See which node is down, then start it again:", CHECK, 300, SITE, "all numbers"),
    "nodes:fork": Rule(LOUD, "the site is old", "Our nodes disagree about the chain", OLD, "The service asks all nodes again every few seconds and goes on as soon as most of them agree.", FORWARD, "", 300, SITE,
                       "all numbers", True),
    "nodes:stale": Rule(LOUD, "the site is old", "Our nodes get no new blocks", OLD, "The service goes on by itself with the next block.",
                        "Look at a block explorer. If it shows new blocks, restart your own node. If not, the chain itself stands still: then there is nothing to do.", "", 0, SITE, "all numbers"),
    "events:read": Rule(LOUD, "the site is old", "The chain cannot be read", OLD, "The service tries again with every block, on each of our nodes.", "", "", 900, SITE, "all numbers", True),
    "events:gap": Rule(LOUD, "the site is old", "Some blocks are missing", OLD, "The service reads them again.", "", "", 900, SITE, "all numbers"),
    "behind": Rule(LOUD, "the site is old", "The service is still catching up with the chain", OLD, "It reads the missing blocks. The scores go on by themselves after that.", "", "", 900, SITE, "all numbers"),
    "mass": Rule(LOUD, "publishing is stopped", "Publishing is stopped: the prices of many subnets cannot be read", OLD,
                 "The service reads them again every minute, and publishing starts again by itself when at most 20% of the subnets lack their price.", "", "", 0, SITE, "all numbers", True),
    "mass:held": Rule(LOUD, "so many old scores have one cause: something stands still", "Many subnets show an old score", "These subnets show their last scores with their date. All others are live.",
                      "The service tries again with every new score.", FORWARD, wait=3 * 3600, detail=True),
    "mass:subnets": Rule(LOUD, "so many at once have one cause most of the time", "Many subnets have a problem at once", "These subnets show their last scores since {since}. All others are live.",
                         "The repairs run by themselves.", FORWARD, detail=True),
    "publish": Rule(LOUD, "publishing fails", "The new numbers cannot be uploaded", OLD, "The service tries again every minute.", "This shows what the file store (Vercel Blob) answers:",
                    "docker/dtao.sh service testpublish", 600, SITE, "scores", True),
    "publish:check": Rule(LOUD, "the site shows something wrong", "The site shows other numbers than the service sent", "Since {since} the public file is not the one the service made.",
                          "Every upload is read back and compared, and the next one replaces it.", "", "", 900, SITE, "scores"),
    "scores": Rule(LOUD, "the scores on the site are old", "The scores on the site are old", "The last scores went up at {since}.",
                   "The service tries again with every block.", "", "", 0, SITE, "scores", sound=True),
    "prices": Rule(LOUD, "the prices on the site are old", "The prices on the site are old", "The last prices went up at {since}. The scores are updated separately.",
                   "The service asks for new prices every 30 seconds.", "", "", 0, SITE, "prices"),
    "pools": Rule(LOUD, "the site shows no price", "Some subnets have no price: {subnets}", "They say \"pending\" since {since}. All other subnets are live.", "The service reads them again every minute.", "", "", 1800,
                  SITE, "prices of some subnets"),
    "publish:files": Rule(LOUD, "the subnet pages are old", "The subnet pages get no new numbers", "The table on the front page is live. The subnet pages are as they were at {since}.",
                          "The service tries again with every update.", "", "", 1800, SITE, "subnet pages"),
    "parts": Rule(LOUD, "the subnet pages are old", "The subnet pages get no new numbers", "The table on the front page is live. The subnet pages are as they were at {since}.",
                  "The service makes them again after every score.", "", "", 600, SITE, "subnet pages"),
    # ---- something is wrong inside, and the site is live
    "values": Rule(LOUD, "what depends on this value stands still until a new release", "The chain gives a value in another form", "What depends on it keeps its last numbers with their time. Everything else is live.",
                   "The service looks again at every new chain version.", CODE, wait=300, detail=True),
    "error": Rule(LOUD, "a part of the service fails again and again", "A part of the service does not work", "The site is live. If scores are affected, there is a separate message.",
                  "The service tries this part again, at least once an hour.", FORWARD, wait=1800, detail=True),
    "events:hole": Rule(LOUD, "some numbers can be wrong", "Blocks are missing in the database", "The site is live and goes on. Some numbers can be wrong.",
                        "The service asks all nodes for these blocks every hour.", "An archive node has them: look whether one is in config.toml and answers.", wait=1800, detail=True),
    "events:unread": Rule(LOUD, "some numbers can be wrong", "The events of some blocks cannot be decoded", "The site is live and goes on without these events. Some numbers can be wrong.",
                          "The service tries these blocks again every 10 minutes.", CODE, detail=True),
    "nodes:key": Rule(LOUD, "the paid node is the only help when our own one fails", "A node refuses us: {text}", FINE, "The other nodes do its work.",
                      "Look at the account of this provider: the key or the plan may have ended.", wait=3600),
    "nodes:away": Rule(LOUD, "nobody would notice until the last node fails too", "A node is of no use for more than a day: {text}", FINE, "The other nodes do its work.", "Look what is wrong with it, or take it out of config.toml:", CHECK),
    "clock": Rule(LOUD, "times on the site and all delays are measured with it", "The clock of this server is wrong", FINE, "", "Set the time of the server, then look at the answer:", "timedatectl", wait=1800, detail=True),
    "limits": Rule(LOUD, "he has just changed them and must know that they do not count", "The new limits of the grades are not used: limits.toml has a mistake", "The site is live. The message below says which limits it uses now.", "",
                   "Correct the line named here, then restart:", RESTART, detail=True),
    # ---- publishing or scores on hold
    "audit": Rule(LOUD, "some numbers can be wrong", "The daily check found a difference", "The site is live and goes on. Some numbers can be wrong.",
                  "The service reads again from the nodes what differs, works the scores out again and repeats the check every hour. This message changes when it is clean.", FORWARD, detail=True),
    "unknown": Rule(LOG, "of releases before 0.2.15: their open message still has to end", "The scores are paused: the chain sends an event the service does not know", group="paused", what="scores"),
    "upgrade": Rule(LOG, "of releases before 0.2.15: their open message still has to end", "The scores are paused since the chain upgrade", group="paused", what="scores"),
    "hold": Rule(LOUD, "publishing is stopped", "Publishing is on hold: {last}", OLD, "It was stopped by hand. The service ends the hold by itself after 24 hours.", "When the reason is over earlier:", "docker/dtao.sh service release {last}", detail=True),
    # ---- single subnets: one message for all of them (subnets_fact)
    "subnets": Rule(LOUD, "the message made of the four below", "", does="The service tries again with every new score, about once a minute.", group=SUBNETS),
    "expired": Rule(LOG, "of releases before 0.2.17: their open message still has to end", "", group=SUBNETS),
    "subnet": Rule(LOUD, "the repairs did not help; the subnet gets no new score until somebody looks at it", "", you=FORWARD, wait=900, group=SUBNETS, detail=True),
    "fell": Rule(LOUD, "a subnet has no score for more than 15 minutes", "", wait=900, group=SUBNETS),
    "held": Rule(LOUD, "a subnet shows an old score for more than 15 minutes", "", wait=900, group=SUBNETS),
    # ---- the host
    "disk": Rule(LOUD, "no new numbers when the disk is full", "{text}", FINE, "The service stops writing before the disk is full, and goes on by itself when there is room.", "Free some space. This shows what is big:", "du -xhd2 / 2>/dev/null | sort -h | tail -20"),
    "disk:database": Rule(LOUD, "no new numbers when the disk is full", "{text}", FINE, "The service stops writing before the disk is full, and goes on by itself when there is room.", "Free some space. This shows what is big:",
                          "docker system df -v"),
    "disk:backups": Rule(LOUD, "no new backup fits", "{text}", FINE, "", "Free some space in backup_dir.", wait=1800),
    "backup": Rule(LOUD, "without a backup a broken disk costs days", "{text}", FINE, "It touches LAST_OK in backup_dir after each good backup.", "Look at your backup job.", ""),
    "backup:place": Rule(LOUD, "a broken disk would take the database and its backup", "The newest backup is on the disk of the database", FINE, "The next backup, tomorrow, is moved when there is room.",
                         "Free some space on the disk of the backups.", detail=True),
    "backup:disk": Rule(LOUD, "no backup is made", "The disk of the backups is not mounted", FINE, "No backup is made until it is back.", "Mount the disk and make a backup:",
                        "mount -a"),
    "quota": Rule(LOUD, "subnet pages stop when the month's uploads are used up", "The uploads of this month are nearly used up", "The site is live. The subnet pages are updated less often.",
                  "The service saves uploads, so that the front page stays live until the end of the month.", "Look at the usage page of Vercel Blob. The limit is blob_puts_month in config.toml.", detail=True),
    # ---- the silent summary
    "nodes:odd": Rule(DAILY, "the numbers come from the nodes that agree", "One node follows another chain and is not used: {text}", wait=0),
    "events:two": Rule(DAILY, "the block most nodes name is stored", "Two nodes gave different answers for a block, please forward: {text}", wait=0),
    "hold:ended": Rule(DAILY, "only a person opens a hold", "{text}", wait=0),
    "nodes:switch": Rule(DAILY, "the numbers are live from the next node, and the service goes back by itself", "Our first node is not used, another one does its work: look at the first one", wait=3600),
    "chain": Rule(DAILY, "nothing stops and nothing changes by itself; it can wait for the morning", "The chain has changed, please open an issue with this line: {text}"),
    "lent": Rule(DAILY, "no market cap on a few subnets; read again every minute", "No market cap, because open longs could not be read: {subnets}", wait=3600),
    "trends": Rule(DAILY, "only the card Alignment trends is older, and a missed day is made later", "The alignment trends are not up to date", wait=3600),
    "trends:empty": Rule(DAILY, "only the card Alignment trends shows a gap", "The alignment trends have days without values: {text}", wait=3600),
    "shown": Rule(DAILY, "the score is right, one number beside it is old", "The site shows an older Owner cut lock than the one just worked out: {text}", wait=600),
    "trends:old": Rule(DAILY, "no page asks for these files", "Old copies of the alignment trends could not be deleted", wait=24 * 3600),
    "charts": Rule(DAILY, "only the price charts are older", "The price charts are not up to date", wait=3600),
    "parts:late": Rule(LOUD, "wallet lists of a few subnets are old", "Some subnet pages show older wallet lists: {subnets}", "Their scores and prices are live. The lists say from when they are.",
                       "The service makes them again after every score.", "", "", 0, SITE, "subnet pages"),
    "parts:some": Rule(DAILY, "a few subnet pages are older, all others are live", "Some subnet pages are not up to date: {subnets}", wait=3600),
    "slow": Rule(DAILY, "the numbers are live, only later than planned", "New numbers come up later than planned", wait=3600),
    "search": Rule(DAILY, "a new wallet of an owner is found later", "The hourly search for wallets of the owners is late", wait=3600),
    "cut": Rule(DAILY, "the last value is shown, with its date", "Owner cut lock and Core flow are not up to date", wait=3600),
    "cut:hour": Rule(DAILY, "the last value is shown, with its date", "The hourly update of Owner cut lock and Core flow is late", wait=3600),
    "cut:second": Rule(DAILY, "a second calculation that nothing on the site waits for", "The daily second calculation of Owner cut lock is late", wait=24 * 3600),
    "cut:archive": Rule(DAILY, "the last value is shown, with its date", "Old days are missing that only an archive node has: {subnets}", wait=3600),
    "cut:epoch": Rule(DAILY, "the value of the last hour is used", "The two ways to count Owner cut lock differ, the hourly value is used: please forward", wait=0),
    "cut:check": Rule(DAILY, "the value of the daily check is used", "The hourly and the daily Owner cut lock differ, the daily value is used: please forward", wait=0),
    "cut:table": Rule(DAILY, "all values are right, only the list of differences lacks something", "A difference between the hourly and the daily values could not be written down: please forward", wait=0),
    "cut:rules": Rule(LOUD, "all scores stand still", "The scores wait since the update", "There are no new scores since {since}.", "The last scores of before the update are shown, with their date. Prices go on.", FORWARD),
    "cut:loop": Rule(DAILY, "the hourly values go on", "One day of Owner cut lock never gets done: please forward", wait=3600),
    "cut:lock": Rule(DAILY, "one owner has no Owner cut lock, all other subnets go on", "It is not known who got a lock, please forward: {text}", wait=0),
    "second": Rule(DAILY, "the other checks of the audit passed", "The stored events could not be compared with SQD for days", wait=0),
    "miners": Rule(DAILY, "the lists of before are used; only a wallet of an owner that registered since is linked later", "The lists of miners are not up to date", wait=0),
    "trail:files": Rule(DAILY, "only the tracing page shows older files, it says of which block", "The files of the tracing page are not up to date: {text}", wait=0),
    "trail": Rule(DAILY, "the last score of the subnet stays, with its date; it is asked for again every hour", "No node could answer for a day what Owner flow needs from an old block: {text}", wait=0),
    "old_data": Rule(DAILY, "the site runs with the data of before; only price changes and charts of old days are less exact", "The update could not repair the old data, please forward: {text}", wait=0),
    "old_takes": Rule(DAILY, "Owner cut and Owner cut lock over 180 days stay as they were there, up to about half a point off", "Old days of some subnets are not as the release expects them, please forward: {text}", wait=0),
    "pools:other": Rule(DAILY, "the first read is kept and used from then on", "A pool was read twice with different values, please forward: {text}", wait=0),
    "sqd": Rule(DAILY, "our own nodes count, nothing on the site waits for it", "SQD has other events than our nodes, please forward: {text}", wait=0),
    "second:node": Rule(DAILY, "the other checks of the audit passed", "No second node has confirmed the stored events for more than a day", wait=0),
    "values:unseen": Rule(DAILY, "what is read still says what it is, and an empty map is noticed", "The present chain version could not describe itself, please forward: {text}"),
    "clean": Rule(DAILY, "only old rows stay longer in the database", "The daily clean-up of the database was not finished", wait=24 * 3600),
    "tables": Rule(DAILY, "the database works, only with more disk or time than it needs", "Tables of the database need care, please forward: {text}"),
    "publish:old": Rule(DAILY, "no page asks for these files", "Old copies of subnet pages could not be deleted", wait=24 * 3600),
    "charts:old": Rule(DAILY, "no page asks for these files", "Old copies of price charts could not be deleted", wait=24 * 3600),
    "links": Rule(DAILY, "the rules decide, nobody has to answer; only a line in a summary that is sent for another reason", "Linked wallets"),
    "former": Rule(LOG, "known for weeks and over by itself; on the status page", "Owner cut lock and Core flow say \"pending\" after a change of owner: {subnets}"),
}
DEFAULT = Rule(LOUD, "a key that is not in this table: better once too often", "The service reports a problem", "See the status page.", "", "Open an issue with this message.", detail=True)
CAUSES = ("nodes:none", "nodes:fork", "nodes:stale", "events:read", "events:gap", "behind")       # these give a site incident its words even while their own waiting time still runs
RANK = {k: i for i, k in enumerate(RULES)}


@dataclass(frozen=True)
class Tag:
    """whom a loud message calls; nobody without the settings"""
    user: int = 0
    name: str = ""

    def html(self) -> str:
        return f'<a href="tg://user?id={int(self.user)}">{esc(self.name or "you", 40)}</a>' if self.user else ""


@dataclass
class Fact:
    """one open problem"""
    key: str
    text: str
    since: float
    ripe: bool = True
    title: str = ""                          # subnets_fact: several subnets in one message have their words here and not in the table; these are escaped already
    lines: tuple[str, ...] = ()
    asks: bool = False


@dataclass
class Incident:
    """one message in the chat and what belongs to it"""
    opened: float
    top: str = ""                            # the key that gives it its words now
    cause: str = ""                          # the first cause it ever had: that one is named when it is over
    title: str = ""
    since: float = 0.0
    keys: list[str] = field(default_factory=list)
    ids: list[int] = field(default_factory=list)          # the message, then its reminders
    told: float = 0.0                        # the last message with sound
    asked: bool = False                      # did one of them say what he has to do
    reminders: int = 0
    times: int = 1
    back: float | None = None                # it was solved and came back at that time
    good: float | None = None                # nothing is open since then
    solved: float | None = None              # when the message was changed to "Solved"


def rule(key: str) -> Rule:
    best = max((p for p in RULES if key == p or key.startswith(p + ":")), key=len, default=None)
    return DEFAULT if best is None else RULES[best]


def group(key: str) -> str:
    return rule(key).group or key.split(":")[0]


def rank(key: str) -> int:
    return RANK.get(max((p for p in RULES if key == p or key.startswith(p + ":")), key=len, default=""), len(RANK))


def esc(text: str, most: int) -> str:
    """cut, then escaped: never half an entity"""
    text = " ".join(str(text).split())
    return html.escape(text if len(text) <= most else text[:most - 3].rstrip() + "...", quote=True)


def when(t: float, now: float) -> str:
    """02:59 UTC; with the date when that was another day"""
    a, b = datetime.fromtimestamp(t, UTC), datetime.fromtimestamp(now, UTC)
    return f"{a:%H:%M} UTC" if a.date() == b.date() else f"{a.day} {a:%b}, {a:%H:%M} UTC"


def lasted(s: float) -> str:
    m = max(1, round(s / 60))
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m} min" if m and h < 10 else f"{h} h"
    return f"{h // 24} days"


def subnets(text: str, most: int = 8) -> str:
    found = list(dict.fromkeys(re.findall(r"\bSN\d+\b", text)))
    return ", ".join(found[:most]) + (f" and {len(found) - most} more" if len(found) > most else "") if found else "see the status page"


def _fill(words: str, f: Fact, now: float) -> str:
    """the {marks} of the table, each with an escaped value; the table's own words are ours and carry no markup"""
    last = f.key.rsplit(":", 1)[-1]
    safe = {"text": lambda: esc(f.text.rstrip("."), MAX_TITLE), "subnets": lambda: esc(subnets(f.text), MAX_TITLE),
            "since": lambda: when(f.since, now), "last": lambda: esc(last, 40)}
    return re.sub(r"\{(\w+)\}", lambda m: safe[m[1]](), html.escape(words, quote=False))


def _command(f: Fact, r: Rule) -> str:
    """ready to paste: a value from data goes in only when it is one plain word"""
    last = f.key.rsplit(":", 1)[-1]
    if "{last}" in r.run and not re.fullmatch(r"[A-Za-z0-9_@.][A-Za-z0-9_@.-]{0,60}", last):
        return ""
    return html.escape(r.run.replace("{last}", last), quote=False)


def names(keys: Sequence[str], most: int = 8) -> str:
    """held:53, fell:7 -> SN7, SN53"""
    found = sorted({int(k.rsplit(":", 1)[-1]) for k in keys if k.rsplit(":", 1)[-1].isdigit()})
    return ", ".join(f"SN{n}" for n in found[:most]) + (f" and {len(found) - most} more" if len(found) > most else "")


def subnets_fact(facts: Sequence[Fact], now: float) -> Fact:
    """all single subnets without a new score as one problem: a line for each kind and reason. The key says which subnets, so that the message changes when one joins or leaves"""
    of: dict[tuple[str, str], list[Fact]] = {}
    for f in sorted(facts, key=lambda f: (rank(f.key), f.since)):
        kind = f.key.split(":")[0]
        of.setdefault((kind, held_words.reason(f.text) + ", and the automatic repairs did not help" if kind == "subnet" else f.text), []).append(f)
    one, lines = len(facts) == 1, []
    for (kind, why), fs in list(of.items())[:MAX_KINDS]:
        at = when(min(f.since for f in fs), now)
        what = {"held": f"the score of {at} is shown", "subnet": f"no new score since {at}, the last settled one is shown", "fell": f'no score since {at}, the page says "pending"',
                "expired": f'the score is gone, the page says "pending"; the last one was of {at}'}[kind]
        text = f"{what}. {why[:1].upper()}{why[1:]}"
        lines.append(f"{esc(text[:1].upper() + text[1:], MAX_DETAIL)}." if one else f"• {names([f.key for f in fs])}: {esc(text, MAX_DETAIL)}.")
    if len(of) > MAX_KINDS:
        lines.append(f"• and {len(of) - MAX_KINDS} more kinds, see the status page")
    lines.append("Price and market cap are live, and so are all other subnets.")
    kinds, who = {f.key.split(":")[0] for f in facts}, names([f.key for f in facts])
    said = (f"{who} shows an old score" if kinds <= {"held", "subnet"} else f"{who} has no score") if one else f"{len(facts)} subnets have no new score: {who}"
    first = min(facts, key=lambda f: rank(f.key))
    return Fact("subnets:" + ",".join(sorted(f.key for f in facts)), first.text if rule(first.key).detail else "", min(f.since for f in facts), title=said, lines=tuple(lines), asks=any(asks(f) for f in facts))


def held_line(facts: Sequence[Fact], now: float) -> Fact:
    """for the summary: subnets that show an old score, all in one line"""
    since = min(f.since for f in facts)
    return Fact("held", "", since, title=f"{names([f.key for f in facts])}: the last score is shown, the oldest is of {when(since, now)}")


def title(f: Fact, now: float) -> str:
    return f.title or _fill(rule(f.key).title, f, now)


def problem(f: Fact, now: float, tag: Tag, remind: float | None = None, back: float | None = None) -> str:
    """the message of an open problem. remind = open for so long: he may try something even when the first message said there is nothing to do"""
    r = rule(f.key)
    head = f"{BAD} <b>{NAME}: {title(f, now)}</b>" if remind is None else f"{BAD} <b>{NAME}, still open after {lasted(remind)}: {title(f, now)}</b>"
    lines = [head, *(f.lines or [_fill(r.site, f, now)])]
    if back is not None:
        lines.append(f"It was solved and came back at {when(back, now)}.")
    if r.does:
        lines.append(_fill(r.does, f, now))
    if f.text and (f.lines or r.detail and "{text}" not in r.title):
        lines.append(f"<i>Detail: {esc(f.text, MAX_DETAIL)}</i>")
    you, run = (FORWARD if f.asks else "", "") if f.lines else (r.you, _command(f, r))
    if not you and remind is not None:
        you, run = (FORWARD, "") if f.lines else (LATER, RESTART)
    if you:
        lines.append(f"<b>You:</b> {_fill(you, f, now)}" + (f"\n<code>{run}</code>" if run else ""))
    elif remind is None:
        lines.append("Nothing to do now. This message changes when it is over.")
    return "\n".join([*lines, *([t] if (you or r.sound or f.asks or remind is not None) and (t := tag.html()) else [])])


def news(versions: Sequence[tuple[int, int, int]], kinds: Mapping[str, tuple[bool, int, set[int]]], tag: Tag) -> str:
    """one message for what came up at the same time (chain_news.py): a new chain version, events the rules do not know"""
    head = "The chain has a new version" if versions else "The chain sends something new"
    lines = [f"Chain version {before} -> {now} from block {block:,} on." for before, now, block in versions]
    for name, (form, block, nets) in list(kinds.items())[:MAX_KINDS]:
        where = ", ".join(f"SN{n}" for n in sorted(nets)[:8]) + (" and more" if len(nets) > 8 else "")
        lines.append(f"{'New form of the event' if form else 'New event'} {esc(name, 80)} from block {block:,} on" + (f" ({where})." if where else "."))
    if len(kinds) > MAX_KINDS:
        lines.append(f"And {len(kinds) - MAX_KINDS} more kinds of events.")
    doubt = ["Numbers that depend on it can be wrong until an update."] if any(form for form, _b, _n in kinds.values()) else []
    return "\n".join([f"{BAD} <b>{NAME}: {head}</b>", *lines, "The scores go on by the present rules. The site is live.", *doubt, f"<b>You:</b> {LOOK}",
                      *([t] if (t := tag.html()) else [])])


def asks(f: Fact) -> bool:
    """does the message come with a sound and his name"""
    r = rule(f.key)
    return f.asks or bool(r.you) or r.sound


def solved(x: Incident, now: float) -> str:
    end = x.good or now
    old = list(dict.fromkeys(w for k in sorted(x.keys, key=rank) if (w := rule(k).what)))
    if "all numbers" in old:
        old = ["all numbers"]
    a, b = when(x.since, now), when(end, now)
    if "," not in a + b:
        a = a.removesuffix(" UTC")
    lines = [f"{GOOD} <b>{NAME}, solved: {x.title}</b>", f"From {a} to {b}, {lasted(end - x.since)}" + (f", with breaks ({x.times} times)." if x.times > 1 else ".")]
    if old:
        lines.append(f"Not up to date in that time: {', '.join(old)}. Now everything is live again.")
    elif x.keys and group(x.keys[0]) == SUBNETS:
        lines.append(f"{names(x.keys)}: new scores again.")
    return "\n".join(lines)


def solved_reminder(x: Incident, now: float) -> str:
    return f"{GOOD} <b>{NAME}, solved</b> at {when(x.good or now, now)}: {x.title}"


def summary(open_: Sequence[Fact], over: Sequence[tuple[Fact, float]], links: Sequence[str], loud: int, now: float) -> str | None:
    """the silent message of the day; None = there is nothing to tell"""
    if not open_:
        return None
    at = datetime.fromtimestamp(now, UTC)
    lines = []
    for f in sorted(open_, key=lambda f: (rank(f.key), f.since))[:MAX_LINES]:
        age = f"open for {lasted(now - f.since)}"
        lines.append(f"• {title(f, now)} ({f'<b>{age}</b>' if now - f.since >= 86400 else age})")
    if len(open_) > MAX_LINES:
        lines.append(f"• and {len(open_) - MAX_LINES} more, see the status page")
    state = "The site is live." if not loud else "There is an open problem as well: see its own message."
    out = [f"{CALM} <b>{NAME}: summary of {at.day} {at:%b}</b>", f"{state} Nothing here is urgent.", *lines]
    if gone := list(dict.fromkeys(f"{title(replace(f, text=''), now).split(':')[0]} ({lasted(s)})" for f, s in over)):
        out.append(f"Over by itself since yesterday: {'; '.join(gone[:5])}" + (f"; and {len(gone) - 5} more" if len(gone) > 5 else "") + ".")
    if links:
        out.append(f"Linked wallets by the rules: {esc('; '.join(links), 300)}.")
    return "\n".join(out)


def plain(text: str) -> str:
    """the same without markup: for the log, and when Telegram does not take the HTML"""
    return html.unescape(re.sub(r"<[^>]+>", "", text))


addon.into(globals())
