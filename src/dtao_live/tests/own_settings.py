"""Settings for a test: every folder is the test's own, never the default one, which may be that of a running service (conftest.py refuses that)"""
from __future__ import annotations

from pathlib import Path

from dtao_live.settings import Settings, load

FOLDERS = ("publish_dir", "data_dir", "status_dir", "backup_dir", "watch_dir")


def load_in(folder: Path, config: str | Path) -> Settings:
    """the file `config` as it is, with folders below `folder` in front of it"""
    p = Path(folder) / "own_settings.toml"
    p.write_text("".join(f'{k} = "{Path(folder) / k}"\n' for k in FOLDERS) + Path(config).read_text())
    return load(p)
