"""No key, token or address of a node in any text that leaves the process: messages, status page, journal, database, export, public files, exceptions.

Three layers: (1) the places that turn an exception into text call clean(); (2) every sink cleans again (alerts, status page, database texts, published files);
(3) safe_output() puts a filter on stdout and stderr, so the journal gets no traceback, log line or print with a key.
What is a secret: everything settings.py reads from a secret file or as a node address is remembered here, with each part of it that could stand alone (path,
query values, user, the secret half of a token). On top, anything that looks like an address or a token is hidden although nobody registered it."""
from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from typing import Any, TextIO
from urllib.parse import parse_qsl, quote, urlsplit

HIDDEN = "<hidden>"
SHORTEST = 8                                    # a shorter part of a secret would also hide ordinary words
LOCAL = ("localhost", "127.0.0.1", "::1")
_known: set[str] = set()

_REST = r"(?:<hidden>|[^\s\\\"'<>])+"              # to the end of the address, also behind a part that is hidden already: a known host can have an unknown key
_WS = re.compile(rf"\b(wss?)://{_REST}", re.I)
_HTTP = re.compile(rf"\b(https?)://{_REST}", re.I)
_HTTP_KNOWN = re.compile(rf"\b(https?)://(?=[^\s\\\"'<>]*<hidden>){_REST}", re.I)
_BEHIND = re.compile(rf"<hidden>(?=[/?]){_REST}")              # a whole address was hidden and more of it follows
_TOKENS = re.compile(r"vercel_blob_rw_[A-Za-z0-9_-]+|\bbot\d{6,}:[A-Za-z0-9_-]+|\b\d{6,}:[A-Za-z0-9_-]{25,46}(?![A-Za-z0-9_-])|(?i:\bbearer\s+)(?!<hidden>(?![^\s\"']))[^\s\"']+")
_PARAM = re.compile(r"(?i)\b((?:api[-_]?|access[-_]?|auth[-_]?)?(?:key|token|secret|password))=(?:<hidden>|[^\s&\"'<>])+")


def remember(secret: str) -> str:
    """keeps the secret and its parts out of every later text; gives it back unchanged"""
    parts = {secret}
    if "://" in secret:
        u = urlsplit(secret)
        parts |= {(u.hostname or "") if (u.hostname or "") not in LOCAL else "", u.path.strip("/"), u.query, u.username or "", u.password or "", *(p for p in u.path.split("/")), *(v for _k, v in parse_qsl(u.query)), secret.split("://", 1)[1]}
    elif secret.startswith("vercel_blob_rw_"):
        parts.add(secret.rsplit("_", 1)[1])
    elif ":" in secret:
        parts.add(secret.split(":", 1)[1])
    _known.update(x for p in parts for x in (p, quote(p, safe="")) if len(x) >= SHORTEST)
    return secret


def clean(text: str, addresses: bool = True) -> str:
    """the text without secrets. addresses=False keeps ordinary https links (published files), but no node address and no secret"""
    for s in sorted(_known, key=len, reverse=True):
        if s in text:
            text = text.replace(s, HIDDEN)
    text = _BEHIND.sub(HIDDEN, text)
    text = _WS.sub(rf"\1://{HIDDEN}", text)
    text = (_HTTP if addresses else _HTTP_KNOWN).sub(rf"\1://{HIDDEN}", text)
    text = _PARAM.sub(rf"\1={HIDDEN}", _TOKENS.sub(HIDDEN, text))
    while HIDDEN + HIDDEN in text:
        text = text.replace(HIDDEN + HIDDEN, HIDDEN)
    return text


def clean_doc(doc: Any) -> Any:
    """clean() on every text of a document, keys too"""
    if isinstance(doc, str):
        return clean(doc)
    if isinstance(doc, Mapping):
        return {clean(k) if isinstance(k, str) else k: clean_doc(v) for k, v in doc.items()}
    if isinstance(doc, (list, tuple)):
        return [clean_doc(v) for v in doc]
    return doc


class _Lines:
    """a text stream that writes whole, cleaned lines"""

    def __init__(self, to: TextIO):
        self._to, self._rest = to, ""

    def write(self, s: str) -> int:
        *lines, self._rest = (self._rest + s).split("\n")
        if lines:
            self._to.write(clean("\n".join(lines)) + "\n")
        return len(s)

    def flush(self) -> None:
        if self._rest:
            self._to.write(clean(self._rest))
            self._rest = ""
        self._to.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._to, name)


def safe_output() -> None:
    """call first in every command: everything printed from now on goes through clean()"""
    if not isinstance(sys.stdout, _Lines):
        sys.stdout = _Lines(sys.stdout)                      # type: ignore[assignment]
        sys.stderr = _Lines(sys.stderr)                      # type: ignore[assignment]
