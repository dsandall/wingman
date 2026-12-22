"""Open NetBird's SSO page with the user's own environment.

The browser is a child of the netbird CLI, so it inherits the instance's
environment, not the user's. With an isolated XDG_CONFIG_HOME `xdg-open` picks
the wrong default browser, and Chromium starts on an empty profile. NetBird runs
$BROWSER as a bare program name (no arguments), so wingman points it at the
`wingman-open-browser` script (`main`), which puts the user's values back and
hands over to their browser. The values travel in WINGMAN_USER_* variables.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import NoReturn

_LAUNCHER_NAME = "wingman-open-browser"

# Variable the launcher restores -> variable carrying the user's value.
_CARRIERS = {
    "BROWSER": "WINGMAN_USER_BROWSER",
    "XDG_CONFIG_HOME": "WINGMAN_USER_XDG_CONFIG_HOME",
}


def find_browser_launcher() -> Path | None:
    """The launcher installed next to the running wingman script, if any.

    Not looked up on PATH, which may hold the launcher of another install.
    """
    launcher = Path(sys.argv[0]).absolute().parent / _LAUNCHER_NAME
    return launcher if launcher.is_file() else None


def make_browser_env(launcher: Path, environ: Mapping[str, str]) -> dict[str, str]:
    """Variables that make NetBird open the browser through `launcher`.

    Empty without a graphical session: NetBird takes a set BROWSER as proof of
    one, and would switch a headless login from the device code flow to a
    localhost redirect that can't work there.
    """
    if not _has_graphical_session(environ):
        return {}
    env = {"BROWSER": str(launcher)}
    for name, carrier in _CARRIERS.items():
        if value := environ.get(name):
            env[carrier] = value
    return env


def _has_graphical_session(environ: Mapping[str, str]) -> bool:
    # Same test as NetBird's util.HasGraphicalSession (v0.85.2).
    names = (
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "BROWSER",
        "DESKTOP_SESSION",
        "XDG_CURRENT_DESKTOP",
    )
    return any(environ.get(name) for name in names) or environ.get(
        "XDG_SESSION_TYPE"
    ) in ("x11", "wayland", "mir")


def main() -> NoReturn:
    env = dict(os.environ)
    for name, carrier in _CARRIERS.items():
        env.pop(name, None)
        if value := env.pop(carrier, None):
            env[name] = value
    program = env.get("BROWSER", "xdg-open")
    os.execvpe(program, [program, *sys.argv[1:]], env)
