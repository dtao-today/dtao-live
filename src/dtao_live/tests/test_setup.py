"""the files for containers: the config made from the environment, and the names the files share"""
from __future__ import annotations

import importlib.util
import os
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

from types import SimpleNamespace

from dtao_live import addon, alert_texts, settings

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def make():
    spec = importlib.util.spec_from_file_location("make_config", ROOT / "docker/make_config.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return lambda **env: mod.text(env, mod.EXAMPLE.read_text())


TEMPLATE = (ROOT / "src/dtao_live/deploy/config.example.toml").read_text()


def load(tmp_path, text):
    """the settings of this text, with the folders of the test in the place of /data"""
    (tmp_path / "c.toml").write_text(text.replace('"/data/', f'"{tmp_path}/'))
    return settings.load(tmp_path / "c.toml")


def test_the_two_example_files_name_the_same_nodes_and_settings(make, tmp_path):
    env = script("make_config").settings((ROOT / ".env.example").read_text())
    a, b = load(tmp_path, make(**env)), load(tmp_path, TEMPLATE)
    assert a == b and a.calls_s == 5 and a.publish_mode == "dry" and [(e["name"], e.get("keep_blocks", 0)) for e in a.endpoints] == [("own", 250), ("archive", 0)]
    assert [e["name"] for e in load(tmp_path, make()).endpoints] == ["archive"], "without a node for the present the archive node does it"


def test_the_nodes_of_the_environment(make, tmp_path):
    s = load(tmp_path, make(DTAO_OWN_NODE="ws://10.0.0.1:9944", DTAO_OWN_NODE_KEEPS="7000", DTAO_ARCHIVE_NODE="wss://a.example/key", DTAO_SECOND_NODE="wss://b.example", DTAO_CALLS_PER_SECOND="0"))
    assert [(e["name"], e.get("keep_blocks", 0), e.get("external", False)) for e in s.endpoints] == [("own", 7000, False), ("archive", 0, True), ("second", 0, True)] and s.calls_s == 0
    with pytest.raises(SystemExit, match="must begin with"):
        make(DTAO_OWN_NODE="10.0.0.1")


def test_an_address_with_a_key_is_read_as_a_shell_reads_it():
    got = script("make_config").settings("# x=1\nDTAO_ARCHIVE_NODE='wss://a.example/ws?key=a&b=$c'\nDTAO_OWN_NODE=\n\nDTAO_PORT=8080\n")
    assert got == {"DTAO_ARCHIVE_NODE": "wss://a.example/ws?key=a&b=$c", "DTAO_OWN_NODE": "", "DTAO_PORT": "8080"}


def test_every_setting_of_the_environment_file_is_used():
    used = "".join((ROOT / f).read_text() for f in ("compose.yaml", "docker/dtao.sh", "docker/make_config.py", "docker/compose.disk.yaml", "docker/compose.data.yaml", "docker/compose.host.yaml"))
    names = [x.split("=")[0] for x in (ROOT / ".env.example").read_text().splitlines() if x.startswith("DTAO_")]
    assert len(names) > 12 and [n for n in names if n not in used] == []


def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"docker/{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_service_that_needs_a_person_is_not_started_again(capfd):
    over, run = threading.Event(), script("run_service")
    was = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        assert run.main([sys.executable, "-c", "raise SystemExit(5)"], over) == 5
        t = threading.Timer(1.5, lambda: os.kill(os.getpid(), signal.SIGTERM))             # docker stop
        t.start()
        t0 = time.monotonic()
        assert run.main([sys.executable, "-c", "raise SystemExit(3)"], over) == 0 and time.monotonic() - t0 >= 1
        assert "needs" not in capfd.readouterr().out.split("STOPPED")[0]
        over.clear()
        threading.Timer(1, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()
        assert run.main([sys.executable, "-c", "import time; time.sleep(60)"], over) == 128 + signal.SIGTERM
    finally:
        signal.signal(signal.SIGTERM, was[0])
        signal.signal(signal.SIGINT, was[1])


def test_every_command_a_message_names_exists():
    words = (ROOT / "docker/dtao.sh").read_text()
    commands = (ROOT / "src/dtao_live/service.py").read_text().split('choices=("')[1].split(")")[0]
    named = [r.run.split() for r in alert_texts.RULES.values() if r.run.startswith("docker/")]
    assert len(named) >= 5
    for w in named:
        assert f"\n  {w[1]})" in words and (w[1] != "service" or f'"{w[2]}"' in '"' + commands), w


def test_config_template_loads_and_names_only_known_secret_files(tmp_path):
    s = load(tmp_path, TEMPLATE)
    names = {s.blob_token_file, s.telegram_token_file, s.usd_key_file, *(e["url_file"] for e in s.endpoints if "url_file" in e), "deadman_url"}
    assert names == {"", "coingecko_key", "deadman_url"}                          # nothing is switched on that needs a key
    assert not s.publish_prices and not s.publish_scores and s.publish_mode == "dry"


# ---------------------------------------------------------------- an add-on for another kind of host (addon.py)
@pytest.fixture
def site(tmp_path, monkeypatch):
    """a package dtao_live_site with these modules"""
    def make(**modules):
        folder = tmp_path / addon.SITE
        folder.mkdir()
        (folder / "__init__.py").write_text("")
        for n, text in modules.items():
            (folder / f"{n}.py").write_text(text)
        monkeypatch.syspath_prepend(str(tmp_path))
        for n in [x for x in sys.modules if x.split(".")[0] == addon.SITE]:
            monkeypatch.delitem(sys.modules, n)
    yield make
    for n in [x for x in sys.modules if x.split(".")[0] == addon.SITE]:
        del sys.modules[n]


def names(module="watch", **more):
    return {"__spec__": SimpleNamespace(name=f"dtao_live.{module}"), "__name__": "__main__", **more}


def test_without_an_add_on_nothing_changes_and_with_one_only_what_it_names(site):
    mine = names(database=1, other=2)
    addon.into(mine)
    assert (mine["database"], mine["other"]) == (1, 2)
    site(watch="OVER = {'database': 5}")
    addon.into(mine)
    assert (mine["database"], mine["other"]) == (5, 2)
    with pytest.raises(SystemExit, match="not whole: settings.py is missing"):   # half an add-on would leave the folders of another kind of host
        addon.into(names("settings", DEFAULTS=1))


def test_an_add_on_cannot_change_scores_and_never_does_nothing_in_silence(site):
    site(watch="OVER = {'gone': 1}", score="OVER = {'rug_pct': 1}")
    with pytest.raises(SystemExit, match="gone"):
        addon.into(names(database=1))
    with pytest.raises(SystemExit, match="no module an add-on may change"):
        addon.into(names("score", rug_pct=1))


def test_the_modules_an_add_on_may_change_are_those_that_ask_it():
    pack = ROOT / "src/dtao_live"
    assert sorted(p.stem for p in pack.rglob("*.py") if "tests" not in p.parts and "\naddon.into(globals())\n" in p.read_text()) == sorted(addon.MAY)
    assert not any("addon" in (pack / f"{n}.py").read_text() for n in ("score", "cut", "detect", "signs", "detect_signs", "cut_days", "reads", "model", "holders"))
