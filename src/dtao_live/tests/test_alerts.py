"""Alerts: one message per incident, changed when it is over; a tag and a sound only when the site is wrong or the owner has to act; the rest once a day without a sound."""
from __future__ import annotations

import ast
import io
import json
import re
import urllib.error
from pathlib import Path

import pytest

from dtao_live import alert_texts as T
from dtao_live import alerts as AL
from dtao_live import held_words as HW
from dtao_live import service as SV
from dtao_live.model import View
from dtao_live.redact import remember
from dtao_live.tests.chat import Chat, Memory
from dtao_live.tests.own_settings import load_in
from dtao_live.tests.pgtest import BOTH, connect

HOME = Path(SV.__file__).parent
T0 = 1_798_250_400.0                                         # 26 Dec 2026, 02:00 UTC
MIN, HOUR = 60, 3600
TAG = T.Tag(4242, "Ann & Co")


class Desk:
    def __init__(self, memory=None, **k):
        self.now, self.chat, self.memory, self.k = T0, Chat(), memory or Memory(), k
        self.start()

    def start(self):
        """a new process with the same memory"""
        self.a = AL.Alerts(self.memory, self.chat, lambda: self.now, TAG, **self.k)

    def run(self, minutes, **problems):
        """rounds of the service, two minutes each; problems: key -> text, written nodes__none"""
        for _ in range(int(minutes // 2)):
            self.now += 120
            for k, text in problems.items():
                self.a(k.replace("__", ":"), text)
            self.a.tick()
        return self.chat


@pytest.fixture(params=BOTH)
def desk(request, tmp_path):
    return Desk(AL.InTable(connect(request.param)), data_dir=str(tmp_path), watch_file=str(tmp_path / "watch.json"))


def test_one_incident_is_one_message_that_ends_as_solved(desk):
    chat = desk.run(20, nodes__none="own: down", prices="No new prices", scores="old")
    assert len(chat.sent) == 1 and chat.loud == [True]
    first = chat.html[0]
    assert first.startswith("🔴 <b>dtao-live: ") and first.endswith('<a href="tg://user?id=4242">Ann &amp; Co</a>')
    assert chat.now_shown[100].startswith("🔴 dtao-live: No chain node answers\nThere are no new numbers since 02:02 UTC.") and "\ndocker/dtao.sh check\n" in chat.now_shown[100]
    desk.start()                                              # a restart forgets nothing
    desk.run(2, nodes__none=None, prices=None, scores=None)
    desk.run(8)
    assert "solved" not in chat.now_shown[100]
    desk.run(4)
    assert len(chat.sent) == 1 and chat.now_shown[100] == ("✅ dtao-live, solved: No chain node answers\nFrom 02:02 to 02:22 UTC, 20 min.\n"
                                                           "Not up to date in that time: all numbers. Now everything is live again.")
    assert desk.a.open() == {}


def test_what_he_has_to_do_gets_a_sound_even_when_the_message_is_already_there(desk):
    chat = desk.run(4, prices="No new prices")
    assert len(chat.sent) == 1 and "Nothing to do now" in chat.sent[0]
    desk.run(12, prices="No new prices", publish="1 file(s): TimeoutError")
    assert len(chat.sent) == 2 and chat.loud == [False, True] and chat.answers[101] == 100 and "docker/dtao.sh service testpublish" in chat.sent[1]
    desk.run(2, prices=None, publish=None)
    desk.run(12)
    assert len(chat.sent) == 2 and all("solved" in t for t in chat.now_shown.values())


def test_reminders_after_three_hours_then_once_a_day(desk):
    chat = desk.run(178, prices="x")
    assert len(chat.sent) == 1
    desk.run(6, prices="x")
    assert len(chat.sent) == 2 and "still open after 3 h: The prices" in chat.sent[1] and "docker/dtao.sh restart" in chat.sent[1] and chat.loud[1]
    desk.run(23 * 60, prices="x")
    assert len(chat.sent) == 2
    desk.run(70, prices="x")
    assert len(chat.sent) == 3 and "still open after 27 h" in chat.sent[2]
    desk.run(2, prices=None)
    desk.run(12)
    assert len(chat.sent) == 3 and [t[:25] for t in chat.now_shown.values()] == ["✅ dtao-live, solved: The "] + ["✅ dtao-live, solved at 05"] * 2


def test_a_problem_that_comes_and_goes_opens_the_same_message_again(desk):
    chat = desk.run(4, mass="30 of 128 subnets")
    for _ in range(10):                                       # bad, good, bad, good
        desk.run(2, mass=None)
        desk.run(2, mass="30 of 128 subnets")
    assert len(chat.sent) == 1 and chat.edits == []
    desk.run(2, mass=None)
    desk.run(14)
    assert "solved" in chat.now_shown[100]
    desk.run(120)
    desk.run(4, mass="31 of 128 subnets")
    assert len(chat.sent) == 1 and "came back at" in chat.now_shown[100] and "🔴" in chat.now_shown[100]
    desk.run(30, mass="31 of 128 subnets")                    # a change makes no sound, so this one comes soon
    assert len(chat.sent) == 2 and "still open after 30 min" in chat.sent[1]
    desk.run(2, mass=None)
    desk.run(14)
    assert "with breaks (2 times)" in chat.now_shown[100]
    desk.run(7 * 60)
    desk.run(4, mass="32 of 128 subnets")
    assert len(chat.sent) == 3 and "came back" not in chat.sent[2]                 # later than 6 hours: a new one


def test_what_repairs_itself_in_time_is_only_in_the_log(desk):
    desk.run(8, publish="1 file", behind="34 blocks", publish__check="other file")
    desk.run(2, publish=None, behind=None, publish__check=None)
    for _ in range(30):                                       # the night of 25 Dec: open and good again with every update
        desk.run(2, publish__check="other file")
        desk.run(2, publish__check=None)
    assert desk.chat.sent == []


def test_a_message_that_cannot_be_changed_gets_a_short_one_without_a_sound(desk):
    chat = desk.run(4, audit="reads: SN3 differs")
    chat.lost.add(100)
    desk.run(2, audit=None)
    desk.run(12)
    assert len(chat.sent) == 2 and chat.loud == [True, False] and chat.sent[1].startswith("✅ dtao-live, solved: The daily check found a difference")
    desk.run(60)
    assert len(chat.sent) == 2


def test_nothing_is_lost_while_telegram_is_down(desk):
    desk.chat.down = True
    desk.run(10, audit="reads: SN3 differs")
    assert desk.a.deaf_for() >= 480
    desk.chat.down = False
    desk.run(2, audit="reads: SN3 differs")
    assert len(desk.chat.sent) == 1 and desk.a.deaf_for() == 0
    desk.chat.down = True
    desk.run(2, audit=None)
    desk.run(20)
    desk.chat.down = False
    desk.run(2)
    assert len(desk.chat.sent) == 1 and "solved" in desk.chat.now_shown[100]


def test_two_causes_are_two_messages_and_two_disks_are_one(desk):
    chat = desk.run(4, audit="x", backup="There is no database backup.", disk__database="Only 48 GB free on the disk of the database (limit 50 GB).", disk__backups="Only 9 GB free")
    assert sorted(t.split("\n")[0] for t in chat.sent) == ["🔴 dtao-live: Only 48 GB free on the disk of the database (limit 50 GB)", "🔴 dtao-live: The daily check found a difference",
                                                           "🔴 dtao-live: There is no database backup"]


# ---- subnets without a new score
CUT = "Owner cut lock is missing: a payment of the owner could not be followed yet, the next hourly update does it (Tracing on)"


def test_a_subnet_with_an_old_score_is_told_after_a_quarter_of_an_hour(desk):
    """SN53, 26 Dec 2026"""
    desk.run(60)
    since = desk.now - 60                                      # the time of the held score's block
    desk.a("held:53", CUT, since=since)
    chat = desk.run(12, held__53=CUT)
    assert chat.sent == []
    desk.run(4, held__53=CUT)
    assert chat.loud == [False] and chat.sent[0].split("\n") == [
        "🔴 dtao-live: SN53 shows an old score", "The score of 02:59 UTC is shown. " + CUT + ".", "Price and market cap are live, and so are all other subnets.",
        "The service tries again with every new score, about once a minute.", "Nothing to do now. This message changes when it is over."]
    desk.run(14, held__53=CUT, held__7="it is still being checked whether a wallet belongs to the owner")
    assert "SN7" not in chat.now_shown[100]
    desk.run(4, held__53=CUT, held__7="it is still being checked whether a wallet belongs to the owner", fell__70="another check got worse meanwhile, and Rug risk is missing: x")
    assert len(chat.sent) == 1 and chat.now_shown[100].startswith("🔴 dtao-live: 2 subnets have no new score: SN7, SN53\n• SN53: the score of 02:59 UTC is shown. Owner cut")
    desk.run(2, held__53=None, held__7=None, fell__70=None)
    desk.run(12)
    assert len(chat.sent) == 1 and chat.now_shown[100] == "✅ dtao-live, solved: SN7, SN53 without a new score\nFrom 02:59 to 03:36 UTC, 37 min.\nSN7, SN53: new scores again."
    desk.run(60)
    desk.run(20, held__12="x")                                 # another subnet is another message, not the old one again
    assert len(chat.sent) == 2 and chat.sent[1].startswith("🔴 dtao-live: SN12 shows an old score") and "solved" in chat.now_shown[100]


def test_a_failed_subnet_needs_somebody(desk):
    chat = desk.run(30, held__53=CUT)
    assert len(chat.sent) == 1 and "Nothing to do now" in chat.sent[0]
    desk.run(16, held__53=None)
    chat = desk.run(20, subnet__9="SN9 has no new score. wallet X holds less. 3 repairs were tried.")
    assert len(chat.sent) == 2 and "Open an issue with this message" in chat.sent[1]
    assert "The stored trades and the chain do not agree, and the automatic repairs did not help" in chat.sent[1] and "Detail: SN9 has no new score. wallet X" in chat.sent[1]


def test_an_old_score_is_told_once_without_a_sound_and_then_a_line_in_the_summary(desk):
    """the last score stays with its date for as long as it takes"""
    desk.run(2)
    chat = desk.run(56 * 60, held__53=CUT, held__7=CUT)
    told = [t for t in chat.sent if "summary" not in t]
    assert len(told) == 1 and not any(chat.loud) and "still open" not in "".join(chat.sent)
    days = [t for t in chat.sent if "summary" in t]
    assert len(days) == 2 and all("SN7, SN53: the last score is shown, the oldest is of" in t and "<b>open for" in t or "open for" in t for t in days)
    chat = desk.run(20, held__53=CUT, subnet__9="SN9 has no new score. wallet X holds less. 3 repairs were tried.")
    assert chat.loud[-1], "a subnet that needs somebody still has its sound"


def test_old_scores_behind_a_bigger_incident_are_part_of_it(desk):
    """right after the standstill three subnets still showed the score of the night"""
    old = desk.now
    chat = desk.run(60, nodes__none="own: down")
    desk.a("held:70", CUT, since=old)
    desk.run(2, nodes__none=None, held__70=CUT)
    desk.run(12, held__70=CUT)
    desk.run(2, held__70=None)
    desk.run(30)
    assert len(chat.sent) == 1 and "solved" in chat.now_shown[100]
    desk.start()                                               # and after a start it has the same quarter of an hour
    desk.a("held:70", CUT, since=old)
    desk.run(12, held__70=CUT)
    assert len(chat.sent) == 1
    desk.run(6, held__70=CUT)
    assert len(chat.sent) == 2


def test_every_reason_of_the_code_has_plain_words():
    found = set()
    for name in ("score", "cut", "bundles", "reads", "holders", "locks", "cut_hourly", "cut_live", "class_change", "cycle"):
        for node in ast.walk(ast.parse((HOME / f"{name}.py").read_text())):
            args = node.args if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Missing" else [k.value for k in node.keywords if k.arg == "why_null"] if isinstance(node, ast.Call) else []
            for a in args[:1]:
                parts = [a] if isinstance(a, ast.Constant) else a.values if isinstance(a, ast.JoinedStr) else []
                if text := "X".join(p.value for p in parts if isinstance(p, ast.Constant) and isinstance(p.value, str)):
                    found.add(text)
    bare = {" not read", " X not read", ": ", "Owner flow: "}         # a name goes before these; the ones that occur:
    found |= {"lock_start:X not read", "lock_mode:X not read", "miner deposit of X not read", "holding of X not read", "locks not read", "collateral not read"}
    assert len(found) >= 39 and [t for t in sorted(found - bare) if HW.reason(t) == HW.UNKNOWN] == []
    assert HW.missing(("score",), "cut: paid wallets not measured") == "Owner cut lock is missing: a payment of the owner could not be followed yet, the next hourly update does it"
    assert HW.missing(("score",), "rug: holder list not proven complete: 5 alpha; flow: moves of X not read") == "Rug risk and Owner flow are missing: it is not sure that every large holder is known"
    assert HW.missing(("rug",), "something new") == "Rug risk is missing: " + HW.UNKNOWN and HW.missing(("score",), None) == HW.UNKNOWN
    assert HW.which([View.L30, View.L180]) == " (Tracing on)" and HW.which(list(View)) == "" and HW.which([View.K30]) == " (30 days, Tracing off)"


# ---- the summary
def test_the_summary_of_the_day(desk):
    desk.run(2)                                               # the day of the install: no summary
    desk.run(24 * 60)                                         # the next day, nothing open: none
    assert desk.chat.sent == []
    desk.run(4 * 60, charts="The price charts were not updated for 4 hours.", nodes__switch="node own -> backup")
    desk.run(2, nodes__switch=None)
    desk.a("chain:fee", "The swap fee of 1 subnet(s) is another: SN9 66; we count with 33.")
    desk.a.note("links", "SN14 2 new; SN22 1 ended")
    desk.run(2 * 60, charts="The price charts were not updated for 6 hours.", former__9="SN9 has no Owner cut lock")
    assert len(desk.chat.sent) == 1 and desk.chat.loud == [False] and "tg://" not in desk.chat.html[0]
    assert desk.chat.sent[0].split("\n") == ["🔵 dtao-live: summary of 27 Dec", "The site is live. Nothing here is urgent.",
                                             "• The chain has changed, please open an issue with this line: The swap fee of 1 subnet(s) is another: SN9 66; we count with 33 (open for 56 min)", "• The price charts are not up to date (open for 4 h 56 min)",
                                             "Over by itself since yesterday: Our first node is not used, another one does its work (4 h).", "Linked wallets by the rules: SN14 2 new; SN22 1 ended."]
    desk.run(22 * 60, charts="The price charts were not updated for 9 hours.")
    assert len(desk.chat.sent) == 1                           # one a day
    desk.run(130, charts="The price charts were not updated for 30 hours.")
    assert len(desk.chat.sent) == 2 and "The price charts are not up to date (open for 28 h" in desk.chat.sent[1] and "Linked" not in desk.chat.sent[1] and "<b>open for" in desk.chat.html[1]


def test_the_summary_leaves_out_what_an_incident_left_behind(desk):
    desk.run(24 * 60 + 120)
    desk.run(150, nodes__none="own: down")
    desk.run(2, nodes__none=None, search="SN8 was searched 4.7 hours ago", slow="Subnet pages take 53 minutes")
    n = len(desk.chat.sent)
    desk.run(70, search="SN8", slow="x")
    assert desk.now % 86400 > 7 * HOUR and len(desk.chat.sent) == n


# ---- the texts
def test_every_key_of_the_code_is_in_the_table_and_nothing_else():
    used = set()
    for p in HOME.glob("*.py"):
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.Call) and (getattr(node.func, "attr", getattr(node.func, "id", "")) in ("alerts", "alert", "note", "Fact")) and node.args:
                a = node.args[0]
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    used.add(a.value)
                elif isinstance(a, ast.JoinedStr) and isinstance(a.values[0], ast.Constant):
                    used.add(a.values[0].value.rstrip(":"))
    assert {"mass", "nodes:none", "subnet", "watch:hung", "watch:disk", "links"} <= used
    assert [k for k in used if T.rule(k) is T.DEFAULT] == []
    by_variable = {"audit", "upgrade", "unknown", "hold", "chain", "disk", "disk:database", "disk:backups", "former", "subnets", "held", "fell", "expired", "watch:starting", "watch:stopped", "watch:full", "clean", "tables", "pools:other"}
    assert sorted(k for k in set(T.RULES) - by_variable if not any(u == k or u.startswith(k + ":") for u in used)) == []


def every_loud_message(tag=TAG):
    for k, r in T.RULES.items():
        if r.group == T.SUBNETS:
            for n in (1, 9, 60):
                f = T.subnets_fact([T.Fact(f"{k if k not in ('subnets', 'expired') else 'held'}:{i}", ("<b>x</b> & y" if i % 2 else "z" * 900) + str(i % 6), T0 - i) for i in range(1, n + 1)], T0)
                yield k, T.problem(f, T0, tag)
                yield k, T.problem(f, T0, tag, remind=3 * HOUR)
        elif r.how == T.LOUD:
            key = {"watch:disk": "watch:disk:postgresql", "hold": "hold:operator"}.get(k, k)
            yield k, T.problem(T.Fact(key, "SN1, SN2: <b>x</b> & y", T0), T0 + 60, tag)
            yield k, T.problem(T.Fact(key, "z" * 5000, T0), T0 + 60, tag, remind=3 * HOUR)


def test_every_message_is_good_html_short_and_ready_to_use():
    for k, text in every_loud_message():
        assert len(text) <= T.MAX_TEXT and text.count("\n") <= 12, k
        assert re.sub(r"</?(b|i|code)>|<a href=\"tg://user\?id=\d+\">|</a>", "", text).count("<") == 0, k
        for tag in ("b", "i", "code", "a"):
            assert len(re.findall(f"<{tag}[ >]", text)) == text.count(f"</{tag}>"), k
        assert re.sub(r"&(amp|lt|gt|quot|#x27);", "", text).count("&") == 0 and "{" not in text, k
        assert (text.splitlines()[-1] == TAG.html()) is ("Nothing to do now" not in text or k == "scores") and "None" not in text, k
    assert all("tg://" not in text for _k, text in every_loud_message(T.Tag()))


def test_a_word_from_data_never_becomes_a_command_or_markup():
    text = T.problem(T.Fact("hold:x; rm -rf ~", "<a href='x'>", T0), T0, T.Tag())
    assert "<code>" not in text and "<a " not in text and "&lt;a href=" in text
    assert "<code>docker/dtao.sh service release operator</code>" in T.problem(T.Fact("hold:operator", "", T0), T0, T.Tag())


def test_an_address_never_reaches_the_chat(desk):
    remember("wss://node.example/secret-key-123456")
    desk.run(4, audit="read failed at wss://node.example/secret-key-123456")
    assert "secret-key" not in "".join(desk.chat.html) and "read failed at" in desk.chat.sent[0]


# ---- Telegram
class Wire:
    def __init__(self, monkeypatch, *answers):
        self.asked, self.answers = [], list(answers)
        monkeypatch.setattr("urllib.request.urlopen", self)

    def __call__(self, req, timeout):
        self.asked.append((req.full_url.rsplit("/", 1)[1], json.loads(req.data)))
        code, doc = self.answers.pop(0)
        if code != 200:
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(json.dumps(doc).encode()))
        return io.BytesIO(json.dumps(doc).encode())


