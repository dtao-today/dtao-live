"""config.toml from config.example.toml and the settings file .env, which comes in on stdin: the nodes and how fast they are asked. Prints it. An address can have a key in it: so it
is in no environment of a container, where `docker inspect` would show it."""
from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parents[1] / "src/dtao_live/deploy/config.example.toml"


def block(name: str, url: str, keep: int, external: bool) -> str:
    if not url.startswith(("ws://", "wss://")):
        raise SystemExit(f"STOP: {name}: the address must begin with ws:// or wss://")
    return f"[[endpoints]]\nname = {json.dumps(name)}\nurl = {json.dumps(url)}\n" + (f"keep_blocks = {keep}\n" if keep else "") + ("external = true\n" if external else "")


def settings(lines: str) -> dict[str, str]:
    """NAME=value, the value as a shell reads it"""
    return {k: "".join(shlex.split(v)) for k, v in (x.split("=", 1) for x in lines.splitlines() if "=" in x and not x.lstrip().startswith("#"))}


def text(env: dict[str, str], example: str) -> str:
    head = example.split("\n# ---- chain nodes")[0]
    calls = float(env.get("DTAO_CALLS_PER_SECOND") or 5)
    head = "\n".join(f"calls_s = {calls}" if x.startswith("calls_s") else x for x in head.splitlines())
    out = [head, "\n# ---- chain nodes, in order of preference; made from .env"]
    if own := env.get("DTAO_OWN_NODE"):
        out.append(block("own", own, int(env.get("DTAO_OWN_NODE_KEEPS") or 250), False))
    out.append(block("archive", env.get("DTAO_ARCHIVE_NODE") or "wss://archive.chain.opentensor.ai:443", 0, True))
    if second := env.get("DTAO_SECOND_NODE"):
        out.append(block("second", second, int(env.get("DTAO_SECOND_NODE_KEEPS") or 0), True))
    return "\n".join(out)


if __name__ == "__main__":
    print(text(settings(sys.stdin.read()), EXAMPLE.read_text()))
