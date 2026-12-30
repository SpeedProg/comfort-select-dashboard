#!/usr/bin/env python3
"""Install a Flatpak bundle and require its main window on a virtual display.

Usage: python3 tools/smoke_test_flatpak.py BUNDLE

Neither a running "flatpak run" nor a running application process proves that the
dashboard started: both can wait on D-Bus for longer than a short test before a
fatal startup error shows. Only the main window does, so this waits for it and
then requires it to stay open. The bundle is installed system-wide; this is meant
for the CI container.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tempfile
import time

APP = "de.speedprog.comfort-select-dashboard"
TITLE = "Comfort Select Dashboard"
WINDOW_TIMEOUT = 120
UPTIME = 15


class Display:
    """The few libX11 calls needed to list window titles."""

    def __init__(self) -> None:
        self.x11 = ctypes.CDLL("libX11.so.6")
        window = ctypes.c_ulong
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x11.XDefaultRootWindow.restype = window
        self.x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        self.x11.XQueryTree.argtypes = [
            ctypes.c_void_p,
            window,
            ctypes.POINTER(window),
            ctypes.POINTER(window),
            ctypes.POINTER(ctypes.POINTER(window)),
            ctypes.POINTER(ctypes.c_uint),
        ]
        self.x11.XFetchName.argtypes = [ctypes.c_void_p, window, ctypes.POINTER(ctypes.c_char_p)]
        self.x11.XFree.argtypes = [ctypes.c_void_p]
        # A window may close between listing and reading it. Xlib's default
        # handler would end this process then, so ignore such errors.
        handler_type = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        self.handler = handler_type(lambda _display, _event: 0)
        self.x11.XSetErrorHandler(self.handler)
        self.display = self.x11.XOpenDisplay(None)
        if not self.display:
            raise RuntimeError("cannot open the X display")

    def titles(self) -> set[str]:
        """Return the titles of all top-level windows."""
        root = ctypes.c_ulong()
        parent = ctypes.c_ulong()
        children = ctypes.POINTER(ctypes.c_ulong)()
        count = ctypes.c_uint()
        self.x11.XQueryTree(
            self.display,
            self.x11.XDefaultRootWindow(self.display),
            ctypes.byref(root),
            ctypes.byref(parent),
            ctypes.byref(children),
            ctypes.byref(count),
        )
        found = set()
        for index in range(count.value):
            name = ctypes.c_char_p()
            if self.x11.XFetchName(self.display, children[index], ctypes.byref(name)) and name.value:
                found.add(name.value.decode("utf-8", errors="replace"))
        if children:
            self.x11.XFree(children)
        return found


def check(display: Display, runner: subprocess.Popen[bytes]) -> str | None:
    """Return why the startup failed, or None once the window proved stable."""
    deadline = time.monotonic() + WINDOW_TIMEOUT
    while TITLE not in display.titles():
        if runner.poll() is not None:
            return "the app exited with code %d before opening its window" % runner.returncode
        if time.monotonic() > deadline:
            return "no window titled %r within %d seconds" % (TITLE, WINDOW_TIMEOUT)
        time.sleep(0.2)
    print("Main window opened.")
    time.sleep(UPTIME)
    if runner.poll() is not None or TITLE not in display.titles():
        return "the window did not stay open for %d seconds" % UPTIME
    return None


def run_in_session() -> int:
    """Start the installed app on the current display and check its window."""
    with tempfile.TemporaryFile() as log:
        runner = subprocess.Popen(
            ["flatpak", "run", "--env=GSK_RENDERER=cairo", APP], stdout=log, stderr=subprocess.STDOUT
        )
        try:
            problem = check(Display(), runner)
        finally:
            subprocess.run(["flatpak", "kill", APP], stderr=subprocess.DEVNULL, check=False)
            runner.kill()
            runner.wait()
        if problem is None:
            print("The window stayed open for %d seconds." % UPTIME)
            return 0
        log.seek(0)
        print(log.read().decode("utf-8", errors="replace"), file=sys.stderr)
        print("Flatpak startup test failed: %s" % problem, file=sys.stderr)
        return 1


def main(arguments: list[str]) -> int:
    if arguments == ["--in-session"]:
        return run_in_session()
    if len(arguments) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    subprocess.run(["flatpak", "install", "-y", "--noninteractive", "--bundle", arguments[0]], check=True)
    session = ["dbus-run-session", "--", "xvfb-run", "--auto-servernum"]
    return subprocess.run([*session, sys.executable, os.path.abspath(__file__), "--in-session"], check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