def test_what_goes_over_the_wire(monkeypatch):
    ok = (200, {"ok": True, "result": {"message_id": 7}})
    no = lambda words: (400, {"ok": False, "error_code": 400, "description": f"Bad Request: {words}"})  # noqa: E731
    w = Wire(monkeypatch, ok, ok, ok, no("message is not modified"), no("message to edit not found"), no("can't parse entities"), ok, (429, {"ok": False, "description": "Too Many Requests"}))
    t = AL.Telegram("1:t", "-5")
    assert t.send("<b>a</b>", True) == 7 and t.send("a", False, 7) == 7 and t.edit(7, "b") is True and t.edit(7, "b") is True and t.edit(7, "b") is False
    assert [m for m, _b in w.asked] == ["sendMessage"] * 2 + ["editMessageText"] * 3
    assert w.asked[0][1] == {"chat_id": "-5", "link_preview_options": {"is_disabled": True}, "text": "<b>a</b>", "parse_mode": "HTML", "disable_notification": False}
    assert w.asked[1][1]["disable_notification"] and w.asked[1][1]["reply_parameters"] == {"message_id": 7, "allow_sending_without_reply": True}
    assert t.send("<b>a &amp; b", True) == 7 and w.asked[-1][1]["text"] == "a & b" and "parse_mode" not in w.asked[-1][1]
    with pytest.raises(RuntimeError, match="HTTP 429"):
        t.edit(7, "c")


