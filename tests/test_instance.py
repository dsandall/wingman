from __future__ import annotations

import json
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest

from wingman.config import (
    InstanceMetadata,
    ensure_instance_dir,
    read_metadata,
    write_metadata,
    write_pid,
)
from wingman.platform import NetbirdRuntime, PlatformConfig


def _mock_platform(tmp_path: Path) -> PlatformConfig:
    return PlatformConfig(config_root=tmp_path, interface_prefix="wt")


def _mock_runtime(tmp_path: Path, name: str) -> NetbirdRuntime:
    # Distinct envs, so swapping the daemon and client env fails a test.
    return NetbirdRuntime(
        config_path=tmp_path / name / "config.json",
        daemon_env={"WINGMAN_TEST_ENV": "daemon"},
        client_env={"WINGMAN_TEST_ENV": "client"},
    )


class TestUp:
    def test_starts_and_connects(self, tmp_path: Path) -> None:
        from wingman.instance import up

        platform = _mock_platform(tmp_path)

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.start_daemon", return_value=42),
            patch("wingman.instance.read_pid", return_value=None),
            patch("wingman.instance.is_service_active", return_value=False),
            patch("wingman.instance.start_service", return_value=True),
            patch("wingman.instance._wait_daemon_ready", return_value=True),
            patch("wingman.instance.service_main_pid", return_value=42),
            patch(
                "wingman.instance.run_up",
                return_value=MagicMock(returncode=0, stdout="Connected"),
            ),
            patch(
                "wingman.instance.derive_daemon_addr",
                return_value="tcp://127.0.0.1:52200",
            ),
            patch("wingman.instance.derive_interface_name", return_value="wt7"),
            patch(
                "wingman.instance.derive_netbird_runtime",
                return_value=_mock_runtime(tmp_path, "office"),
            ),
            patch("wingman.instance.register_service"),
        ):
            up(
                name="office",
                management_url="https://mgmt.example.com",
                setup_key="KEY123",
            )

        metadata = read_metadata(tmp_path, "office")
        assert metadata is not None
        assert metadata.name == "office"
        assert metadata.pid == 42

    def test_managed_start_uses_systemd_not_direct_daemon(self, tmp_path: Path) -> None:
        from wingman.instance import up

        platform = _mock_platform(tmp_path)
        mock_start_daemon = MagicMock(return_value=99)
        mock_start_service = MagicMock(return_value=True)

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.read_pid", return_value=None),
            patch("wingman.instance.is_service_active", return_value=False),
            patch("wingman.instance.register_service"),
            patch("wingman.instance.start_service", mock_start_service),
            patch("wingman.instance._wait_daemon_ready", return_value=True),
            patch("wingman.instance.service_main_pid", return_value=1234),
            patch("wingman.instance.start_daemon", mock_start_daemon),
            patch(
                "wingman.instance.run_up",
                return_value=MagicMock(returncode=0, stdout="Connected"),
            ),
            patch(
                "wingman.instance.derive_daemon_addr",
                return_value="unix:///tmp/office.sock",
            ),
            patch("wingman.instance.derive_interface_name", return_value="wt7"),
            patch(
                "wingman.instance.derive_netbird_runtime",
                return_value=_mock_runtime(tmp_path, "office"),
            ),
        ):
            up(name="office", management_url="https://m", setup_key="K")

        mock_start_service.assert_called_once_with("office")
        mock_start_daemon.assert_not_called()  # systemd owns the process
        metadata = read_metadata(tmp_path, "office")
        assert metadata is not None
        assert metadata.pid == 1234  # systemd MainPID, not a direct PID

    def test_falls_back_to_direct_daemon_without_systemd(self, tmp_path: Path) -> None:
        from wingman.instance import up

        platform = _mock_platform(tmp_path)
        mock_start_daemon = MagicMock(return_value=77)

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.read_pid", return_value=None),
            patch("wingman.instance.is_service_active", return_value=False),
            patch("wingman.instance.register_service"),
            patch("wingman.instance.start_service", return_value=None),
            patch("wingman.instance.start_daemon", mock_start_daemon),
            patch(
                "wingman.instance.run_up",
                return_value=MagicMock(returncode=0, stdout="Connected"),
            ),
            patch(
                "wingman.instance.derive_daemon_addr",
                return_value="unix:///tmp/office.sock",
            ),
            patch("wingman.instance.derive_interface_name", return_value="wt7"),
            patch(
                "wingman.instance.derive_netbird_runtime",
                return_value=_mock_runtime(tmp_path, "office"),
            ),
        ):
            up(name="office", management_url="https://m", setup_key="K")

        mock_start_daemon.assert_called_once()  # no systemd → supervise directly
        metadata = read_metadata(tmp_path, "office")
        assert metadata is not None
        assert metadata.pid == 77

    def test_already_running(self, tmp_path: Path, capsys) -> None:
        from wingman.instance import up

        platform = _mock_platform(tmp_path)
        ensure_instance_dir(tmp_path, "office")
        write_pid(tmp_path, "office", 42)
        meta = InstanceMetadata(
            "office", "url", "addr", "wt7", 42, "t", service_registered=True
        )
        write_metadata(tmp_path, meta)

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.is_service_active", return_value=False),
            patch("wingman.instance._instance_connected", return_value=True),
            patch("wingman.instance.is_process_alive", return_value=True),
            patch("wingman.instance.read_pid", return_value=42),
            patch("wingman.instance.is_service_registered", return_value=True),
            patch(
                "wingman.instance.derive_netbird_runtime",
                return_value=_mock_runtime(tmp_path, "office"),
            ),
        ):
            up(
                name="office",
                management_url="https://mgmt.example.com",
                setup_key="KEY123",
            )

        captured = capsys.readouterr()
        assert "already running" in captured.out

    def test_running_but_logged_out_reconnects(self, tmp_path: Path, capsys) -> None:
        from wingman.instance import up

        platform = _mock_platform(tmp_path)
        ensure_instance_dir(tmp_path, "office")
        meta = InstanceMetadata(
            "office",
            "https://self.hosted",
            "unix:///x.sock",
            "wt7",
            42,
            "t",
            service_registered=True,
        )
        write_metadata(tmp_path, meta)
        mock_up = MagicMock(return_value=MagicMock(returncode=0))
        mock_start = MagicMock()

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.is_service_active", return_value=True),
            patch("wingman.instance.is_service_registered", return_value=True),
            patch(
                "wingman.instance.run_status_json",
                return_value=MagicMock(
                    returncode=0, stdout="Daemon status: NeedsLogin\n\nRun UP...\n"
                ),
            ),
            patch("wingman.instance.run_up", mock_up),
            patch("wingman.instance.start_service", mock_start),
            patch(
                "wingman.instance.derive_netbird_runtime",
                return_value=_mock_runtime(tmp_path, "office"),
            ),
        ):
            up(name="office", management_url="https://api.netbird.io:443")

        # Reconnects through the existing daemon, with the instance's own settings
        mock_start.assert_not_called()
        mock_up.assert_called_once()
        args = mock_up.call_args.args
        assert args[1] == "unix:///x.sock"
        assert args[2] == "https://self.hosted"
        assert args[4] == "wt7"
        captured = capsys.readouterr()
        assert "not connected" in captured.out
        assert "already running" not in captured.out

    def test_running_but_logged_out_login_fails(self, tmp_path: Path) -> None:
        import typer

        from wingman.instance import up

        platform = _mock_platform(tmp_path)
        ensure_instance_dir(tmp_path, "office")
        meta = InstanceMetadata(
            "office", "url", "addr", "wt7", 42, "t", service_registered=True
        )
        write_metadata(tmp_path, meta)

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.is_service_active", return_value=True),
            patch("wingman.instance.is_service_registered", return_value=True),
            patch("wingman.instance._instance_connected", return_value=False),
            patch(
                "wingman.instance.run_up",
                return_value=MagicMock(returncode=1, stderr="login failed"),
            ),
            patch(
                "wingman.instance.derive_netbird_runtime",
                return_value=_mock_runtime(tmp_path, "office"),
            ),
            pytest.raises(typer.Exit),
        ):
            up(name="office", management_url="url")

    def test_already_running_registers_missing_service(
        self, tmp_path: Path, capsys
    ) -> None:
        from wingman.instance import up

        platform = _mock_platform(tmp_path)
        ensure_instance_dir(tmp_path, "office")
        write_pid(tmp_path, "office", 42)
        meta = InstanceMetadata(
            "office", "url", "addr", "wt7", 42, "t", service_registered=False
        )
        write_metadata(tmp_path, meta)
        mock_register = MagicMock()

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.is_service_active", return_value=False),
            patch("wingman.instance._instance_connected", return_value=True),
            patch("wingman.instance.is_process_alive", return_value=True),
            patch("wingman.instance.read_pid", return_value=42),
            patch("wingman.instance.is_service_registered", return_value=False),
            patch(
                "wingman.instance.derive_netbird_runtime",
                return_value=_mock_runtime(tmp_path, "office"),
            ),
            patch("wingman.instance.register_service", mock_register),
        ):
            up(
                name="office",
                management_url="https://mgmt.example.com",
                setup_key="KEY123",
            )

        mock_register.assert_called_once()
        captured = capsys.readouterr()
        assert "already running" in captured.out
        updated = read_metadata(tmp_path, "office")
        assert updated is not None
        assert updated.service_registered is True

    def test_registers_service_on_up(self, tmp_path: Path) -> None:
        from wingman.instance import up

        platform = _mock_platform(tmp_path)
        mock_register = MagicMock()
        mock_run_up = MagicMock(
            return_value=MagicMock(returncode=0, stdout="Connected")
        )

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.start_daemon", return_value=42),
            patch("wingman.instance.read_pid", return_value=None),
            patch("wingman.instance.is_service_active", return_value=False),
            patch("wingman.instance.start_service", return_value=True),
            patch("wingman.instance._wait_daemon_ready", return_value=True),
            patch("wingman.instance.service_main_pid", return_value=42),
            patch("wingman.instance.run_up", mock_run_up),
            patch(
                "wingman.instance.derive_daemon_addr",
                return_value="tcp://127.0.0.1:52200",
            ),
            patch("wingman.instance.derive_interface_name", return_value="wt7"),
            patch(
                "wingman.instance.derive_netbird_runtime",
                return_value=_mock_runtime(tmp_path, "office"),
            ),
            patch("wingman.instance.register_service", mock_register),
        ):
            up(
                name="office",
                management_url="https://mgmt.example.com",
                setup_key="KEY123",
            )

        mock_register.assert_called_once_with(
            name="office",
            netbird_bin="netbird",
            config_path=tmp_path / "office" / "config.json",
            daemon_addr="tcp://127.0.0.1:52200",
            log_file=tmp_path / "office" / "daemon.log",
            env={"WINGMAN_TEST_ENV": "daemon"},
        )
        assert mock_run_up.call_args.kwargs["env"] == {"WINGMAN_TEST_ENV": "client"}

        metadata = read_metadata(tmp_path, "office")
        assert metadata is not None
        assert metadata.service_registered is True


