"""requirements.in -> requirements.lock: exact versions with everything they need, sha256 of every wheel for CPython 3.11 to 3.14 on Linux x86_64.
Needs network access to pypi.org; installs nothing: `.venv/bin/python src/dtao_live/deploy/make_lock.py`"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
WHEEL = re.compile(r"-(cp31[1234]|py3|py2\.py3|cp3\d+)-(cp31[1234]|abi3|none)-(any|.*manylinux.*x86_64.*)\.whl$")


def main() -> int:
    report = subprocess.run([sys.executable, "-m", "pip", "install", "--dry-run", "--ignore-installed", "--quiet", "--only-binary=:all:", "--report", "-",
                             "-r", str(HERE / "requirements.in")], capture_output=True, text=True, check=False)
    if report.returncode:
        raise SystemExit(f"STOP: pip could not resolve the list:\n{report.stderr[-1500:]}")
    lines = ["# made by make_lock.py from requirements.in; exact versions, wheels only"]
    for d in sorted(json.loads(report.stdout)["install"], key=lambda d: d["metadata"]["name"].lower()):
        name, version = d["metadata"]["name"], d["metadata"]["version"]
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=60) as r:
            urls = json.load(r)["urls"]
        shas = sorted(u["digests"]["sha256"] for u in urls if u["packagetype"] == "bdist_wheel" and WHEEL.search(u["filename"]))
        if not shas:
            raise SystemExit(f"STOP: no usable wheel for {name}=={version}")
        lines.append(f"{name}=={version} \\\n" + " \\\n".join(f"    --hash=sha256:{s}" for s in shas))
    (HERE / "requirements.lock").write_text("\n".join(lines) + "\n")
    print(f"{len(lines) - 1} packages -> {HERE / 'requirements.lock'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
