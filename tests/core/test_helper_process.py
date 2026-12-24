import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from tuxtoys.core import helper_process
from tuxtoys.core.helper_process import start, stop

pytestmark = pytest.mark.skipif(os.name == "nt", reason="signals and pipes as on Linux")

# A helper as the tools have them: a main loop that ends when the daemon does.
HELPER = """
from gi.repository import GLib
from tuxtoys.core.helper_process import quit_with_daemon
loop = GLib.MainLoop()
quit_with_daemon(loop.quit)
print("ready", flush=True)
loop.run()
"""
STUBBORN = """
import pathlib, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path(sys.argv[1]).touch()
time.sleep(60)
"""
# A daemon that starts the helper, says its PID, and waits to be killed.
DAEMON = """
import sys, time
from tuxtoys.core.helper_process import start
print(start([sys.executable, "-c", sys.argv[1]]).pid, flush=True)
time.sleep(60)
"""


def soon(condition: Callable[[], bool], seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


def running(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def test_a_helper_that_ignores_the_request_is_killed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(helper_process, "STOP_WITHIN", 0.2)
    ready = tmp_path / "ready"
    process = start([sys.executable, "-c", STUBBORN, str(ready)])
    assert soon(ready.exists)
    stop(process, "the helper")
    assert process.poll() == -signal.SIGKILL


def test_a_helper_that_stops_is_not_killed() -> None:
    process = start([sys.executable, "-c", "import time; time.sleep(60)"])
    stop(process, "the helper")
    assert process.poll() == -signal.SIGTERM
    stop(process, "the helper")  # gone already
    stop(None, "the helper")


def test_a_helper_goes_when_the_daemon_is_killed() -> None:
    pytest.importorskip("gi", reason="PyGObject is not installed")
    daemon = subprocess.Popen(
        [sys.executable, "-c", DAEMON, HELPER],
        cwd=Path(__file__).parents[2],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert daemon.stdout is not None
    helper = 0
    try:
        # Both write here, in either order.
        lines = {daemon.stdout.readline().strip() for _ in range(2)}
        helper = int((lines - {"ready"}).pop())
        assert "ready" in lines
        assert running(helper)
        daemon.kill()
        daemon.wait()
        assert soon(lambda: not running(helper)), "the helper outlived the daemon"
    finally:
        daemon.kill()
        daemon.wait()
        daemon.stdout.close()
        if helper and running(helper):
            os.kill(helper, signal.SIGKILL)


def test_started_by_hand_a_helper_runs_on() -> None:
    pytest.importorskip("gi", reason="PyGObject is not installed")
    process = subprocess.Popen(
        [sys.executable, "-c", HELPER],
        cwd=Path(__file__).parents[2],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    try:
        assert process.stdout.readline() == "ready\n"
        time.sleep(0.3)
        assert process.poll() is None
    finally:
        process.kill()
        process.wait()
        process.stdout.close()