class TestDown:
    def test_stops_instance(self, tmp_path: Path) -> None:
        from wingman.instance import down

        platform = _mock_platform(tmp_path)
        ensure_instance_dir(tmp_path, "office")
        meta = InstanceMetadata(
            "office", "url", "tcp://127.0.0.1:52200", "wt7", 42, "t"
        )
        write_metadata(tmp_path, meta)
        write_pid(tmp_path, "office", 42)

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.is_service_active", return_value=False),
            patch("wingman.instance.read_pid", return_value=42),
            patch("wingman.instance.is_process_alive", return_value=True),
            patch("wingman.instance.run_down", return_value=MagicMock(returncode=0)),
            patch("wingman.instance.stop_daemon"),
            patch("wingman.instance.unregister_service"),
        ):
            down("office")

    def test_not_found(self, tmp_path: Path) -> None:
        import typer

        from wingman.instance import down

        platform = _mock_platform(tmp_path)

        with patch("wingman.instance.get_platform_config", return_value=platform):
            try:
                down("nonexistent")
                raise AssertionError("Should have raised typer.Exit")
            except (SystemExit, typer.Exit):
                pass

    def test_unregisters_service_on_down(self, tmp_path: Path) -> None:
        from wingman.instance import down

        platform = _mock_platform(tmp_path)
        ensure_instance_dir(tmp_path, "office")
        meta = InstanceMetadata(
            "office",
            "url",
            "tcp://127.0.0.1:52200",
            "wt7",
            42,
            "t",
            service_registered=True,
        )
        write_metadata(tmp_path, meta)
        write_pid(tmp_path, "office", 42)
        mock_unregister = MagicMock()

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.is_service_active", return_value=False),
            patch("wingman.instance.read_pid", return_value=42),
            patch("wingman.instance.is_process_alive", return_value=True),
            patch("wingman.instance.run_down", return_value=MagicMock(returncode=0)),
            patch("wingman.instance.stop_daemon"),
            patch("wingman.instance.unregister_service", mock_unregister),
        ):
            down("office")

        mock_unregister.assert_called_once_with("office")

    def test_stops_systemd_service_when_active(self, tmp_path: Path) -> None:
        from wingman.instance import down

        platform = _mock_platform(tmp_path)
        ensure_instance_dir(tmp_path, "office")
        meta = InstanceMetadata(
            "office",
            "url",
            "unix:///tmp/office.sock",
            "wt7",
            0,
            "t",
            service_registered=True,
        )
        write_metadata(tmp_path, meta)
        mock_stop_service = MagicMock()
        mock_stop_daemon = MagicMock()

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.is_service_active", return_value=True),
            patch("wingman.instance.read_pid", return_value=None),
            patch("wingman.instance.run_down", return_value=MagicMock(returncode=0)),
            patch("wingman.instance.stop_service", mock_stop_service),
            patch("wingman.instance.stop_daemon", mock_stop_daemon),
            patch("wingman.instance.unregister_service"),
        ):
            down("office")

        mock_stop_service.assert_called_once_with("office")
        mock_stop_daemon.assert_not_called()  # no supervised PID to kill

    def test_unregisters_service_on_stale_pid(self, tmp_path: Path) -> None:
        from wingman.instance import down

        platform = _mock_platform(tmp_path)
        ensure_instance_dir(tmp_path, "office")
        meta = InstanceMetadata(
            "office",
            "url",
            "tcp://127.0.0.1:52200",
            "wt7",
            42,
            "t",
            service_registered=True,
        )
        write_metadata(tmp_path, meta)
        write_pid(tmp_path, "office", 42)
        mock_unregister = MagicMock()

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
            patch("wingman.instance.is_service_active", return_value=False),
            patch("wingman.instance.read_pid", return_value=42),
            patch("wingman.instance.is_process_alive", return_value=False),
            patch("wingman.instance.run_down", return_value=MagicMock(returncode=0)),
            patch("wingman.instance.unregister_service", mock_unregister),
        ):
            down("office")

        mock_unregister.assert_called_once_with("office")


