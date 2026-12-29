"""The watcher speaks when the service cannot, once, and is silent when the owner stopped it himself."""
from __future__ import annotations

import json
import os

import pytest

from dtao_live import alerts as AL
from dtao_live import disks, hung
from dtao_live import service as SV
from dtao_live import watch as W
from dtao_live.alert_texts import Tag
from dtao_live.nodes import Stop
from dtao_live.settings import Settings
from dtao_live.tests.chat import Chat, Memory


class Host:
    """systemd, the files of the service and the clock"""

    def __init__(self, folder):
        self.s = Settings(dsn="host=/x", secrets_dir=str(folder), endpoints=(), data_dir=str(folder), watch_dir=str(folder / "watch"), telegram_token_file="t", telegram_chat="5")
        (folder / "watch").mkdir()
        (folder / disks.MARK).write_text("")
        self.folder, self.now, self.chat, self.state, self.restarts, self.alive = folder, 1_800_000_000.0, Chat(), "active", 0, True
        self.sent, self.entered = self.chat.sent, self.now - 86_400

    def run(self, minutes, restarts_a_look=0):
        for _ in range(minutes // 2):
            self.now += 120
            self.restarts += restarts_a_look
            if self.alive:
                self.beat()
            unit = {"ActiveState": self.state, "NRestarts": str(self.restarts), "ActiveEnterTimestampMonotonic": str(int((self.entered - 1_700_000_000) * 1e6))}
            W.look(self.s, unit, AL.Teller(self.chat, Tag(7, "Ann"), lambda: self.now), self.now, self.now - 1_700_000_000)          # every look is a new process
            os.utime(self.folder / "watch" / W.MEMORY, (self.now, self.now))
        return self.sent

    def beat(self):
        W.beat(str(self.folder))
        os.utime(self.folder / W.HEARTBEAT, (self.now, self.now))

    def solved(self, title):
        return len(self.sent) == 1 and self.chat.now_shown[100].startswith(f"✅ dtao-live, solved: {title}")

    def restarts_itself(self):
        """hung.py: ten minutes without a sign of life, then the program ends itself, and systemd starts it"""
        (self.folder / hung.FILE).write_text(json.dumps([*hung.past(self.folder), (self.now, "the main loop", "service.py:1 loop")]))
        self.now += 60
        self.entered, self.restarts, self.alive = self.now, self.restarts + 1, True


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def test_a_healthy_service_a_single_restart_and_a_stop_by_hand_are_quiet(host):
    host.run(60)
    host.restarts += 1
    host.run(60)
    host.state, host.alive = "inactive", False
    assert host.run(600) == []


def test_a_final_stop_is_told_at_once_with_its_reason(host):
    host.run(10)
    W.leave_reason(str(host.folder), "finalized block 5 differs between nodes at wss://node.example/secret-key")
    host.state, host.alive = "failed", False
    host.run(2)
    assert len(host.sent) == 1 and "The service has stopped" in host.sent[0] and "Detail: finalized block 5 differs" in host.sent[0] and "secret-key" not in host.sent[0]
    assert "\nsystemctl start dtao-live\nAnn" in host.sent[0]
    host.run(170)
    assert len(host.sent) == 1
    host.run(20)
    assert len(host.sent) == 2 and "still open after 3 h" in host.sent[1]
    host.state, host.alive = "active", True
    host.run(8)
    assert "solved" not in host.chat.now_shown[100]
    host.run(10)
    assert len(host.sent) == 2 and "solved: The service has stopped" in host.chat.now_shown[100]


def test_a_stop_before_a_disk_is_full_says_so(host):
    host.run(10)
    W.leave_reason(str(host.folder), "only 41 GB free on the disk of the database: stopped before it is full")
    host.state, host.alive = "failed", False
    host.run(2)
    assert "because a disk is nearly full" in host.sent[0] and "Free some space, then:" in host.sent[0]


@pytest.mark.parametrize("state", ["activating", "active"])
def test_a_crash_loop_is_told_after_five_minutes_whatever_the_moment_shows(host, state):
    """the database is gone: the service dies in build(), every minute, and never reaches its own alerts"""
    host.run(10)
    host.state = state
    host.run(4, restarts_a_look=1)
    assert host.sent == []
    host.run(8, restarts_a_look=1)
    assert len(host.sent) == 1 and "does not stay up" in host.sent[0] and "docker/dtao.sh check" in host.sent[0]
    host.state = "active"
    host.run(40)
    assert host.solved("The service does not stay up")


@pytest.mark.parametrize("state", ["inactive", "active", "failed", "activating"])
def test_a_disk_that_is_not_mounted_is_told_whatever_systemd_says(host, state):
    """without its disk systemd does not even try: the unit is "inactive", as after a stop by hand"""
    host.run(10)
    (host.folder / disks.MARK).unlink()
    host.state, host.alive = state, False
    host.run(4)
    assert len(host.sent) == 1 and "The disk of the database is not mounted" in host.sent[0] and "\nmount -a && systemctl start postgresql dtao-live\n" in host.sent[0]
    assert str(host.folder.resolve()) in host.sent[0]
    (host.folder / disks.MARK).write_text("")
    host.state, host.alive = "active", True
    host.run(14)
    assert host.solved("The disk of the database is not mounted")


def test_the_watcher_remembers_in_its_own_folder(host):
    host.run(4)
    assert (host.folder / "watch" / W.MEMORY).exists() and not (host.folder / W.MEMORY).exists()


def test_a_service_that_hangs_is_told(host):
    host.run(10)
    host.alive = False
    host.run(14)
    assert host.sent == []
    host.run(4)
    assert len(host.sent) == 1 and "The service stands still" in host.sent[0] and "\ndocker/dtao.sh restart\n" in host.sent[0]


def test_a_service_that_restarted_itself_is_one_message_without_anything_to_do(host):
    """from standing still to solved, with the wake of it (old scores, catching up) in the same message"""
    host.run(10)
    host.alive = False
    host.run(10)
    host.restarts_itself()
    (host.folder / AL.SITE_FILE).write_text('["behind"]')
    host.run(2)
    assert len(host.sent) == 1 and "stood still and has restarted itself" in host.sent[0] and "Nothing to do now" in host.sent[0] and "You:" not in host.sent[0]
    host.run(30)
    assert len(host.sent) == 1 and "solved" not in host.chat.now_shown[100]           # it runs, but the numbers are still old
    (host.folder / AL.SITE_FILE).write_text("[]")
    host.run(14)
    assert host.solved("The service stood still and has restarted itself")
    host.run(24 * 60)
    assert len(host.sent) == 1                                                        # an old restart is told once
    host.alive = False
    host.run(10)
    host.restarts_itself()
    host.run(2)
    assert len(host.sent) == 2


def test_after_the_last_restart_of_the_day_he_has_to_help(host):
    host.run(10)
    host.alive = False
    host.run(10)
    host.restarts_itself()
    host.run(2)
    host.alive = False                                                                # and it hangs again, and does not help itself
    host.run(20)
    assert len(host.sent) == 2 and "docker/dtao.sh restart" in host.sent[1] and host.chat.loud == [False, True]


def test_restarts_from_before_the_watcher_knew_them_are_no_news(host):
    (host.folder / hung.FILE).write_text(json.dumps([[host.now - 5000, "the main loop", "x"]]))
    assert host.run(20) == []


def test_a_long_start_is_not_a_case_for_a_restart(host):
    host.run(10)
    host.entered = host.now + 60
    host.now += 60
    host.beat()                                                                       # its first sign of life, then it reads old days
    host.alive = False
    host.run(28)
    assert host.sent == []
    host.run(6)
    assert len(host.sent) == 1 and "needs long to start" in host.sent[0] and "systemctl" not in host.sent[0]
    host.run(100)
    assert len(host.sent) == 2 and "docker/dtao.sh restart" in host.sent[1]


def test_a_message_that_was_not_delivered_is_tried_again(host):
    host.run(4)
    host.state, host.chat.down = "failed", True
    host.run(6)
    host.chat.down = False
    host.run(4)
    assert len(host.sent) == 1 and "still open" not in host.sent[0]


def test_while_the_watcher_speaks_the_service_does_not_say_the_same(host):
    chat, memory = Chat(), Memory()
    a = AL.Alerts(memory, chat, lambda: host.now, data_dir=str(host.folder), watch_file=str(host.folder / "watch" / W.MEMORY))
    host.run(10)
    host.alive = False
    host.run(10)
    host.restarts_itself()
    host.run(2)
    a("behind", "1,112 blocks")
    assert json.loads((host.folder / AL.SITE_FILE).read_text()) == ["behind"]
    for _ in range(15):
        host.run(2)
        a("prices", "No new prices")
        a("audit", "another matter")
    assert len(chat.sent) == 1 and "The daily check found" in chat.sent[0]             # only what has another cause
    assert "solved" not in host.chat.now_shown[100]
    os.utime(host.folder / "watch" / W.MEMORY, (host.now - 3000, host.now - 3000))     # the watcher itself is gone
    a("prices", "No new prices")
    assert len(chat.sent) == 2


def test_the_last_words_of_the_service(tmp_path, monkeypatch):
    s = Settings(dsn="host=/x", secrets_dir=str(tmp_path), endpoints=(), data_dir=str(tmp_path))

    def no_database(_s, **_k):
        raise ConnectionError("connection to server on socket failed: wss://a.example/secret-key")
    monkeypatch.setattr(SV, "build", no_database)
    with pytest.raises(ConnectionError):
        SV.cmd_run(s)
    assert (tmp_path / W.LAST_ERROR).read_text() == "ConnectionError: connection to server on socket failed: wss://<hidden>"

    def fork(_s, **_k):
        raise Stop("only 3 GB free")
    monkeypatch.setattr(SV, "build", fork)
    assert SV.cmd_run(s) == 3 and (tmp_path / W.LAST_ERROR).read_text() == "only 3 GB free"


def test_telegrams_refusals_say_what_to_do():
    assert "token is wrong" in AL.undelivered_text("Telegram: HTTP 401") and "chat id is wrong" in AL.undelivered_text("Telegram: HTTP 400")
    assert "press Start" in AL.undelivered_text("Telegram: HTTP 403") and AL.undelivered_text("Telegram: URLError") == "Telegram: URLError"


def test_a_stop_by_hand_is_not_solved(host):
    host.run(10)
    host.state = "failed"
    host.run(4)
    assert len(host.sent) == 1
    host.state, host.alive = "inactive", False                    # stopped for the repair
    host.run(200)
    assert len(host.sent) == 1 and host.chat.edits == []
    host.state, host.alive = "active", True
    host.run(14)
    assert host.solved("The service has stopped")


def test_an_old_reason_is_not_told_again(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS
    s = Settings(dsn="host=/x", secrets_dir=str(tmp_path), endpoints=(), data_dir=str(tmp_path))
    W.leave_reason(str(tmp_path), "an old story")
    beats = []
    monkeypatch.setattr(W, "beat", lambda d: beats.append((d, (tmp_path / W.LAST_ERROR).exists())))
    monkeypatch.setattr(SV, "build", lambda _s, **_k: NS(run=lambda: None))
    assert SV.cmd_run(s) == 0 and beats[0] == (str(tmp_path), True)              # life before the database is asked for anything
    assert not (tmp_path / W.LAST_ERROR).exists()
    W.clear_reason(str(tmp_path))                                                # nothing there: fine
