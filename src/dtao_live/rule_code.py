"""The rule arithmetic, rules/dc_rules.py: one copy for the site, the checks and this package."""
import sys
from pathlib import Path

_DIR = str(Path(__file__).resolve().parents[2] / "rules")
if _DIR not in sys.path:
    sys.path.append(_DIR)
import dc_rules as RULES  # noqa: E402  (it reads rules/blocks.py; nothing else)

__all__ = ["RULES"]
