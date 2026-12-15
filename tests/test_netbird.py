from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from wingman.netbird import find_netbird_bin, has_net_admin_capability, run_up
from wingman.platform import derive_netbird_runtime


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
    def test_linux_sso_ignores_existing_desktop_profile(self, tmp_path: Path) -> None:
        desktop = tmp_path / ".config"
        saved = desktop / "netbird" / "default.state.json"
        saved.parent.mkdir(parents=True)
        saved.write_text('{"email":"desktop@example.com"}')
        (saved.parent / "active_profile.txt").write_text("default")

        with (
            patch("wingman.platform.sys.platform", "linux"),
            patch("wingman.platform._is_root", return_value=False),
            patch.dict(os.environ, XDG_CONFIG_HOME=str(desktop)),
            patch("subprocess.run") as mock_run,
        ):
            for name in ("home", "work", "home"):
                instance = desktop / "wingman" / name
                config, env = derive_netbird_runtime(instance)
                run_up(
                    "netbird",
                    f"unix://{instance}/daemon.sock",
                    "https://mgmt.example.com",
                    profile=config.stem,
                    env=env,
                )
                child = mock_run.call_args.kwargs["env"]
                profiles = Path(child["XDG_CONFIG_HOME"]) / "netbird"
                assert not (profiles / "active_profile.txt").exists()
                state = profiles / "default.state.json"
                if state.exists():
                    assert state.read_text() == name
                else:
                    profiles.mkdir(parents=True, exist_ok=True)
                    state.write_text(name)
                assert os.environ["XDG_CONFIG_HOME"] == str(desktop)

        assert saved.read_text() == '{"email":"desktop@example.com"}'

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
            )

        cmd = mock_run.call_args.args[0]
        assert "--profile" not in cmd
        assert mock_run.call_args.kwargs["env"] is None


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
