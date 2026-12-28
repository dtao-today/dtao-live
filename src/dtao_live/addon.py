"""Where an installation of its own kind (another host, a site with designed pages) sets its own words and paths without a copy of this code.

It brings a package `dtao_live_site` beside this one. For a module here that ends with `addon.into(globals())`, the module of the same name there has OVER = {name: value}:
these take the place of the names here. Without that package, as in this repository, nothing changes. Rules, scores and reads can't be changed this way: only the modules in
MAY can. A name that does not exist here stops the program, and so does an add-on without one of the modules in MAY (OVER = {} for nothing): it never does nothing in silence."""
from __future__ import annotations

import importlib
import importlib.util
from typing import Any

SITE = "dtao_live_site"
MAY = ("alert_texts", "first_prices", "migrate", "miner_facts", "preflight", "settings", "watch")          # words, paths and the checks of the host


def into(names: dict[str, Any]) -> None:
    """the last line of a module: what the add-on has for it"""
    short = names["__spec__"].name.rpartition(".")[2]          # not __name__: that is "__main__" when the module is started with python -m
    if short not in MAY:
        raise SystemExit(f"STOP: {short} is no module an add-on may change")
    if importlib.util.find_spec(SITE) is None:
        return
    if importlib.util.find_spec(f"{SITE}.{short}") is None:
        raise SystemExit(f"STOP: the package {SITE} is here, but not whole: {short}.py is missing")
    over = importlib.import_module(f"{SITE}.{short}").OVER
    if unknown := sorted(over.keys() - names.keys()):
        raise SystemExit(f"STOP: {SITE}.{short} changes {unknown}, which this version does not have")
    names.update(over)