class TestListAll:
    def test_no_instances(self, tmp_path: Path, capsys) -> None:
        from wingman.instance import list_all

        platform = _mock_platform(tmp_path)

        with patch("wingman.instance.get_platform_config", return_value=platform):
            list_all()

        captured = capsys.readouterr()
        assert "No instances found" in captured.out

    def test_shows_persistent_label(self, tmp_path: Path, capsys) -> None:
        from wingman.instance import list_all

        platform = _mock_platform(tmp_path)
        ensure_instance_dir(tmp_path, "office")
        meta = InstanceMetadata(
            "office", "url", "addr", "wt7", 42, "t", service_registered=True
        )
        write_metadata(tmp_path, meta)
        write_pid(tmp_path, "office", 42)

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.is_service_active", return_value=False),
            patch("wingman.instance.is_process_alive", return_value=True),
            patch("wingman.instance.is_service_registered", return_value=True),
        ):
            list_all()

        captured = capsys.readouterr()
        assert "office: running (persistent)" in captured.out

    def test_systemd_active_counts_as_running_without_pid(
        self, tmp_path: Path, capsys
    ) -> None:
        from wingman.instance import list_all

        platform = _mock_platform(tmp_path)
        ensure_instance_dir(tmp_path, "office")
        meta = InstanceMetadata(
            "office",
            "url",
            "unix:///tmp/office.sock",
            "wt7",
            0,
            "t",
            service_registered=True,
        )
        write_metadata(tmp_path, meta)
        # No PID file — systemd owns the process.
        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.is_service_active", return_value=True),
            patch("wingman.instance.is_service_registered", return_value=True),
        ):
            list_all()

        captured = capsys.readouterr()
        assert "office: running (persistent)" in captured.out

    def test_shows_running_without_persistent(self, tmp_path: Path, capsys) -> None:
        from wingman.instance import list_all

        platform = _mock_platform(tmp_path)
        ensure_instance_dir(tmp_path, "office")
        meta = InstanceMetadata(
            "office", "url", "addr", "wt7", 42, "t", service_registered=False
        )
        write_metadata(tmp_path, meta)
        write_pid(tmp_path, "office", 42)

        with (
            patch("wingman.instance.get_platform_config", return_value=platform),
            patch("wingman.instance.is_service_active", return_value=False),
            patch("wingman.instance.is_process_alive", return_value=True),
            patch("wingman.instance.is_service_registered", return_value=False),
        ):
            list_all()

        captured = capsys.readouterr()
        assert "office: running" in captured.out
        assert "persistent" not in captured.out


