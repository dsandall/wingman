from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from wingman.browser import find_browser_launcher, main, make_browser_env

LAUNCHER = Path("/opt/bin/wingman-open-browser")
URL = "https://idp.example.com/login?state=1&hint=a%20b"


class TestFindBrowserLauncher:
    def test_next_to_running_script(self, tmp_path: Path) -> None:
        launcher = tmp_path / "wingman-open-browser"
        launcher.touch()
        with patch("sys.argv", [str(tmp_path / "wingman"), "up"]):
            assert find_browser_launcher() == launcher

    def test_absent(self, tmp_path: Path) -> None:
        with patch("sys.argv", [str(tmp_path / "wingman"), "up"]):
            assert find_browser_launcher() is None


class TestMakeBrowserEnv:
    @pytest.mark.parametrize(
        ("user_env", "carried"),
        [
            ({}, {}),
            ({"BROWSER": "", "XDG_CONFIG_HOME": ""}, {}),
            ({"BROWSER": "firefox"}, {"WINGMAN_USER_BROWSER": "firefox"}),
            (
                {"XDG_CONFIG_HOME": "/home/u/.cfg"},
                {"WINGMAN_USER_XDG_CONFIG_HOME": "/home/u/.cfg"},
            ),
            (
                {"BROWSER": "firefox", "XDG_CONFIG_HOME": "/home/u/.cfg"},
                {
                    "WINGMAN_USER_BROWSER": "firefox",
                    "WINGMAN_USER_XDG_CONFIG_HOME": "/home/u/.cfg",
                },
            ),
        ],
    )
    def test_carries_user_values(
        self, user_env: dict[str, str], carried: dict[str, str]
    ) -> None:
        env = make_browser_env(LAUNCHER, {"DISPLAY": ":0", **user_env})
        assert env == {"BROWSER": str(LAUNCHER), **carried}

    @pytest.mark.parametrize(
        "environ",
        [
            {},
            {"DISPLAY": "", "XDG_CONFIG_HOME": "/home/u/.cfg"},
            {"XDG_SESSION_TYPE": "tty"},
        ],
    )
    def test_empty_without_graphical_session(self, environ: dict[str, str]) -> None:
        assert make_browser_env(LAUNCHER, environ) == {}

    @pytest.mark.parametrize(
        "environ",
        [
            {"WAYLAND_DISPLAY": "wayland-1"},
            {"BROWSER": "w3m"},
            {"DESKTOP_SESSION": "gnome"},
            {"XDG_CURRENT_DESKTOP": "niri"},
            {"XDG_SESSION_TYPE": "wayland"},
        ],
    )
    def test_any_graphical_hint_is_enough(self, environ: dict[str, str]) -> None:
        assert make_browser_env(LAUNCHER, environ)["BROWSER"] == str(LAUNCHER)


class TestMain:
    def _run(self, environ: dict[str, str]) -> tuple[str, list[str], dict[str, str]]:
        with (
            patch.dict("os.environ", environ, clear=True),
            patch("sys.argv", [str(LAUNCHER), URL]),
            patch("os.execvpe") as mock_exec,
        ):
            main()
        return mock_exec.call_args.args

    def test_restores_user_values(self) -> None:
        program, argv, env = self._run(
            {
                "PATH": "/usr/bin",
                "BROWSER": str(LAUNCHER),
                "XDG_CONFIG_HOME": "/isolated",
                "WINGMAN_USER_BROWSER": "firefox",
                "WINGMAN_USER_XDG_CONFIG_HOME": "/home/u/.cfg",
            }
        )
        assert program == "firefox"
        assert argv == ["firefox", URL]
        assert env == {
            "PATH": "/usr/bin",
            "BROWSER": "firefox",
            "XDG_CONFIG_HOME": "/home/u/.cfg",
        }

    def test_unsets_what_the_user_had_not_set(self) -> None:
        program, argv, env = self._run(
            {
                "PATH": "/usr/bin",
                "BROWSER": str(LAUNCHER),
                "XDG_CONFIG_HOME": "/isolated",
            }
        )
        assert program == "xdg-open"
        assert argv == ["xdg-open", URL]
        assert env == {"PATH": "/usr/bin"}
