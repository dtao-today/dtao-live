"""The disks this service writes to: the one of the database and the working folder, and the one of the backups. They can be the same."""
from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .settings import Settings

MARK = ".dtao-live-folder"                    # the bootstrap puts it into data_dir; missing = the disk is not mounted, or another folder
GB = 1e9


def there(folder: str) -> bool:
    """is this our folder, with its disk mounted? A disk that answers with an error is not there."""
    try:
        return (Path(folder) / MARK).is_file()
    except OSError:
        return False


def gone(folder: str, what: str) -> str:
    """for the owner: names the real folder, because the path can be a link to another disk"""
    return f"The folder of the {what} ({os.path.realpath(folder)}) is not there. Its disk is not mounted or broken"


def need(folder: str, what: str) -> None:
    if not there(folder):
        raise RuntimeError(f"{gone(folder, what)}. Nothing is started and nothing is written")


def places(s: Settings) -> dict[str, str]:
    """name -> folder, one entry per disk: "" when there is only one"""
    def device(folder: str) -> int | None:
        try:
            return os.stat(folder).st_dev
        except OSError:
            return None
    a, b = device(s.data_dir), device(s.backup_dir)
    return {"": s.data_dir} if a == b or b is None else {"database": s.data_dir, "backups": s.backup_dir}


def free_gb(s: Settings, usage: Callable[[str], Any] = shutil.disk_usage) -> dict[str, float]:
    return {name: usage(folder).free / GB for name, folder in places(s).items()}
