"""The long-running helper processes a tool keeps while it is on: started and stopped by
the daemon, and gone with it even when it is killed or crashes.

The daemon holds the writing end of a pipe that is the helper's standard input, and never
writes to it. However the daemon ends, the kernel closes that end, and the helper, which
watches for it, quits. The daemon's bus name would not do: a helper starts before the
daemon has taken it.
"""

import logging
import os
import stat
import subprocess
from collections.abc import Callable
from typing import Protocol

from tuxtoys.core.nemo_action import PACKAGE_ROOT

log = logging.getLogger(__name__)

# How long a helper may take to stop when asked, in seconds, before it is killed.
STOP_WITHIN = 2


class Process(Protocol):
    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


def start(command: list[str]) -> Process:
    environment = {**os.environ, "PYTHONPATH": str(PACKAGE_ROOT)}
    return subprocess.Popen(command, env=environment, stdin=subprocess.PIPE)


def stop(process: Process | None, name: str) -> None:
    """Asks the helper to stop, and kills it if it does not in time, so that it never
    outlives the tool it works for. `name` is for the log.
    """
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=STOP_WITHIN)
        return
    except subprocess.TimeoutExpired:
        log.warning("%s did not stop, killing it", name)
    process.kill()
    try:
        process.wait(timeout=STOP_WITHIN)
    except subprocess.TimeoutExpired:
        log.error("%s is still there after being killed", name)


def quit_with_daemon(quit_loop: Callable[[], None]) -> None:
    """In the helper: calls `quit_loop` from the main loop once the daemon is gone. Started
    by hand, with a terminal or a file as its standard input, there is no daemon to follow.
    """
    from gi.repository import GLib

    try:
        if not stat.S_ISFIFO(os.fstat(0).st_mode):
            return
    except OSError:  # no standard input at all
        return

    def closed(_descriptor: int, _condition: GLib.IOCondition) -> bool:
        log.info("the daemon is gone")
        quit_loop()
        return GLib.SOURCE_REMOVE

    GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, 0, GLib.IOCondition.HUP, closed)