def test_the_settings_are_optional_and_checked(tmp_path):
    base = 'dsn = "host=/x"\n%s\n[[endpoints]]\nname = "own"\n'
    p = tmp_path / "config.toml"
    p.write_text(base % "")
    s = load_in(tmp_path, p)
    assert (s.alert_user_id, s.alert_user_name, s.alert_summary_hour) == (0, "", 7) and T.Tag(s.alert_user_id, s.alert_user_name).html() == ""
    p.write_text(base % 'alert_user_id = 4242\nalert_user_name = "Ann"')
    assert load_in(tmp_path, p).alert_user_id == 4242
    for bad in ('alert_user_id = "4242"', "alert_user_id = -5", "alert_user_id = true", "alert_user_name = 5", "alert_summary_hour = 24"):
        p.write_text(base % bad)
        with pytest.raises(SystemExit, match="STOP"):
            load_in(tmp_path, p)


def test_nothing_to_do_makes_no_sound_until_it_is_still_open_after_three_hours(desk):
    """a sound only when he can do something"""
    chat = desk.run(20, prices="x")
    assert chat.loud == [False] and "Nothing to do now" in chat.sent[0] and "tg://" not in chat.html[0]
    desk.run(181, prices="x")
    assert chat.loud == [False, True] and "still open after 3 h" in chat.sent[1] and "<b>You:</b>" in chat.html[1] and "tg://" in chat.html[1]


