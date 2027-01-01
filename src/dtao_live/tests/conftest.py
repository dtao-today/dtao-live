"""The facts of the chain that bootstrap.py collects, as small made-up lists, so that the tests need no bootstrap.

No test may touch the real folders of a machine on which the service runs. Every test that loads settings names a folder of its own. Python tells us each file and
folder that is opened (audit hook); one below these paths is refused and the test fails, also when the code under test swallows the error."""
from __future__ import annotations

import atexit
import gzip
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

A, B = "5CiPPseXPECbkjWCa6MnjNokrgYjMqmKndv2rSnekmSK2DjL", "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy"
if "DTAO_FACTS" not in os.environ:
    folder = Path(tempfile.mkdtemp(prefix="dtao-facts-"))
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    os.environ["DTAO_FACTS"] = str(folder)
    (folder / "known_wallets.json").write_text(json.dumps({"exchanges": [], "hubs": [], "mined": {"900": [A]}, "owner_changes": [[5_000_000, 900, A, B]]}))
    (folder / "miner_facts.json.gz").write_bytes(gzip.compress(json.dumps(
        {"from_block": 4_880_000, "to_block": 5_000_000, "subnets": {"900": {"reg_block": 1, "registered": {A: 4_990_000}, "big": [A]}}}).encode()))
    price = {str(n): 214_748_365 for n in range(1, 144)}                       # 0.05 TAO for every subnet on every day
    (folder / "slow_prices.json.gz").write_bytes(gzip.compress(json.dumps({str(b): price for b in range(4_924_800, 9_800_000, 7_200)}).encode(), 1))

from dtao_live.tests import key_check

OURS = ("/data/work/", "/data/out/", "/data/status/", "/config/", "/var/lib/", "/var/backups/", "/run/postgresql/", "/var/run/postgresql/")
OPENS = {"open", "os.listdir", "os.scandir", "os.mkdir", "os.rename", "os.remove", "os.rmdir", "os.chmod", "os.link", "os.symlink", "os.truncate", "shutil.rmtree"}
HERE = str(Path(__file__).resolve().parents[3]) + "/"             # the code itself may lie there
seen: list[str] = []


def _watch(event: str, args: tuple) -> None:
    if event not in OPENS:
        return
    for a in args[:2]:
        try:
            p = os.path.abspath(os.fsdecode(a)) if isinstance(a, (str, bytes, os.PathLike)) else ""
        except (TypeError, ValueError):
            continue
        if f"{p}/".startswith(OURS) and not p.startswith(HERE):
            seen.append(p)
            raise PermissionError(13, "a test may not touch the folders of the service", p)


sys.addaudithook(_watch)
key_check.watch()


@pytest.fixture(autouse=True)
def own_folders_only():
    seen.clear()
    yield
    assert not seen, f"this test touches the service: {sorted(set(seen))}"


@pytest.fixture(autouse=True)
def keys_of_the_real_chain():
    key_check.wrong.clear()
    yield
    assert not key_check.wrong, f"the chain has no such key: {key_check.wrong[:3]}"


SHORT = {"test_cut", "test_cut_hourly", "test_class_change", "test_outage", "test_at_once", "test_cut_epochs", "test_cut_live", "test_day_ship", "test_swapped_keys", "test_value_diff"}


@pytest.fixture(autouse=True)
def no_days_to_lock(request):
    """The small chains of these files are a few days old: too young for the 30 days to lock (rules 8.1, test_cut_match.py), they would all read "nothing due yet". Here every day is due at once, so the value is
    the locked share of what these days kept, and the tests see whether days, locks and links reach it"""
    with pytest.MonkeyPatch.context() as patch:                               # one of its own: a test may undo its own changes in the middle
        if request.module.__name__.rsplit(".", 1)[-1] in SHORT:
            from dtao_live.rule_code import RULES
            patch.setattr(RULES, "DAYS_TO_LOCK", 0)
        yield
