from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def find_netbird_bin() -> str:
    bin_path = os.environ.get("WINGMAN_NETBIRD_BIN", "netbird")
    if bin_path != "netbird":
        if not shutil.which(bin_path):
            msg = (
                f"netbird binary not found at '{bin_path}'"
                " (set via WINGMAN_NETBIRD_BIN)."
            )
            raise FileNotFoundError(msg)
    elif shutil.which("netbird") is None:
        msg = "netbird not found on PATH. Install NetBird or set WINGMAN_NETBIRD_BIN."
        raise FileNotFoundError(msg)
    return bin_path


def _has_file_capability(netbird_bin: str, cap: str) -> bool | None:
    """Whether the netbird binary carries `cap` as a file capability.

    Returns None when it can't be determined (e.g. `getcap` is unavailable), so
    callers can choose not to act on an unknown rather than guessing wrong.
    """
    getcap = shutil.which("getcap")
    if getcap is None:
        return None
    target = shutil.which(netbird_bin) or netbird_bin
    result = subprocess.run(
        [getcap, target], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        return None
    return cap in result.stdout.lower()


def has_net_admin_capability(netbird_bin: str) -> bool | None:
    """Whether netbird carries CAP_NET_ADMIN — lets a non-root daemon create the
    WireGuard interface."""
    return _has_file_capability(netbird_bin, "cap_net_admin")


def has_net_bind_capability(netbird_bin: str) -> bool | None:
    """Whether netbird carries CAP_NET_BIND_SERVICE — lets a non-root daemon bind
    its DNS resolver to privileged port 53 on the interface, which is where
    systemd-resolved sends queries. Without it the resolver falls back to a high
    port (5053) that resolved never queries, so name resolution fails."""
    return _has_file_capability(netbird_bin, "cap_net_bind_service")


def _merge_env(env: Mapping[str, str]) -> dict[str, str] | None:
    """`env` on top of ours; None, meaning "inherit" to subprocess, when empty."""
    return {**os.environ, **env} if env else None


def run_service(
    netbird_bin: str,
    config_path: Path,
    daemon_addr: str,
    log_file: Path,
    *,
    env: Mapping[str, str],
) -> subprocess.Popen[Any]:
    cmd = [
        netbird_bin,
        "service",
        "run",
        "--config",
        str(config_path),
        "--daemon-addr",
        daemon_addr,
        "--log-file",
        str(log_file),
    ]

    log_handle = open(log_file, "w")  # noqa: SIM115
    kwargs: dict[str, Any] = {
        "stdout": log_handle,
        "stderr": log_handle,
        "env": _merge_env(env),
    }

    if sys.platform == "win32":
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        DETACHED_PROCESS = 0x00000008
        kwargs["creationflags"] = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True

    return subprocess.Popen(cmd, **kwargs)


def run_up(
    netbird_bin: str,
    daemon_addr: str,
    management_url: str,
    setup_key: str | None = None,
    interface_name: str | None = None,
    profile: str | None = None,
    *,
    env: Mapping[str, str],
) -> subprocess.CompletedProcess[str]:
    cmd = [
        netbird_bin,
        "up",
        "--daemon-addr",
        daemon_addr,
        "--management-url",
        management_url,
    ]
    if setup_key:
        cmd += ["--setup-key", setup_key]
    if interface_name:
        cmd += ["--interface-name", interface_name]
    # NetBird 0.72+ selects a named profile; without --profile the client falls
    # back to the user's *default* active profile (in ~/.config/netbird), which
    # does not exist inside the instance's isolated NB_STATE_DIR. Pass both the
    # profile and the runtime env so the client and daemon agree on the state.
    if profile:
        cmd += ["--profile", profile]
    run_env = _merge_env(env)
    if setup_key:
        return subprocess.run(
            cmd, capture_output=True, text=True, check=False, env=run_env
        )
    # No setup key = interactive OAuth flow, let user see output
    return subprocess.run(cmd, text=True, check=False, env=run_env)


def run_down(
    netbird_bin: str,
    daemon_addr: str,
    *,
    env: Mapping[str, str],
) -> subprocess.CompletedProcess[str]:
    cmd = [netbird_bin, "down", "--daemon-addr", daemon_addr]
    return subprocess.run(
        cmd, capture_output=True, text=True, check=False, env=_merge_env(env)
    )


def run_status(
    netbird_bin: str,
    daemon_addr: str,
    detail: bool = False,
    *,
    env: Mapping[str, str],
) -> subprocess.CompletedProcess[str]:
    cmd = [netbird_bin, "status", "--daemon-addr", daemon_addr]
    if detail:
        cmd.append("--detail")
    return subprocess.run(
        cmd, capture_output=True, text=True, check=False, env=_merge_env(env)
    )


def run_status_json(
    netbird_bin: str,
    daemon_addr: str,
    *,
    env: Mapping[str, str],
) -> subprocess.CompletedProcess[str]:
    """Run `netbird status --json` and return raw stdout (caller parses JSON)."""
    cmd = [netbird_bin, "status", "--daemon-addr", daemon_addr, "--json"]
    return subprocess.run(
        cmd, capture_output=True, text=True, check=False, env=_merge_env(env)
    )