def test_old_scores_have_a_sound_from_the_first_message_on(desk):
    """what he cares about most: also when there is nothing to do yet. It is the only rule of that kind"""
    assert [k for k, r in T.RULES.items() if r.sound] == ["scores"]
    chat = desk.run(20, prices="x")
    desk.run(5, prices="x", scores="x")                                            # it joins a silent message: then a second one, with sound
    assert chat.loud == [False, True] and "The scores on the site are old" in chat.sent[1] and "tg://" in chat.html[1] and "Nothing to do now" in chat.sent[1]


@pytest.mark.parametrize("cause", ["events:read", "events:gap", "behind", "mass", "publish:check"])
def test_old_scores_have_their_sound_also_under_the_words_of_their_cause(desk, cause):
    """a silent cause stood above it, and the first sound came after 3 hours and 12 minutes"""
    key = cause.replace(":", "__")
    chat = desk.run(12, **{key: "x"})
    desk.run(5, **{key: "x"}, scores="x")
    assert True in chat.loud and chat.loud.index(True) == len(chat.loud) - 1 and len(chat.loud) <= 2 and "tg://" in chat.html[-1]
    desk.run(60, **{key: "x"}, scores="x")
    assert chat.loud.count(True) == 1, "one sound, and the reminder only after 3 hours"


def test_back_again_with_something_to_do_makes_a_sound(desk):
    chat = desk.run(4, prices="x")
    desk.run(2, prices=None)
    desk.run(14)
    desk.run(12, publish="1 file(s): HTTP 403")
    assert len(chat.sent) == 2 and "docker/dtao.sh service testpublish" in chat.sent[1] and "came back" in chat.now_shown[100] and chat.loud == [False, True]


def test_two_notes_of_the_same_second_are_both_kept():
    memory = Memory()
    a = AL.Alerts(memory, Chat(), lambda: 1000.0)
    for text in ("block 5", "block 6", "block 6"):
        a.note("events:two", text)
    assert [x.text for x in memory.all().values()] == ["block 5; block 6"]