class TestParsePeerLines:
    def test_parses_name_and_status(self) -> None:
        from wingman.instance import _parse_peer_lines

        detail = """Peers detail:
 lynx.netbird.cloud:
  NetBird IP: 100.64.135.69
  Status: Connected
 cubert.netbird.cloud:
  NetBird IP: 100.64.18.8
  Status: Idle
"""
        assert _parse_peer_lines(detail) == [
            ("lynx", "Connected", "100.64.135.69"),
            ("cubert", "Idle", "100.64.18.8"),
        ]

    def test_domain_agnostic_short_name(self) -> None:
        from wingman.instance import _parse_peer_lines

        detail = " host-a.netbird.example.com:\n  Status: Connected\n"
        assert _parse_peer_lines(detail) == [("host-a", "Connected", None)]

    def test_ip_absent_when_block_omits_it(self) -> None:
        from wingman.instance import _parse_peer_lines

        detail = " host-a.netbird.cloud:\n  Status: Connected\n"
        assert _parse_peer_lines(detail) == [("host-a", "Connected", None)]

    def test_no_peers(self) -> None:
        from wingman.instance import _parse_peer_lines

        assert _parse_peer_lines("Peers count: 0/0 Connected\n") == []


class TestParseSelfIdentity:
    def test_parses_name_and_strips_cidr(self) -> None:
        from wingman.instance import _parse_self_identity

        status = (
            "Profile: personal\n"
            "FQDN: ice-cubed-155-250.netbird.cloud\n"
            "NetBird IP: 100.81.155.250/16\n"
            "Peers count: 2/3 Connected\n"
        )
        assert _parse_self_identity(status) == ("ice-cubed-155-250", "100.81.155.250")

    def test_missing_fields_are_none(self) -> None:
        from wingman.instance import _parse_self_identity

        assert _parse_self_identity("Management: Connected\n") == (None, None)

    def test_ignores_indented_peer_ip_lines(self) -> None:
        from wingman.instance import _parse_self_identity

        # Indented "NetBird IP:" belongs to a peer block, not self.
        status = "FQDN: host.netbird.cloud\n  NetBird IP: 100.64.0.9\n"
        assert _parse_self_identity(status) == ("host", None)


