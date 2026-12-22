from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from wingman.netbird import (
    find_netbird_bin,
    has_net_admin_capability,
    run_down,
    run_service,
    run_status,
    run_status_json,
    run_up,
)


class TestFindNetbirdBin:
    def test_found_on_path(self) -> None:
        with (
            patch("shutil.which", return_value="/usr/bin/netbird"),
            patch.dict("os.environ", {}, clear=True),
        ):
            assert find_netbird_bin() == "netbird"

    def test_not_found(self) -> None:
        with (
            patch("shutil.which", return_value=None),
            patch.dict("os.environ", {}, clear=True),
        ):
            try:
                find_netbird_bin()
                raise AssertionError("Should have raised FileNotFoundError")
            except FileNotFoundError as e:
                assert "WINGMAN_NETBIRD_BIN" in str(e)

    def test_env_override(self) -> None:
        with (
            patch("shutil.which", return_value="/custom/netbird"),
            patch.dict("os.environ", {"WINGMAN_NETBIRD_BIN": "/custom/netbird"}),
        ):
            assert find_netbird_bin() == "/custom/netbird"

    def test_env_override_not_found(self) -> None:
        with (
            patch("shutil.which", return_value=None),
            patch.dict("os.environ", {"WINGMAN_NETBIRD_BIN": "/bad/path"}),
        ):
            try:
                find_netbird_bin()
                raise AssertionError("Should have raised FileNotFoundError")
            except FileNotFoundError as e:
                assert "WINGMAN_NETBIRD_BIN" in str(e)


class TestRunUp:
    def test_passes_profile_and_state_env(self) -> None:
        with patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run:
            run_up(
                "netbird",
                "unix:///tmp/work.sock",
                "https://mgmt.example.com",
                interface_name="wt30",
                profile="personal",
                env={"NB_STATE_DIR": "/state/work"},
            )

        cmd = mock_run.call_args.args[0]
        assert "--profile" in cmd
        assert cmd[cmd.index("--profile") + 1] == "personal"
        passed_env = mock_run.call_args.kwargs["env"]
        assert passed_env["NB_STATE_DIR"] == "/state/work"
        # No setup key => interactive flow that streams output (not captured)
        assert "capture_output" not in mock_run.call_args.kwargs

    def test_omits_profile_when_none(self) -> None:
        with patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run:
            run_up(
                "netbird",
                "unix:///tmp/work.sock",
                "https://mgmt.example.com",
                setup_key="KEY123",
                env={},
            )

        cmd = mock_run.call_args.args[0]
        assert "--profile" not in cmd


@pytest.mark.parametrize(
    "run",
    [
        lambda env: run_up("netbird", "addr", "https://mgmt", env=env),
        lambda env: run_up("netbird", "addr", "https://mgmt", "KEY123", env=env),
        lambda env: run_down("netbird", "addr", env=env),
        lambda env: run_status("netbird", "addr", env=env),
        lambda env: run_status_json("netbird", "addr", env=env),
    ],
    ids=["up-interactive", "up-setup-key", "down", "status", "status-json"],
)
class TestCliCallEnv:
    def test_merges_over_own_environment(
        self, run: Callable[[Mapping[str, str]], Any]
    ) -> None:
        own = {"PATH": "/usr/bin", "NB_STATE_DIR": "/state/other"}
        with (
            patch.dict("os.environ", own, clear=True),
            patch("subprocess.run") as mock_run,
        ):
            run({"NB_STATE_DIR": "/state/work"})

        assert mock_run.call_args.kwargs["env"] == {
            "PATH": "/usr/bin",
            "NB_STATE_DIR": "/state/work",
        }

    def test_inherits_when_empty(self, run: Callable[[Mapping[str, str]], Any]) -> None:
        with patch("subprocess.run") as mock_run:
            run({})

        assert mock_run.call_args.kwargs["env"] is None


class TestRunService:
    def test_merges_env_over_own_environment(self, tmp_path: Path) -> None:
        own = {"PATH": "/usr/bin", "NB_STATE_DIR": "/state/other"}
        with (
            patch.dict("os.environ", own, clear=True),
            patch("subprocess.Popen") as mock_popen,
        ):
            run_service(
                "netbird",
                tmp_path / "config.json",
                "addr",
                tmp_path / "daemon.log",
                env={"NB_STATE_DIR": "/state/work"},
            )

        assert mock_popen.call_args.kwargs["env"] == {
            "PATH": "/usr/bin",
            "NB_STATE_DIR": "/state/work",
        }


class TestHasNetAdminCapability:
    def test_present(self) -> None:
        with (
            patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}"),
            patch(
                "subprocess.run",
                return_value=MagicMock(
                    returncode=0,
                    stdout="/usr/bin/netbird cap_net_admin,cap_net_raw=eip",
                ),
            ),
        ):
            assert has_net_admin_capability("netbird") is True

    def test_absent(self) -> None:
        with (
            patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}"),
            patch("subprocess.run", return_value=MagicMock(returncode=0, stdout="")),
        ):
            assert has_net_admin_capability("netbird") is False

    def test_no_getcap_is_undeterminable(self) -> None:
        with patch("shutil.which", return_value=None):
            assert has_net_admin_capability("netbird") is None
