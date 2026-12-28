"""The service in its container. Exit code 3 means "needs a person" (a fork, a conflict in stored data, a full disk): a restart would only repeat it, so the container stays up,
does nothing and says so. Any other end is left to Docker, which starts it again."""
from __future__ import annotations

import signal
import subprocess
import sys
import threading

COMMAND = [sys.executable, "-u", "-m", "dtao_live.service", "run", "--config", "/config/config.toml"]


def main(command: list[str], over: threading.Event) -> int:
    p = subprocess.Popen(command)

    def stop(*_a: object) -> None:
        over.set()
        if p.poll() is None:
            p.terminate()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    code = p.wait()
    if code == 3 and not over.is_set():
        print("STOPPED, and not started again by itself: the lines above say why. When the cause is gone: docker/dtao.sh restart", flush=True)
        while not over.wait(3600):
            pass
        return 0
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main(COMMAND, threading.Event()))