class TestPeerOrdering:
    def test_connected_then_connecting_then_rest(self) -> None:
        from wingman.instance import _peer_sort_key

        peers = [
            ("zeta", "Idle", None),
            ("bravo", "Connected", None),
            ("yankee", "Connecting", None),
            ("alpha", "Connected", None),
            ("mike", "Disconnected", None),
        ]
        ordered = [name for name, _status, _ip in sorted(peers, key=_peer_sort_key)]
        # Connected (alphabetical), then Connecting, then the rest (alphabetical).
        assert ordered == ["alpha", "bravo", "yankee", "mike", "zeta"]

    def test_status_colors(self) -> None:
        from wingman.instance import _STATUS_STYLE

        assert _STATUS_STYLE["connected"] == "green"
        assert _STATUS_STYLE["connecting"] == "yellow"
        # Offline statuses (Idle/Disconnected) are absent → rendered uncolored.
        assert "idle" not in _STATUS_STYLE
        assert "disconnected" not in _STATUS_STYLE


class TestRequireKernelIfaceCapability:
    def test_blocks_rootless_without_capability(self) -> None:
        import typer

        from wingman.instance import _require_kernel_iface_capability

        with (
            patch("wingman.instance.is_root", return_value=False),
            patch("wingman.instance.has_net_admin_capability", return_value=False),
        ):
            try:
                _require_kernel_iface_capability("netbird")
                raise AssertionError("expected typer.Exit")
            except typer.Exit:
                pass

    def test_allows_root(self) -> None:
        from wingman.instance import _require_kernel_iface_capability

        with patch("wingman.instance.is_root", return_value=True):
            _require_kernel_iface_capability("netbird")  # must not raise

    def test_allows_when_undeterminable(self) -> None:
        from wingman.instance import _require_kernel_iface_capability

        with (
            patch("wingman.instance.is_root", return_value=False),
            patch("wingman.instance.has_net_admin_capability", return_value=None),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
        ):
            _require_kernel_iface_capability("netbird")  # must not raise


class TestWarnDnsUnavailable:
    def test_warns_when_polkit_unauthorized(self, capsys) -> None:
        from wingman.instance import _warn_dns_unavailable

        with (
            patch("wingman.instance.is_root", return_value=False),
            patch("wingman.instance.resolved_dns_authorized", return_value=False),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
        ):
            _warn_dns_unavailable("netbird")  # must not raise — warning only

        err = capsys.readouterr().err
        assert "polkit" in err
        assert "resolve1.set-" in err
        assert "setcap" not in err  # bind capability is fine

    def test_warns_when_bind_capability_missing(self, capsys) -> None:
        from wingman.instance import _warn_dns_unavailable

        with (
            patch("wingman.instance.is_root", return_value=False),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=False),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
        ):
            _warn_dns_unavailable("netbird")

        err = capsys.readouterr().err
        assert "cap_net_bind_service" in err
        assert "port 53" in err
        assert "polkit" not in err  # polkit is fine

    def test_warns_about_both(self, capsys) -> None:
        from wingman.instance import _warn_dns_unavailable

        with (
            patch("wingman.instance.is_root", return_value=False),
            patch("wingman.instance.resolved_dns_authorized", return_value=False),
            patch("wingman.instance.has_net_bind_capability", return_value=False),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
        ):
            _warn_dns_unavailable("netbird")

        err = capsys.readouterr().err
        assert "polkit" in err
        assert "cap_net_bind_service" in err

    def test_silent_when_both_ok(self, capsys) -> None:
        from wingman.instance import _warn_dns_unavailable

        with (
            patch("wingman.instance.is_root", return_value=False),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="active"),
        ):
            _warn_dns_unavailable("netbird")

        assert capsys.readouterr().err == ""

    def test_silent_when_undeterminable(self, capsys) -> None:
        from wingman.instance import _warn_dns_unavailable

        # None (e.g. no getcap/pkcheck) is not treated as missing.
        with (
            patch("wingman.instance.is_root", return_value=False),
            patch("wingman.instance.resolved_dns_authorized", return_value=None),
            patch("wingman.instance.has_net_bind_capability", return_value=None),
            patch("wingman.instance.resolved_dns_state", return_value=None),
        ):
            _warn_dns_unavailable("netbird")

        assert capsys.readouterr().err == ""

    def test_silent_for_root(self, capsys) -> None:
        from wingman.instance import _warn_dns_unavailable

        # Root bypasses polkit and binds 53 fine — never probe, never warn.
        with (
            patch("wingman.instance.is_root", return_value=True),
            patch(
                "wingman.instance.resolved_dns_authorized",
                side_effect=AssertionError("should not probe as root"),
            ),
            patch(
                "wingman.instance.has_net_bind_capability",
                side_effect=AssertionError("should not probe as root"),
            ),
            patch(
                "wingman.instance.resolved_dns_state",
                side_effect=AssertionError("should not probe as root"),
            ),
        ):
            _warn_dns_unavailable("netbird")

        assert capsys.readouterr().err == ""

    def test_warns_when_resolved_inactive(self, capsys) -> None:
        from wingman.instance import _warn_dns_unavailable

        # The grants are fine, but without resolved a rootless daemon has no
        # way to install DNS at all — the case a NetworkManager-only host hits.
        with (
            patch("wingman.instance.is_root", return_value=False),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="inactive"),
        ):
            _warn_dns_unavailable("netbird")

        err = capsys.readouterr().err
        assert "systemd-resolved is not running" in err
        assert "systemctl enable --now systemd-resolved" in err
        assert "stub-resolv.conf" in err
        assert "polkit" not in err
        assert "setcap" not in err

    def test_warns_when_resolv_conf_unmanaged(self, capsys) -> None:
        from wingman.instance import _warn_dns_unavailable

        with (
            patch("wingman.instance.is_root", return_value=False),
            patch("wingman.instance.resolved_dns_authorized", return_value=True),
            patch("wingman.instance.has_net_bind_capability", return_value=True),
            patch("wingman.instance.resolved_dns_state", return_value="unmanaged"),
        ):
            _warn_dns_unavailable("netbird")

        err = capsys.readouterr().err
        assert "not its stub" in err
        assert "stub-resolv.conf" in err
        assert "enable --now" not in err  # it's running; only the symlink is off


