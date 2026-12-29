"""docker/dtao.sh with a stand-in for Docker: it adopts and deletes nothing of others, and the service runs again whatever happens in between"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FAKE = r"""#!/usr/bin/env bash
# keeps its state in $FAKE: calls, running, volumes, containers (the working dir of each), device
echo "$*" >> "$FAKE/calls"
[ ! -f "$FAKE/lost" ] || [ "$1" != "$(cat "$FAKE/lost")" ] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
case "$1" in
  ps) case "$*" in *oneoff*) cat "$FAKE/oneoff" 2>/dev/null ;; *) cat "$FAKE/containers" 2>/dev/null ;; esac ;;
  info) echo "[name=seccomp${ROOTLESS:+ name=rootless}]" ;;
  stop) rm -f "$FAKE/oneoff" ;;
  volume) case "$2" in rm) rm -f "$FAKE/volumes" "$FAKE/device" ;; ls) cat "$FAKE/volumes" 2>/dev/null ;; inspect) [ -f "$FAKE/device" ] || exit 1; cat "$FAKE/device" ;; esac ;;
  run) for a in "$@"; do case "$a" in *:/x) at="${a%:/x}" ;; /x/*) rm -rf "$at${a#/x}" ;; esac; done ;;
  compose)
    case "$*" in
      *" run "*make_config*) cat > /dev/null; echo made ;;
      *" once --deep "*) [ ! -f "$FAKE/tries" ] || { n=$(cat "$FAKE/tries"); [ "$n" = 0 ] || { echo $((n - 1)) > "$FAKE/tries"; exit 1; }; } ;;
      *" run "*) if [ -f "$FAKE/slow" ]; then sleep 30; fi; [ ! -f "$FAKE/fail" ] || exit "$(cat "$FAKE/fail")" ;;
      *" ps -q app") [ ! -f "$FAKE/running" ] || echo 1 ;;
      *" stop app") rm -f "$FAKE/running" ;;
      *" up -d --wait db") mkdir -p "$DTAO_DATA_DIR/db/base"; [ ! -f "$FAKE/nodb" ] || { echo half made; exit 1; }
        echo "$PWD" > "$FAKE/containers"; echo "${COMPOSE_PROJECT_NAME}_db" > "$FAKE/volumes"; [ -f "$FAKE/device" ] || echo "${DTAO_DATA_DIR:+$DTAO_DATA_DIR/db}" > "$FAKE/device" ;;
      *" up -d") touch "$FAKE/running" ;;
      *" down "*) rm -f "$FAKE/running" "$FAKE/volumes" "$FAKE/containers" "$FAKE/device" ;;
    esac ;;
esac
exit 0
"""


class Machine:
    def __init__(self, folder: Path):
        self.state, self.home, self.data = folder / "state", folder / "repo", folder / "big" / "dtao"
        for d in (self.state, self.home / "docker", folder / "bin", folder / "big"):
            d.mkdir(parents=True)
        for f in ("docker/dtao.sh", "docker/init-db.sh", "docker/pg_hba.conf", "src/dtao_live/deploy/roles.sql", "compose.yaml", ".env.example"):
            (self.home / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / f, self.home / f)
            (self.home / f).chmod(0o600)                                       # as a clone with umask 077 makes them
        (folder / "bin/docker").write_text(FAKE)
        (folder / "bin/docker").chmod(0o755)
        self.env = {"PATH": f"{folder / 'bin'}:/usr/bin:/bin", "FAKE": str(self.state)}
        self.set(DTAO_DATA_DIR=self.data)

    def set(self, **env):
        (self.home / ".env").write_text("".join(f"{k}={v}\n" for k, v in env.items()))

    def begin(self, *words):
        return subprocess.Popen(["bash", "docker/dtao.sh", *words], cwd=self.home, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)

    def run(self, *words):
        p = self.begin(*words)
        return p.communicate(timeout=30)[0], p.returncode

    def calls(self):
        return (self.state / "calls").read_text() if (self.state / "calls").exists() else ""

    def has(self, name):
        return (self.state / name).exists()


@pytest.fixture
def m(tmp_path):
    return Machine(tmp_path)


def test_a_start_and_a_remove_leave_nothing_but_the_settings(m):
    out, code = m.run("start")
    assert code == 0 and "RUNNING" in out and m.has("running") and (m.data / "db").is_dir()
    assert oct((m.home / "config/config.toml").stat().st_mode)[-3:] == "640" and oct((m.home / "config").stat().st_mode)[-3:] == "750"
    out, code = m.run("remove", "yes")
    assert code == 0 and os.listdir(m.data) == [] and not m.has("volumes") and (m.home / "config/config.toml").exists()
    assert m.run("start")[1] == 0                                              # and once more from the beginning


@pytest.mark.parametrize("name", ["db", "data", "letter.txt"])
def test_a_folder_with_something_in_it_is_neither_taken_nor_deleted(m, name):
    (m.data / name).mkdir(parents=True)
    (m.data / name / "mine").write_text("x")
    for words in (("start",), ("remove", "yes")):
        out, _code = m.run(*words)
        assert (m.data / name / "mine").exists() and ("not empty and not ours" in out or "LEFT" in out), out
    assert not m.has("volumes")


def test_a_setting_changed_after_the_start_moves_and_deletes_nothing_else(m, tmp_path):
    m.run("start")
    other = tmp_path / "other"
    (other / "db").mkdir(parents=True)
    (other / "db/mine").write_text("x")
    m.set(DTAO_DATA_DIR=other)
    out, code = m.run("start")
    assert code == 2 and f"is in {m.data}/db" in out and (other / "db/mine").exists()
    m.set()                                                                    # no setting at all
    assert "Put DTAO_DATA_DIR back" in m.run("check")[0]
    m.set(DTAO_DATA_DIR=other)
    assert m.run("remove", "yes")[1] == 0 and (other / "db/mine").exists() and os.listdir(m.data) == []           # the data is deleted where it is


def test_the_data_of_a_second_installation_is_not_taken(m, tmp_path):
    m.run("start")
    (tmp_path / "two").mkdir()
    two = Machine(tmp_path / "two")
    two.set(DTAO_PROJECT="two", DTAO_DATA_DIR=m.data)
    out, code = two.run("start")
    assert code == 2 and "another installation" in out
    two.run("remove", "yes")
    assert (m.data / "db").is_dir()


@pytest.mark.parametrize("words", [("start",), ("remove", "yes"), ("stop",), ("facts",)])
def test_a_project_of_another_folder_is_not_touched(m, words):
    (m.state / "containers").write_text("/somebody/else\n")
    out, code = m.run(*words)
    assert code == 2 and "/somebody/else" in out and "compose -f" not in m.calls()
    (m.state / "containers").unlink()
    (m.state / "volumes").write_text("dtao-live_db\n")                        # its containers are gone, its data is not
    out, code = m.run(*words)
    assert code == 2 and "did not make" in out and "compose -f" not in m.calls()


def test_a_new_name_is_refused_while_the_old_one_has_data(m):
    m.run("start")
    m.set(DTAO_PROJECT="new", DTAO_DATA_DIR=m.data)
    out, code = m.run("start")
    assert code == 2 and "is the project dtao-live" in out


@pytest.mark.parametrize("words", [("facts",), ("recompute", "51"), ("report",)])
def test_the_service_runs_again_after_a_failure(m, words):
    m.run("start")
    (m.state / "fail").write_text("3")
    assert m.run(*words)[1] == 3 and m.has("running")
    m.run("stop")
    (m.state / "running").unlink(missing_ok=True)
    assert m.run(*words)[1] == 3 and not m.has("running")                      # somebody stopped it: it stays so


def test_the_service_runs_again_after_ctrl_c(m):
    m.run("start")
    (m.state / "slow").write_text("")
    p = m.begin("report")
    for _ in range(100):
        if not m.has("running"):
            break
        time.sleep(0.1)
    time.sleep(0.5)
    os.killpg(p.pid, signal.SIGINT)
    p.communicate(timeout=20)
    assert p.returncode == 130 and m.has("running")


@pytest.mark.parametrize("words", [("start",), ("check",), ("remove", "yes")])
def test_a_disk_that_is_not_mounted_is_not_a_new_folder(m, words):
    m.run("start")
    m.data.rename(m.data.with_name("away"))
    m.data.mkdir()
    out, code = m.run(*words)
    assert code == 2 and "Is the disk mounted?" in out and os.listdir(m.data) == [] and m.has("volumes")
    m.data.rmdir()
    assert "Is the disk mounted?" in m.run(*words)[0] and not m.data.exists()
    m.data.with_name("away").rename(m.data)
    assert m.run(*words)[1] == 0


def deletions(m):
    return [x for x in m.calls().splitlines() if x.startswith(("run ", "volume rm", "image rm")) or " down " in x or " rm " in x]


def test_the_first_scores_are_tried_again_until_the_nodes_answer(m, tmp_path):
    (tmp_path / "bin/sleep").write_text("#!/bin/sh\necho \"$@\" >> \"$FAKE/slept\"\n")
    (tmp_path / "bin/sleep").chmod(0o755)
    (m.state / "tries").write_text("2")
    said, code = m.run("start")
    assert code == 0 and said.count("again in 5 minutes") == 2 and (m.state / "slept").read_text().split().count("300") == 2
    assert m.calls().count("once --deep") == 3 and m.has("running") and "RUNNING" in said


def test_a_database_that_does_not_start_is_told_and_never_deleted(m):
    (m.state / "nodb").write_text("")
    for _ in range(2):
        out, code = m.run("start")
        assert code == 2 and "docker/dtao.sh remove, then start" in out and (m.data / "db/base").is_dir()
    assert deletions(m) == []
    (m.state / "nodb").unlink()
    assert m.run("remove", "yes")[1] == 0 and m.run("start")[1] == 0


@pytest.mark.parametrize("folder", [True, False])
@pytest.mark.parametrize("lost", ["volume", "ps", "compose", "info"])
def test_a_docker_that_does_not_answer_deletes_nothing(m, lost, folder):
    if not folder:
        m.set()
    m.run("start")
    (m.state / "lost").write_text(lost)
    for words in (("check",), ("start",), ("facts",), ("plan",), ("report",)):
        assert m.run(*words)[1] != 0
    assert deletions(m) == [] and m.has("volumes") and (m.home / ".installation").exists()
    m.run("remove", "yes")
    if lost != "info":                                                         # remove does not ask that
        assert m.has("volumes") and (m.home / ".installation").exists() and (not folder or (m.data / "db/base").is_dir())


@pytest.mark.parametrize("words", [("report",), ("recompute", "51"), ("facts",), ("start",), ("remove", "yes")])
def test_a_second_command_does_not_end_the_first(m, words):
    (m.state / "slow").write_text("")
    first = m.begin("start")
    for _ in range(100):
        if "bootstrap run" in m.calls():
            break
        time.sleep(0.1)
    (m.state / "oneoff").write_text("abc\n")
    out, code = m.run(*words)
    assert code == 2 and "still working" in out and m.has("oneoff") and first.poll() is None and deletions(m) == []
    os.killpg(first.pid, signal.SIGINT)
    first.communicate(timeout=20)


def test_the_files_the_containers_read_are_readable(m):
    m.run("start")
    assert all((m.home / f).stat().st_mode & 0o444 == 0o444 for f in ("docker/init-db.sh", "docker/pg_hba.conf", "src/dtao_live/deploy/roles.sql")) and (m.home / "docker/init-db.sh").stat().st_mode & 0o111 == 0o111


def test_without_docker_or_its_compose_plugin_it_says_what_is_needed(m):
    fake = Path(shutil.which("docker", path=m.env["PATH"]) or "")
    whole = fake.read_text()
    fake.write_text('#!/usr/bin/env bash\n[ "$1" != compose ] || { echo "docker: \'compose\' is not a docker command." >&2; exit 1; }\n')
    out, code = m.run("start")
    assert code == 2 and "Docker with its compose plugin is needed (docker is here, the plugin is not)" in out and not m.data.exists()
    fake.unlink()
    if shutil.which("docker", path=m.env["PATH"]) is None:
        out, code = m.run("status")
        assert code == 2 and "(there is no docker here)" in out and "INSTALL.md, Without containers" in out and "command not found" not in out
    fake.write_text(whole)
    fake.chmod(0o755)
    assert m.run("start")[1] == 0


def test_rootless_docker_is_refused(m):
    m.env["ROOTLESS"] = "1"
    out, code = m.run("start")
    assert code == 2 and "not supported" in out and not m.data.exists()


def test_a_step_that_did_not_end_is_stopped_before_the_service_starts(m):
    m.run("start")
    (m.state / "oneoff").write_text("abc\n")
    (m.state / "fail").write_text("3")
    assert m.run("facts")[1] == 3 and m.has("running") and not m.has("oneoff")
    last = m.calls().splitlines()
    assert last.index("stop -t 30 abc") == len(last) - 2


@pytest.mark.parametrize("words", [("recompute",), ("recompute", "x1"), ("nonsense",)])
def test_a_wrong_command_stops_nothing(m, words):
    m.run("start")
    before = m.calls()
    assert m.run(*words)[1] in (1, 2) and m.calls() == before and m.has("running")


def test_a_short_test_is_asked_for_by_name_only(m):
    assert m.run("start")[1] == 0 and "--short" not in m.calls()
    m.set(DTAO_DATA_DIR=m.data, DTAO_SHORT_DAYS=15)
    assert m.run("start", "--short")[1] == 0 and "dtao_live.bootstrap run --short 15 --config" in m.calls()
    assert m.run("plan", "--short")[1] == 0 and "dtao_live.bootstrap plan --short 15 --config" in m.calls()
    before = m.calls()
    for words in (("start", "--shrot"), ("start", "short"), ("stop", "--short"), ("report", "--short")):
        out, code = m.run(*words)
        assert code == 2 and "takes no" in out and m.calls() == before
