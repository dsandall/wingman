from __future__ import annotations

import getpass
import hashlib
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from wingman.browser import find_browser_launcher, make_browser_env


@dataclass(frozen=True)
class PlatformConfig:
    config_root: Path
    interface_prefix: str


@dataclass(frozen=True)
class NetbirdRuntime:
    """How to run NetBird for one instance.

    `daemon_env` goes to `netbird service run`; `client_env` to the CLI calls
    against that daemon.
    """

    config_path: Path
    daemon_env: dict[str, str]
    client_env: dict[str, str]


def _is_root() -> bool:
    if hasattr(os, "getuid"):
        return os.getuid() == 0  # type: ignore[attr-defined]
    return False


def is_root() -> bool:
    """Public accessor for root/elevated status (platform branching lives here)."""
    return _is_root()


def get_platform_config() -> PlatformConfig:
    override = os.environ.get("WINGMAN_CONFIG_DIR")
    if override:
        config_root = Path(override)
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        config_root = Path(appdata if appdata else str(Path.home())) / "wingman"
    else:
        config_root = Path.home() / ".config" / "wingman"

    interface_prefix = "utun" if sys.platform == "darwin" else "wt"

    return PlatformConfig(config_root=config_root, interface_prefix=interface_prefix)


def derive_daemon_addr(name: str, config: PlatformConfig) -> str:
    if sys.platform == "win32":
        h = int(hashlib.sha256(name.encode()).hexdigest(), 16)
        port = 52160 + (h % 800)
        return f"tcp://127.0.0.1:{port}"

    if _is_root():
        return f"unix:///var/run/wingman-{name}.sock"

    sock_path = config.config_root / name / f"{name}.sock"
    return f"unix://{sock_path.as_posix()}"


def derive_interface_name(name: str, config: PlatformConfig) -> str:
    h = int(hashlib.sha256(name.encode()).hexdigest(), 16)
    index = 1 + (h % 99)
    return f"{config.interface_prefix}{index}"


def resolved_dns_authorized() -> bool | None:
    """Whether the daemon's user may configure systemd-resolved per-link DNS.

    A rootless NetBird daemon installs each instance's DNS by asking
    systemd-resolved to set the interface's DNS server/domains
    (`org.freedesktop.resolve1.set-dns-servers` et al.). polkit denies that to a
    non-root caller unless a rule grants it, and the daemon then silently fails
    to install DNS (the tunnel still comes up, but name resolution doesn't). The
    daemon runs as this process's user, so `pkcheck` against our own PID is a
    faithful proxy. Returns None when undeterminable (not Linux, no resolved, or
    `pkcheck`/resolved unavailable) so callers don't warn on a guess.
    """
    if sys.platform != "linux":
        return None
    pkcheck = shutil.which("pkcheck")
    resolvectl = shutil.which("resolvectl")
    if pkcheck is None or resolvectl is None:
        return None
    result = subprocess.run(
        [
            pkcheck,
            "--action-id",
            "org.freedesktop.resolve1.set-dns-servers",
            "--process",
            str(os.getpid()),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


def resolved_dns_state(resolv_conf: Path = Path("/etc/resolv.conf")) -> str | None:
    """Whether systemd-resolved is the host resolver a rootless daemon can use.

    A non-root NetBird daemon has exactly one way to install per-link DNS:
    handing it to systemd-resolved. It cannot rewrite /etc/resolv.conf itself,
    so on a host where NetworkManager (or a static file) owns resolv.conf the
    daemon logs `failed to apply DNS host manager update ... permission denied`
    and the tunnel comes up with no name resolution — while polkit and the
    bind capability both look fine. NetBird only picks resolved when it is
    running *and* /etc/resolv.conf is resolved's own file (the stub symlink or
    a copy naming 127.0.0.53).

    Returns "active" (resolved runs and owns resolv.conf), "unmanaged" (resolved
    runs but resolv.conf is someone else's), "inactive" (resolved not running),
    or None when undeterminable (not Linux, no systemctl) so callers don't warn
    on a guess.
    """
    if sys.platform != "linux":
        return None
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        return None
    result = subprocess.run(
        [systemctl, "is-active", "--quiet", "systemd-resolved.service"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return "inactive"
    return "active" if _resolv_conf_is_resolved(resolv_conf) else "unmanaged"


_RESOLVED_RUN_DIR = "/run/systemd/resolve/"


def _resolv_conf_is_resolved(resolv_conf: Path) -> bool:
    """True when resolv.conf is systemd-resolved's stub/full file (or a copy)."""
    # Compare link targets as POSIX strings, not resolved Paths: Path.resolve()
    # would anchor "/run/systemd/resolve" to a drive letter on Windows, and
    # the target may legitimately dangle (e.g. inside an install chroot).
    try:
        if resolv_conf.is_symlink():
            link = os.readlink(resolv_conf).replace("\\", "/")
            if link.startswith(_RESOLVED_RUN_DIR):
                return True
        target = resolv_conf.resolve().as_posix()
    except OSError:
        return False
    if target.startswith(_RESOLVED_RUN_DIR):
        return True
    try:
        content = resolv_conf.read_text()
    except OSError:
        return False
    return any(
        line.split()[:2] == ["nameserver", "127.0.0.53"]
        for line in content.splitlines()
    )


def derive_netbird_runtime(config_dir: Path) -> NetbirdRuntime:
    """Resolve netbird config path and runtime envs for an instance directory."""
    if sys.platform != "linux":
        return NetbirdRuntime(
            config_path=config_dir / "config.json", daemon_env={}, client_env={}
        )

    # Always isolate NetBird state per instance on Linux. Without this a root
    # daemon shares the default /var/lib/netbird with the system install (and
    # any other instance), inherits its active profile, and fights over that
    # profile's interface (e.g. wt0). Non-root additionally avoids /var/lib
    # permission issues.
    #
    # NB_STATE_DIR doesn't cover NetBird's per-user client config
    # (<XDG_CONFIG_HOME>/netbird): the account email it sends as login hint, and
    # the active profile. Every instance uses the same profile ID, so sharing
    # that dir sends one account's email with another's login, which the daemon
    # then rejects. A subdirectory, because programs netbird starts may write
    # their own config there too.
    env = {
        "NB_STATE_DIR": str(config_dir),
        "XDG_CONFIG_HOME": str(config_dir / "xdg-config"),
    }
    if _is_root():
        config_path = config_dir / "config.json"
    else:
        config_path = config_dir / getpass.getuser() / "personal.json"

    launcher = find_browser_launcher()
    browser_env = make_browser_env(launcher, os.environ) if launcher else {}
    return NetbirdRuntime(
        config_path=config_path, daemon_env=env, client_env={**env, **browser_env}
    )