class TestParsePeerLinesJson:
    def test_parses_self_and_peers(self) -> None:
        from wingman.instance import _parse_peer_lines_json

        json_data = (
            '{"fqdn":"ice-cubed.netbird.cloud",'
            '"netbirdIp":"100.64.223.240/16",'
            '"peers":{"details":['
            '{"fqdn":"lynx.netbird.cloud","status":"Connected",'
            '"netbirdIp":"100.64.135.69",'
            '"lastWireguardHandshake":"2025-09-13T10:29:30Z"},'
            '{"fqdn":"cubert.netbird.cloud","status":"Idle",'
            '"netbirdIp":"100.64.18.8",'
            '"lastWireguardHandshake":""}'
            "]}}"
        )
        self_entry, peers = _parse_peer_lines_json(json_data)
        assert self_entry is not None
        assert self_entry[0] == "ice-cubed"
        assert self_entry[1] == "100.64.223.240"
        assert self_entry[2] == "Now"
        assert len(peers) == 2
        # Connected peer (lynx)
        assert peers[0][0] == "lynx"
        assert peers[0][1] == "Connected"
        assert peers[0][2] == "100.64.135.69"
        assert "ago" in peers[0][3]
        # Idle peer (cubert) with no handshake
        assert peers[1][0] == "cubert"
        assert peers[1][1] == "Idle"
        assert peers[1][2] == "100.64.18.8"
        assert peers[1][3] == "Never"

    def test_handles_missing_peers_key(self) -> None:
        from wingman.instance import _parse_peer_lines_json

        _, peers = _parse_peer_lines_json("{}")
        assert peers == []
        _, peers = _parse_peer_lines_json('{"peers":{}}')
        assert peers == []
        _, peers = _parse_peer_lines_json('{"peers":{"details":[]}}')
        assert peers == []

    def test_handles_null_peers_and_details(self) -> None:
        # netbird emits "details": null for an instance with no peers.
        from wingman.instance import _parse_peer_lines_json

        _, peers = _parse_peer_lines_json('{"peers":{"details":null}}')
        assert peers == []
        _, peers = _parse_peer_lines_json('{"peers":null}')
        assert peers == []

    def test_handles_invalid_json(self) -> None:
        from wingman.instance import _parse_peer_lines_json

        self_entry, peers = _parse_peer_lines_json("not json")
        assert self_entry is None
        assert peers == []
        _, peers = _parse_peer_lines_json("")
        assert peers == []

    def test_omits_ip_when_absent(self) -> None:
        from wingman.instance import _parse_peer_lines_json

        json_data = (
            '{"fqdn":"self.netbird.cloud",'
            '"netbirdIp":"100.64.0.1",'
            '"peers":{"details":['
            '{"fqdn":"host.netbird.cloud","status":"Connected",'
            '"lastWireguardHandshake":"2025-09-13T10:29:30Z"}'
            "]}}"
        )
        _, peers = _parse_peer_lines_json(json_data)
        assert len(peers) == 1
        assert peers[0][2] is None

    def test_zero_handshake_is_never(self) -> None:
        from wingman.instance import _parse_peer_lines_json

        json_data = (
            '{"fqdn":"self.netbird.cloud",'
            '"netbirdIp":"100.64.0.2",'
            '"peers":{"details":['
            '{"fqdn":"host.netbird.cloud","status":"Idle",'
            '"netbirdIp":"100.64.0.1",'
            '"lastWireguardHandshake":"0001-01-01T00:00:00Z"}'
            "]}}"
        )
        _, peers = _parse_peer_lines_json(json_data)
        assert peers[0][3] == "Never"

    def test_last_seen_records_and_falls_back(self) -> None:
        from wingman.instance import _parse_peer_lines_json

        def status(handshake: str) -> str:
            return (
                '{"fqdn":"self.netbird.cloud","peers":{"details":['
                '{"fqdn":"host.netbird.cloud","status":"Idle",'
                '"publicKey":"KEY","lastWireguardHandshake":"' + handshake + '"}'
                "]}}"
            )

        record: dict[str, str] = {}
        _parse_peer_lines_json(status("2025-09-13T10:29:30Z"), record)
        assert record == {"KEY": "2025-09-13T10:29:30+00:00"}

        # Daemon restarted: NetBird forgot the handshake, the record didn't.
        _, peers = _parse_peer_lines_json(status("0001-01-01T00:00:00Z"), record)
        assert peers[0][3].endswith("ago")
        assert record == {"KEY": "2025-09-13T10:29:30+00:00"}

        # An older handshake never overwrites a newer one.
        _parse_peer_lines_json(status("2025-09-01T00:00:00Z"), record)
        assert record == {"KEY": "2025-09-13T10:29:30+00:00"}

    def test_last_seen_round_trip(self, tmp_path: Path) -> None:
        from wingman.config import read_last_seen, write_last_seen

        (tmp_path / "work").mkdir()
        assert read_last_seen(tmp_path, "work") == {}
        write_last_seen(tmp_path, "work", {"KEY": "2025-09-13T10:29:30+00:00"})
        assert read_last_seen(tmp_path, "work") == {"KEY": "2025-09-13T10:29:30+00:00"}
        (tmp_path / "work" / "last_seen.json").write_text("garbage")
        assert read_last_seen(tmp_path, "work") == {}

    def test_sorts_connected_first(self) -> None:
        from wingman.instance import _peer_sort_key

        # Verify the existing sort key still works with 4-tuple peers.
        peers: list[tuple[str, str, str | None, str]] = [
            ("zeta", "Idle", "100.64.0.5", "Never"),
            ("bravo", "Connected", "100.64.0.2", "1m ago"),
            ("yankee", "Connecting", "100.64.0.3", "30s ago"),
        ]
        # Filter out connected (shown as self) — the remaining should sort
        # connecting before idle.
        others = [p for p in peers if p[1] != "Connected"]
        ordered = sorted(others, key=_peer_sort_key)
        assert ordered[0][0] == "yankee"
        assert ordered[1][0] == "zeta"


