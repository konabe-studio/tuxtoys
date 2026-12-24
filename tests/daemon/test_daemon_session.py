"""Session tests: they start the real daemon on the session bus, so they run inside a desktop
session and are skipped anywhere else, CI included, and also while TuxToys is running.
"""

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

pytest.importorskip("gi", reason="PyGObject is not installed")

from gi.repository import Gio, GLib

from tuxtoys import BUS_NAME
from tuxtoys.api import MOUSE_BUS_NAME
from tuxtoys.modules.awake import module as awake

CHECKOUT = Path(__file__).parents[2]


def owned(bus: Gio.DBusConnection, name: str = BUS_NAME) -> bool:
    (answer,) = bus.call_sync(
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "NameHasOwner",
        GLib.Variant("(s)", (name,)),
        GLib.VariantType("(b)"),
        Gio.DBusCallFlags.NONE,
        -1,
        None,
    ).unpack()
    return answer


def soon(condition: Callable[[], bool], seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


@pytest.fixture
def bus() -> Gio.DBusConnection:
    try:
        connection = Gio.bus_get_sync(Gio.BusType.SESSION)
    except GLib.Error as error:
        pytest.skip(f"no session bus: {error.message}")
    if owned(connection):
        pytest.skip(f"{BUS_NAME} is taken, TuxToys is running in this session")
    return connection


@pytest.fixture
def start(tmp_path: Path) -> Iterator[Callable[[], subprocess.Popen[str]]]:
    started: list[subprocess.Popen[str]] = []

    def launch() -> subprocess.Popen[str]:
        daemon = subprocess.Popen(
            [sys.executable, "-m", "tuxtoys.daemon"],
            cwd=CHECKOUT,
            env={**os.environ, "XDG_CONFIG_HOME": str(tmp_path)},
            stderr=subprocess.PIPE,
            text=True,
        )
        started.append(daemon)
        return daemon

    yield launch
    for daemon in started:
        if daemon.poll() is None:
            daemon.kill()
        daemon.wait()
        if daemon.stderr:
            daemon.stderr.close()


def test_owns_the_name_and_lets_go_of_it_on_sigterm(
    bus: Gio.DBusConnection, start: Callable[[], subprocess.Popen[str]]
) -> None:
    daemon = start()
    assert soon(lambda: owned(bus)), "the daemon never took its bus name"
    daemon.send_signal(signal.SIGTERM)
    assert daemon.wait(timeout=5) == 0
    assert soon(lambda: not owned(bus))
    assert "stopped" in daemon.communicate()[1]


def test_a_second_daemon_exits_and_leaves_the_first_alone(
    bus: Gio.DBusConnection, start: Callable[[], subprocess.Popen[str]]
) -> None:
    first = start()
    assert soon(lambda: owned(bus)), "the daemon never took its bus name"
    second = start()
    assert second.wait(timeout=5) == 1
    log = second.communicate()[1]
    assert "already running" in log
    # It looked before it started anything: no module of its own came on, not even Awake.
    assert "is on" not in log
    assert first.poll() is None
    assert owned(bus)


def test_awake_answers_under_the_daemon_s_name(
    bus: Gio.DBusConnection, start: Callable[[], subprocess.Popen[str]]
) -> None:
    start()

    def awake_is_off() -> bool:
        try:
            (described,) = bus.call_sync(
                BUS_NAME,
                awake.OBJECT_PATH,
                awake.INTERFACE,
                "GetState",
                None,
                GLib.VariantType("(a{sv})"),
                Gio.DBusCallFlags.NONE,
                -1,
                None,
            ).unpack()
        except GLib.Error:
            return False  # not up yet
        return described["mode"] == "off"

    assert soon(awake_is_off), "Awake never answered under the daemon's name"


def test_the_command_line_talks_to_the_daemon(
    bus: Gio.DBusConnection, start: Callable[[], subprocess.Popen[str]]
) -> None:
    start()

    def command(*argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "tuxtoys", *argv],
            cwd=CHECKOUT,
            env={**os.environ, "LANGUAGE": "C"},  # English, whatever is installed
            capture_output=True,
            text=True,
            timeout=10,
        )

    assert soon(lambda: command("awake", "status").returncode == 0)
    assert command("awake", "status").stdout == "Awake is off.\n"
    listing = command("modules")
    assert listing.returncode == 0
    rows = [line.split(maxsplit=2) for line in listing.stdout.splitlines()]
    assert rows[:2] == [["awake", "on", "Awake"], ["lightswitch", "off", "Light Switch"]]


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="no display")
def test_the_mouse_helper_does_not_outlive_a_killed_daemon(
    bus: Gio.DBusConnection, start: Callable[[], subprocess.Popen[str]], tmp_path: Path
) -> None:
    config = tmp_path / "tuxtoys" / "config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"modules": {"cursorhide": {"enabled": True}}}))
    daemon = start()
    assert soon(lambda: owned(bus, MOUSE_BUS_NAME), 10), "the mouse tools' helper never came up"
    daemon.kill()
    daemon.wait()
    assert soon(lambda: not owned(bus, MOUSE_BUS_NAME)), "the helper still watches the mouse"
