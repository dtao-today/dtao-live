"""The service watches itself: when its main loop, or the thread of the prices, does not move for HUNG_S, it writes down where every thread stands, ends what the
database does for it, and ends itself. systemd or the restart policy of the container starts it again. Nothing is lost: what is not finished is rolled back, and the next
start goes on from the last stored block, as after a power cut.

What it is for: one statement of the database that runs for hours gives no error and no message in the log, and nothing is published.

Not more than MOST times in a day: a fault that comes back at once must not end in a circle of restarts. After that it stays as it is and dtao_live/watch.py tells
you every hour. It watches only from the first whole round of the loop on: a start after an update can work for long, and for that the message of watch.py is enough.
A thread and not systemd's watchdog: this can be tested, it says where the program hung, and no unit file changes."""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("dtao.hung")
HUNG_S = 600                                 # every wait of the service has a limit far below this
LOOK_S = 15
MOST, DAY_S = 3, 86_400                      # restarts in a day
CANCEL_S = 5
FILE = "hung.json"                           # [[unix time, what stood still, where]] of the last restarts
EXIT = 5                                     # any code but 3, which means "do not start again"


def past(folder: str | Path) -> list[tuple[float, str, str]]:
    """the restarts on record, oldest first"""
    try:
        return [(float(t), str(what), str(where)) for t, what, where in json.loads((Path(folder) / FILE).read_text())]
    except (OSError, ValueError, TypeError):
        return []


def where(thread_id: int | None) -> str:
    """file:line function, the innermost last; no values, so nothing secret"""
    frame, out = sys._current_frames().get(thread_id or 0), list[str]()
    while frame is not None:
        out.append(f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno} {frame.f_code.co_name}")
        frame = frame.f_back
    return " > ".join(reversed(out[:12]))


@dataclass
class Guard:
    folder: str
    cancel: Callable[[], None] = lambda: None                        # ends the statement the main connection waits for
    others: dict[str, Callable[[], float | None]] = field(default_factory=dict)          # name -> when that thread last came round (monotonic); None = it does not run
    end: Callable[[int], None] = os._exit
    clock: Callable[[], float] = time.monotonic
    now: Callable[[], float] = time.time
    main: int = field(default_factory=threading.get_ident)            # made in the main thread
    _beat: float | None = None                                       # None = not watching yet
    _said: bool = False

    def beat(self) -> None:
        """a sign of life of the main thread; the threads that read or publish for it say nothing about it"""
        if self._beat is not None and threading.get_ident() == self.main:
            self._beat = self.clock()

    def start(self) -> None:
        """after the first whole round; again: a beat"""
        if self._beat is not None:
            return self.beat()
        self._beat = self.clock()
        threading.Thread(target=self._run, name="hung", daemon=True).start()

    def _run(self) -> None:
        while True:
            time.sleep(LOOK_S)
            self.look()

    def still(self) -> str | None:
        """what does not move"""
        now = self.clock()
        if self._beat is not None and now - self._beat > HUNG_S:
            return "the main loop"
        return next((name for name, at in self.others.items() if (t := at()) is not None and now - t > HUNG_S), None)

    def look(self) -> None:
        what = self.still()
        if what is None:
            self._said = False
            return
        names = {t.ident: t.name for t in threading.enumerate()}
        at = {names.get(i, "?"): where(i) for i in list(sys._current_frames()) if i != threading.get_ident()}
        main, before = where(self.main), past(self.folder)
        recent = [x for x in before if self.now() - x[0] < DAY_S]
        if len(recent) >= MOST:
            if not self._said:
                log.critical("%s did nothing for %.0f minutes. It was restarted %s times in a day already, so it stays as it is. Main thread: %s", what, HUNG_S / 60, len(recent), main)
            self._said = True
            return
        log.critical("%s did nothing for %.0f minutes: the service ends itself, systemd starts it again. Where the threads stand:", what, HUNG_S / 60)
        for name, line in at.items():
            log.critical("  %s: %s", name, line)
        self._keep([*before, (self.now(), what, main)][-20:])
        t = threading.Thread(target=self._cancel, name="cancel", daemon=True)
        t.start()
        t.join(CANCEL_S)
        self.end(EXIT)

    def _keep(self, rows: list[tuple[float, str, str]]) -> None:
        try:
            tmp = Path(self.folder) / (FILE + ".tmp")
            tmp.write_text(json.dumps(rows))
            os.replace(tmp, Path(self.folder) / FILE)
        except OSError as e:
            log.error("the restart could not be written down: %s", type(e).__name__)

    def _cancel(self) -> None:
        try:
            self.cancel()
        except Exception as e:  # noqa: BLE001 - the program ends in any case, and the database notices that within seconds
            log.error("the database could not be told: %s", type(e).__name__)