class TestFqdnCollisions:
    def test_peer_fqdns_lowercases_and_skips_blank(self) -> None:
        from wingman.instance import _peer_fqdns

        data = json.dumps(
            {"peers": {"details": [{"fqdn": "Design-Desktop.netbird.cloud"}, {}]}}
        )
        assert _peer_fqdns(data) == {"design-desktop.netbird.cloud"}
        assert _peer_fqdns("not json") == set()
        assert _peer_fqdns('{"peers":null}') == set()

    def test_finds_names_shared_across_instances(self) -> None:
        from wingman.instance import _find_fqdn_collisions

        collisions = _find_fqdn_collisions(
            {
                "work": {"design-desktop.netbird.cloud", "lab-top.netbird.cloud"},
                "personal": {"design-desktop.netbird.cloud", "spi-xi.netbird.cloud"},
            }
        )
        assert collisions == {"design-desktop.netbird.cloud": ["personal", "work"]}

    def test_warning_names_collision_and_fix(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from wingman.instance import _warn_fqdn_collisions

        _warn_fqdn_collisions({"design-desktop.netbird.cloud": ["personal", "work"]})
        err = capsys.readouterr().err
        assert "design-desktop.netbird.cloud  (personal, work)" in err
        assert "DNS domain" in err

    def test_no_warning_without_collisions(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from wingman.instance import _warn_fqdn_collisions

        _warn_fqdn_collisions({})
        assert capsys.readouterr().err == ""


class TestInstanceConnected:
    def _check(self, returncode: int, stdout: str) -> bool:
        from wingman.instance import _instance_connected

        with patch(
            "wingman.instance.run_status_json",
            return_value=MagicMock(returncode=returncode, stdout=stdout),
        ):
            return _instance_connected("netbird", "addr", {})

    def test_connected(self) -> None:
        assert self._check(0, json.dumps({"management": {"connected": True}}))

    def test_management_disconnected(self) -> None:
        assert not self._check(0, json.dumps({"management": {"connected": False}}))

    def test_needs_login_banner_is_not_json(self) -> None:
        assert not self._check(0, "Daemon status: NeedsLogin\n\nRun UP command\n")

    def test_daemon_unreachable(self) -> None:
        assert not self._check(1, "")

    def test_null_management(self) -> None:
        assert not self._check(0, json.dumps({"management": None}))


class TestClientEnv:
    """Every CLI call against an instance runs with that instance's client env."""

    CLIENT_ENV: ClassVar[dict[str, str]] = {"WINGMAN_TEST_ENV": "client"}

    def test_instance_connected(self) -> None:
        from wingman.instance import _instance_connected

        with patch(
            "wingman.instance.run_status_json", return_value=MagicMock(returncode=1)
        ) as mock_status:
            _instance_connected("netbird", "addr", self.CLIENT_ENV)

        assert mock_status.call_args.kwargs["env"] == self.CLIENT_ENV

    def test_start_polls_with_client_env(self, tmp_path: Path) -> None:
        from wingman.instance import _start_instance_daemon

        with (
            patch("wingman.instance.register_service") as mock_register,
            patch("wingman.instance.start_service", return_value=True),
            patch("wingman.instance.service_main_pid", return_value=42),
            patch("wingman.instance.time.sleep"),
            patch(
                "wingman.instance.run_status", return_value=MagicMock(returncode=0)
            ) as mock_status,
        ):
            _start_instance_daemon(
                name="office",
                netbird_bin="netbird",
                runtime=_mock_runtime(tmp_path, "office"),
                daemon_addr="addr",
                log_file=tmp_path / "daemon.log",
                platform=_mock_platform(tmp_path),
            )

        assert mock_status.call_args.kwargs["env"] == self.CLIENT_ENV
        assert mock_register.call_args.kwargs["env"] == {"WINGMAN_TEST_ENV": "daemon"}

    @pytest.mark.parametrize(
        ("command", "netbird_call", "running"),
        [
            ("down", "run_down", True),
            ("down", "run_down", False),
            ("status", "run_status", True),
            ("peers", "run_status_json", True),
        ],
    )
    def test_command_derives_env_from_instance_dir(
        self, tmp_path: Path, command: str, netbird_call: str, running: bool
    ) -> None:
        from wingman import instance

        ensure_instance_dir(tmp_path, "office")
        write_metadata(
            tmp_path, InstanceMetadata("office", "url", "addr", "wt7", 42, "t")
        )
        netbird_result = MagicMock(returncode=0, stdout="{}", stderr="")

        with (
            patch(
                "wingman.instance.get_platform_config",
                return_value=_mock_platform(tmp_path),
            ),
            patch("wingman.instance.find_netbird_bin", return_value="netbird"),
            patch("wingman.instance.is_service_active", return_value=running),
            patch("wingman.instance.stop_service"),
            patch("wingman.instance.unregister_service"),
            patch(
                "wingman.instance.derive_netbird_runtime",
                return_value=_mock_runtime(tmp_path, "office"),
            ) as mock_derive,
            patch(
                f"wingman.instance.{netbird_call}", return_value=netbird_result
            ) as mock_call,
        ):
            getattr(instance, command)("office")

        mock_derive.assert_called_once_with(tmp_path / "office")
        assert mock_call.call_args.kwargs["env"] == self.CLIENT_ENV


class TestPeersAcrossInstances:
    def test_dns_domain_strips_host_label(self) -> None:
        from wingman.instance import _dns_domain

        assert _dns_domain('{"fqdn":"design-desktop.softek.cloud"}') == "softek.cloud"
        assert _dns_domain('{"fqdn":"bare"}') is None
        assert _dns_domain("{}") is None
        assert _dns_domain("not json") is None

    def test_groups_shared_machines_first_then_each_instance(self) -> None:
        from wingman.instance import _InstancePeers, _peer_groups

        def inst(name: str, peers: list[tuple[str, str]]) -> _InstancePeers:
            rows = [(p, status, None, "Never") for p, status in peers]
            return _InstancePeers(
                name, None, ("design-desktop", None, "Now"), rows, set()
            )

        personal = inst("personal", [("Cubert", "Idle"), ("spi-xi", "Connected")])
        work = inst(
            "work",
            [("lynx", "Idle"), ("cubert", "Connected"), ("lab-top", "Connected")],
        )
        groups = _peer_groups([personal, work])

        names = [[name for name, _ in group] for group in groups]
        # Hostnames match case-insensitively; self sorts first, then by best status.
        assert names == [["design-desktop", "Cubert"], ["spi-xi"], ["lab-top", "lynx"]]
        _, cubert = groups[0][1]
        assert [peer[1] for peer in cubert] == ["Idle", "Connected"]
        _, spi = groups[1][0]
        assert spi[1] is None
