from __future__ import annotations

import json
import re
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import typer
from rich import box
from rich.console import Console
from rich.table import Table

from wingman.config import (
    InstanceMetadata,
    ensure_instance_dir,
    instance_dir,
    list_instances,
    read_last_seen,
    read_metadata,
    read_pid,
    remove_pid,
    seed_netbird_config,
    write_last_seen,
    write_metadata,
)
from wingman.daemon import (
    is_daemon_reachable,
    is_process_alive,
    start_daemon,
    stop_daemon,
)
from wingman.netbird import (
    find_netbird_bin,
    has_net_admin_capability,
    has_net_bind_capability,
    run_down,
    run_status,
    run_status_json,
    run_up,
)
from wingman.platform import (
    NetbirdRuntime,
    PlatformConfig,
    derive_daemon_addr,
    derive_interface_name,
    derive_netbird_runtime,
    get_platform_config,
    is_root,
    resolved_dns_authorized,
    resolved_dns_state,
)
from wingman.service import (
    is_service_active,
    is_service_registered,
    register_service,
    service_main_pid,
    start_service,
    stop_service,
    unregister_service,
)


def _require_kernel_iface_capability(netbird_bin: str) -> None:
    """Block a rootless `up` early when netbird can't create the WG interface.

    A non-root daemon needs CAP_NET_ADMIN on the netbird binary; without it the
    daemon starts but `netbird up` fails deep inside with "link add: operation
    not permitted", leaving an orphaned daemon. Fail fast with the one-time fix
    instead. Root always has the capability, and an undeterminable result (no
    `getcap`) is not treated as missing.
    """
    if is_root() or has_net_admin_capability(netbird_bin) is not False:
        return
    target = shutil.which(netbird_bin) or netbird_bin
    typer.echo(
        "netbird lacks CAP_NET_ADMIN, so a rootless daemon can't create the "
        "WireGuard interface. Grant it once (persists until netbird is "
        "upgraded):\n  sudo setcap "
        f"'cap_net_admin,cap_net_raw,cap_net_bind_service+eip' {target}\n"
        "then re-run. (The packaged install configures this for you.)",
        err=True,
    )
    raise typer.Exit(1)


def _warn_dns_unavailable(netbird_bin: str) -> None:
    """Warn (don't block) when a rootless daemon won't get working DNS.

    Rootless NetBird DNS needs systemd-resolved plus two independent grants,
    all non-fatal if absent (the tunnel still comes up — only name resolution
    breaks — so warn, don't abort like the interface capability does):

    * systemd-resolved must be running and own /etc/resolv.conf: a non-root
      daemon can't rewrite resolv.conf, so resolved is its only route to
      installing per-link DNS. On a NetworkManager-only host the daemon logs
      `failed to apply DNS host manager update ... permission denied` and
      names silently never resolve, even with the two grants below in place.
    * polkit must let the daemon register its resolver with systemd-resolved
      (org.freedesktop.resolve1.set-*); otherwise resolved ignores it entirely
      and `resolvectl status` shows "Current Scopes: none".
    * netbird needs CAP_NET_BIND_SERVICE to bind its resolver to port 53 on the
      interface — where resolved sends queries. Without it the resolver falls
      back to port 5053 and resolved's lookups get connection-refused.
    """
    if is_root():
        return
    problems: list[str] = []
    resolved_state = resolved_dns_state()
    if resolved_state == "inactive":
        problems.append(
            "  - systemd-resolved is not running; a rootless daemon can only "
            "install per-link DNS through it (it can't rewrite /etc/resolv.conf). "
            "Enable it and hand it resolv.conf:\n"
            "      sudo systemctl enable --now systemd-resolved\n"
            "      sudo ln -sf /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf"
        )
    elif resolved_state == "unmanaged":
        problems.append(
            "  - systemd-resolved is running but /etc/resolv.conf is not its stub, "
            "so NetBird won't use it. Hand it resolv.conf:\n"
            "      sudo ln -sf /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf"
        )
    if resolved_dns_authorized() is False:
        problems.append(
            "  - polkit denies systemd-resolved updates; install a rule allowing "
            "org.freedesktop.resolve1.set-* for your group (e.g. wheel):\n"
            "      /etc/polkit-1/rules.d/50-wingman-netbird-dns.rules"
        )
    if has_net_bind_capability(netbird_bin) is False:
        target = shutil.which(netbird_bin) or netbird_bin
        problems.append(
            "  - netbird can't bind DNS port 53; grant it once:\n      sudo setcap"
            f" 'cap_net_admin,cap_net_raw,cap_net_bind_service+eip' {target}"
        )
    if not problems:
        return
    typer.echo(
        "NetBird DNS / name resolution won't work for this instance (the tunnel "
        "still comes up). Fix:\n" + "\n".join(problems) + "\n"
        "(The packaged install grants the authorization rule and the capability; "
        "enabling systemd-resolved is up to the host.)",
        err=True,
    )


def _instance_running(name: str, platform: PlatformConfig) -> bool:
    """Whether the instance's daemon is up — service-managed or supervised."""
    if is_service_active(name):
        return True
    pid = read_pid(platform.config_root, name)
    return pid is not None and is_process_alive(pid)


def _derive_client_env(name: str, platform: PlatformConfig) -> dict[str, str]:
    return derive_netbird_runtime(instance_dir(platform.config_root, name)).client_env


def _instance_connected(
    netbird_bin: str, daemon_addr: str, client_env: dict[str, str]
) -> bool:
    """Whether a running daemon is actually logged in and connected.

    A live daemon says nothing about the session: it also runs while logged out
    (NeedsLogin, SessionExpired, LoginFailed) or after a `netbird down` (Idle).
    In the logged-out states `netbird status --json` prints a plain-text hint
    instead of JSON, so anything unparseable counts as not connected.
    """
    result = run_status_json(netbird_bin, daemon_addr, env=client_env)
    if result.returncode != 0:
        return False
    try:
        data = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        return False
    if not isinstance(data, dict):
        return False
    return bool((data.get("management") or {}).get("connected"))


def _wait_daemon_ready(
    netbird_bin: str,
    daemon_addr: str,
    client_env: dict[str, str],
    attempts: int = 20,
) -> bool:
    """Poll until the daemon answers on its socket — systemd start is async."""
    for _ in range(attempts):
        time.sleep(0.25)
        if run_status(netbird_bin, daemon_addr, env=client_env).returncode == 0:
            return True
    return False


def _start_instance_daemon(
    name: str,
    netbird_bin: str,
    runtime: NetbirdRuntime,
    daemon_addr: str,
    log_file,
    platform: PlatformConfig,
) -> tuple[int | None, bool]:
    """Bring the daemon up, preferring the service manager (systemd).

    Returns (pid, managed). When managed, systemd owns and supervises the
    process (no PID file). Otherwise — no service manager available (containers,
    macOS, Windows) — we supervise a daemon directly, as before.
    """
    register_service(
        name=name,
        netbird_bin=netbird_bin,
        config_path=runtime.config_path,
        daemon_addr=daemon_addr,
        log_file=log_file,
        env=runtime.daemon_env,
    )
    started = start_service(name)
    if started is None:
        pid = start_daemon(
            netbird_bin=netbird_bin,
            config_path=runtime.config_path,
            daemon_addr=daemon_addr,
            config_root=platform.config_root,
            name=name,
            log_file=log_file,
            env=runtime.daemon_env,
        )
        return pid, False

    if not started or not _wait_daemon_ready(
        netbird_bin, daemon_addr, runtime.client_env
    ):
        typer.echo(
            f"Service for '{name}' failed to start. Check the daemon log "
            f"({log_file}) or the unit status.",
            err=True,
        )
        raise typer.Exit(1)
    # systemd supervises the process now; drop any stale supervised-PID file.
    remove_pid(platform.config_root, name)
    return service_main_pid(name), True


def up(
    name: str,
    management_url: str,
    setup_key: str | None = None,
    interface_name: str | None = None,
    daemon_addr: str | None = None,
) -> None:
    netbird_bin = find_netbird_bin()
    _require_kernel_iface_capability(netbird_bin)
    _warn_dns_unavailable(netbird_bin)
    platform = get_platform_config()
    config_dir = ensure_instance_dir(platform.config_root, name)
    runtime = derive_netbird_runtime(config_dir)
    log_file = config_dir / "daemon.log"

    resolved_addr = daemon_addr or derive_daemon_addr(name, platform)
    resolved_iface = interface_name or derive_interface_name(name, platform)

    # NetBird namespaces profiles in a per-user subdir (e.g. <state>/<user>/
    # personal.json); the profile name is that file's stem. The flat root-style
    # config.json (config_path.parent == config_dir) predates profiles and needs
    # no --profile selector.
    profile = (
        runtime.config_path.stem if runtime.config_path.parent != config_dir else None
    )

    metadata = read_metadata(platform.config_root, name)
    if _instance_running(name, platform):
        if metadata is not None:
            if not is_service_registered(name):
                register_service(
                    name=name,
                    netbird_bin=netbird_bin,
                    config_path=runtime.config_path,
                    daemon_addr=metadata.daemon_addr,
                    log_file=log_file,
                    env=runtime.daemon_env,
                )
                metadata.service_registered = True
                write_metadata(platform.config_root, metadata)
            if _instance_connected(
                netbird_bin, metadata.daemon_addr, runtime.client_env
            ):
                typer.echo(f"Instance '{name}' is already running.")
                return
            # The daemon is up but the session isn't (logged out, expired, or
            # disconnected with `netbird down`). Reconnect through the daemon
            # that's already there, with the settings the instance was created
            # with, rather than reporting a dead instance as running.
            typer.echo(
                f"Instance '{name}' is running but not connected. "
                f"Connecting to {metadata.management_url}..."
            )
            result = run_up(
                netbird_bin,
                metadata.daemon_addr,
                metadata.management_url,
                setup_key,
                metadata.interface_name,
                profile=profile,
                env=runtime.client_env,
            )
            if result.returncode != 0:
                typer.echo(f"Failed to connect: {result.stderr}", err=True)
                raise typer.Exit(1)
            typer.echo(
                f"Instance '{name}' is up (interface {metadata.interface_name})."
            )
            return
        # Running without metadata — a leftover from a failed start. Tear it
        # down (service and/or supervised daemon) and start cleanly.
        typer.echo(f"Cleaning up orphaned instance '{name}'...")
        stop_service(name)
        stop_daemon(platform.config_root, name)

    pid = read_pid(platform.config_root, name)
    if pid:
        remove_pid(platform.config_root, name)

    seed_netbird_config(runtime.config_path, resolved_iface)

    typer.echo(f"Starting daemon for instance '{name}'...")
    daemon_pid, managed = _start_instance_daemon(
        name=name,
        netbird_bin=netbird_bin,
        runtime=runtime,
        daemon_addr=resolved_addr,
        log_file=log_file,
        platform=platform,
    )

    typer.echo(f"Connecting to {management_url}...")
    result = run_up(
        netbird_bin,
        resolved_addr,
        management_url,
        setup_key,
        resolved_iface,
        profile=profile,
        env=runtime.client_env,
    )
    if result.returncode != 0:
        typer.echo(f"Failed to connect: {result.stderr}", err=True)
        raise typer.Exit(1)

    metadata = InstanceMetadata(
        name=name,
        management_url=management_url,
        daemon_addr=resolved_addr,
        interface_name=resolved_iface,
        pid=daemon_pid or 0,
        created_at=datetime.now(timezone.utc).isoformat(),
        service_registered=True,
    )
    write_metadata(platform.config_root, metadata)
    where = "systemd" if managed else f"PID {daemon_pid}"
    typer.echo(f"Instance '{name}' is up ({where}, interface {resolved_iface}).")


def down(name: str) -> None:
    platform = get_platform_config()
    metadata = read_metadata(platform.config_root, name)

    if metadata is None:
        typer.echo(f"Instance '{name}' not found.", err=True)
        raise typer.Exit(1)

    netbird_bin = find_netbird_bin()
    client_env = _derive_client_env(name, platform)
    active = is_service_active(name)
    pid = read_pid(platform.config_root, name)
    supervised = pid is not None and is_process_alive(pid)

    if not active and not supervised:
        if pid is not None:
            remove_pid(platform.config_root, name)
        # best-effort disconnect
        run_down(netbird_bin, metadata.daemon_addr, env=client_env)
        unregister_service(name)
        typer.echo(f"Instance '{name}' is not running (cleaned up).")
        return

    typer.echo(f"Disconnecting instance '{name}'...")
    result = run_down(netbird_bin, metadata.daemon_addr, env=client_env)
    if result.returncode != 0:
        typer.echo(f"Warning: disconnect failed: {result.stderr}", err=True)

    if active:
        typer.echo("Stopping service...")
        stop_service(name)
    if supervised:
        typer.echo(f"Stopping daemon (PID {pid})...")
        stop_daemon(platform.config_root, name)

    unregister_service(name)
    typer.echo(f"Instance '{name}' is down.")


def status(name: str | None = None) -> None:
    platform = get_platform_config()

    if name:
        _show_instance_status(name, platform)
    else:
        instances = list_instances(platform.config_root)
        if not instances:
            typer.echo("No instances found.")
            return
        for inst_name in instances:
            _show_instance_status(inst_name, platform)


def _show_instance_status(name: str, platform: PlatformConfig) -> None:
    metadata = read_metadata(platform.config_root, name)
    if metadata is None:
        typer.echo(f"{name}: not found")
        return

    active = is_service_active(name)
    pid = None if active else read_pid(platform.config_root, name)
    alive = active or (pid is not None and is_process_alive(pid))
    reachable = not alive and is_daemon_reachable(metadata.daemon_addr)

    if alive or reachable:
        netbird_bin = find_netbird_bin()
        result = run_status(
            netbird_bin,
            metadata.daemon_addr,
            env=_derive_client_env(name, platform),
        )
        if active:
            label = "systemd"
        elif alive:
            label = f"PID {pid}"
        else:
            label = "service"
        typer.echo(f"--- {name} ({label}) ---")
        typer.echo(result.stdout or result.stderr)
    else:
        typer.echo(f"--- {name} (stopped) ---")


# A peer block in `netbird status --detail` looks like:
#   lynx.netbird.cloud:
#     NetBird IP: 100.64.135.69
#     Status: Connected
# Header = indented FQDN ending in ':'; IP and status are indented "<key>: <value>".
_PEER_HEADER_RE = re.compile(r"^\s+(\S+\.\S+):$")
_PEER_IP_RE = re.compile(r"^\s+NetBird IP:\s*(\S+)")
_PEER_STATUS_RE = re.compile(r"^\s+Status:\s*(\S+)")


def _parse_peer_lines(detail_output: str) -> list[tuple[str, str, str | None]]:
    """Extract (short_name, status, ip) triples from `netbird status --detail`.

    The IP is None when a peer block omits the "NetBird IP" line.
    """
    peers: list[tuple[str, str, str | None]] = []
    current: str | None = None
    current_ip: str | None = None
    for line in detail_output.splitlines():
        header = _PEER_HEADER_RE.match(line)
        if header:
            current = header.group(1).split(".", 1)[0]
            current_ip = None
            continue
        if current is None:
            continue
        ip = _PEER_IP_RE.match(line)
        if ip:
            current_ip = ip.group(1)
            continue
        status = _PEER_STATUS_RE.match(line)
        if status:
            peers.append((current, status.group(1), current_ip))
            current = None
            current_ip = None
    return peers


# Display ordering: this node ("self") first, then connected, then connecting,
# then the rest (NetBird reports offline/lazy peers as "Idle", others as
# "Disconnected").
_STATUS_RANK = {"self": -1, "connected": 0, "connecting": 1}
# Rich styles applied to a peer's status glyph; unlisted statuses render dim.
_STATUS_STYLE = {
    "connected": "green",
    "connecting": "yellow",
}

_console = Console()


def _peer_sort_key(
    peer: tuple[str, str, str | None, str] | tuple[str, str, str | None],
) -> tuple[int, str]:
    name = peer[0]
    status = peer[1]
    return (_STATUS_RANK.get(status.lower(), 2), name.lower())


# ---------------------------------------------------------------------------
# JSON-based peer parsing (preferred — structured, no regex fragility)
# ---------------------------------------------------------------------------

# Peer data extracted from `netbird status --json`.
# last_handshake is a human-friendly "30 seconds ago" string or "-" / "Never".
PeerInfo = tuple[str, str, str | None, str | None]


def _format_ago(dt: datetime) -> str:
    """Render a timestamp as a compact relative age like "3m 12s ago"."""
    total_seconds = int((datetime.now(timezone.utc) - dt).total_seconds())
    if total_seconds < 60:
        return f"{total_seconds}s ago"
    if total_seconds < 3600:
        mins, secs = divmod(total_seconds, 60)
        return f"{mins}m ago" if secs == 0 else f"{mins}m {secs}s ago"
    if total_seconds < 86400:
        hours, mins = total_seconds // 3600, (total_seconds % 3600) // 60
        return f"{hours}h ago" if mins == 0 else f"{hours}h {mins}m ago"
    days, hours = total_seconds // 86400, (total_seconds % 86400) // 3600
    return f"{days}d ago" if hours == 0 else f"{days}d {hours}h ago"


def _parse_handshake(raw: str | None) -> datetime | None:
    """Parse NetBird's ISO-8601 handshake time; None for empty/zero/garbage."""
    if not raw or raw.startswith("0001-01-01"):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _parse_peer_lines_json(
    json_output: str,
    last_seen: dict[str, str] | None = None,
) -> tuple[tuple[str, str | None, str] | None, list[tuple[str, str, str | None, str]]]:
    """Extract self identity and peer list from `netbird status --json`.

    Returns ``(self_name, self_ip, self_last_seen)``, ``(peers)`` where each
    peer is ``(name, status, ip, last_handshake)``.

    The JSON structure has top-level ``fqdn`` / ``netbirdIp`` for self, and
    ``output.peers.details[]`` with fields like ``fqdn``, ``status``,
    ``netbirdIp``, and ``lastWireguardHandshake`` for peers.

    ``last_seen`` is the instance's persisted record (peer key -> ISO time of
    the newest handshake wingman has observed). It is updated in place, and
    used as a fallback when NetBird reports no handshake — which it does for
    every peer after a daemon restart and for lazy/idle peers.
    """
    try:
        data = json.loads(json_output)
    except (json.JSONDecodeError, TypeError):
        return None, []

    # ------------------------------------------------------------------ self
    self_fqdn: str | None = data.get("fqdn") or None
    self_ip_raw: str | None = data.get("netbirdIp") or None
    self_ip: str | None = self_ip_raw.split("/")[0] if self_ip_raw else None
    # Self is always "Connected" (we wouldn't have a daemon without it).
    self_last_seen: str = "Now"
    self_entry: tuple[str, str | None, str] | None = (
        (self_fqdn.split(".", 1)[0], self_ip, self_last_seen) if self_fqdn else None
    )

    # ------------------------------------------------------------------- peers
    peers: list[tuple[str, str, str | None, str]] = []
    details: list[dict] = (data.get("peers") or {}).get("details") or []

    for peer in details:
        fqdn = peer.get("fqdn", "")
        name = fqdn.split(".", 1)[0] if fqdn else "unknown"
        status = peer.get("status", "Unknown")
        ip = peer.get("netbirdIp") or None

        # The WireGuard public key is the stable identity; fqdn can be renamed.
        key = peer.get("publicKey") or fqdn
        seen = _parse_handshake(peer.get("lastWireguardHandshake"))
        if last_seen is not None and key:
            recorded = _parse_handshake(last_seen.get(key))
            if seen is not None and (recorded is None or seen > recorded):
                last_seen[key] = seen.isoformat()
            elif recorded is not None:
                seen = recorded

        peers.append((name, status, ip, _format_ago(seen) if seen else "Never"))

    return self_entry, peers


# The local node's own identity comes from the non-detail `netbird status`
# summary, which carries unindented "FQDN:" and "NetBird IP:" lines (the IP is a
# CIDR like 100.81.155.250/16, so we drop the prefix length).
_SELF_FQDN_RE = re.compile(r"^FQDN:\s*(\S+)")
_SELF_IP_RE = re.compile(r"^NetBird IP:\s*(\S+)")


def _parse_self_identity(status_output: str) -> tuple[str | None, str | None]:
    """Extract this node's own (short_name, ip) from `netbird status` output."""
    name: str | None = None
    ip: str | None = None
    for line in status_output.splitlines():
        fqdn = _SELF_FQDN_RE.match(line)
        if fqdn:
            name = fqdn.group(1).split(".", 1)[0]
            continue
        addr = _SELF_IP_RE.match(line)
        if addr:
            ip = addr.group(1).split("/", 1)[0]
    return name, ip


def _peer_fqdns(json_output: str) -> set[str]:
    """Every peer FQDN (lowercased) in `netbird status --json` output."""
    try:
        data = json.loads(json_output)
    except (json.JSONDecodeError, TypeError):
        return set()
    details: list[dict] = (data.get("peers") or {}).get("details") or []
    return {p["fqdn"].lower() for p in details if p.get("fqdn")}


def _find_fqdn_collisions(fqdns: dict[str, set[str]]) -> dict[str, list[str]]:
    """Map each FQDN present in more than one instance to those instances."""
    owners: dict[str, list[str]] = {}
    for inst_name, names in fqdns.items():
        for fqdn in names:
            owners.setdefault(fqdn, []).append(inst_name)
    return {f: sorted(o) for f, o in sorted(owners.items()) if len(o) > 1}


def _warn_fqdn_collisions(collisions: dict[str, list[str]]) -> None:
    # Every instance registers its account's DNS domain with systemd-resolved,
    # which asks all of them and takes the first answer — so a name that exists
    # in two accounts resolves to either account's peer, effectively at random.
    if not collisions:
        return
    typer.echo(
        "Warning: these names exist in more than one instance, so DNS returns "
        "whichever instance answers first:",
        err=True,
    )
    for fqdn, owners in collisions.items():
        typer.echo(f"  {fqdn}  ({', '.join(owners)})", err=True)
    typer.echo(
        "  Fix: give one account its own DNS domain (NetBird dashboard > "
        "Settings > Networks > DNS domain). Until then, use the peer's IP.",
        err=True,
    )


# (name, status, ip, last_seen) for one peer, as `_parse_peer_lines_json` returns.
_Peer = tuple[str, str, str | None, str]


@dataclass
class _InstancePeers:
    """One instance's `netbird status --json`, parsed for the peers view."""

    name: str
    domain: str | None
    self_entry: tuple[str, str | None, str] | None
    peers: list[_Peer]
    fqdns: set[str]


def _dns_domain(json_output: str) -> str | None:
    """The account's DNS domain: this node's FQDN minus its first label."""
    try:
        fqdn = json.loads(json_output).get("fqdn") or ""
    except (json.JSONDecodeError, TypeError, AttributeError):
        return None
    _, _, domain = fqdn.partition(".")
    return domain or None


def _collect_instance_peers(
    name: str, platform: PlatformConfig
) -> _InstancePeers | None:
    """Fetch and parse an instance's peers; print why and return None if we can't."""
    metadata = read_metadata(platform.config_root, name)
    if metadata is None:
        typer.echo(f"{name}: not found")
        return None

    netbird_bin = find_netbird_bin()

    # Fetch JSON status for structured peer data (name, status, ip, last seen).
    json_result = run_status_json(
        netbird_bin, metadata.daemon_addr, env=_derive_client_env(name, platform)
    )
    if json_result.returncode != 0:
        typer.echo(f"--- {name} (unreachable) ---")
        return None

    last_seen = read_last_seen(platform.config_root, name)
    self_entry, peers = _parse_peer_lines_json(json_result.stdout, last_seen)
    write_last_seen(platform.config_root, name, last_seen)
    return _InstancePeers(
        name=name,
        domain=_dns_domain(json_result.stdout),
        self_entry=self_entry,
        peers=peers,
        fqdns=_peer_fqdns(json_result.stdout),
    )


# One glyph per status so a cell reads at a glance; unlisted statuses get "✕".
_STATUS_GLYPH = {"connected": "●", "connecting": "◐", "idle": "○"}
_LEGEND = "● connected  ◐ connecting  ○ idle  ✕ other  · times are last handshake"


def _members(inst: _InstancePeers) -> list[_Peer]:
    """The instance's peers plus this node itself, as status "self"."""
    if inst.self_entry is None:
        return inst.peers
    self_name, self_ip, self_last_seen = inst.self_entry
    return [(self_name, "self", self_ip, self_last_seen), *inst.peers]


def _peer_groups(
    instances: list[_InstancePeers],
) -> list[list[tuple[str, list[_Peer | None]]]]:
    """Machines grouped by which instances they're on, for one combined table.

    Each row is ``(name, [peer-or-None per instance])``. Machines are matched by
    short hostname, case-insensitively: NetBird has no cross-account identity,
    and a machine joined to two accounts gets a different WireGuard key in each.
    Groups on more instances come first (shared machines, then each instance's
    own); within a group, rows sort by their best status, then name.
    """
    cells: dict[str, list[_Peer | None]] = {}
    for i, inst in enumerate(instances):
        for peer in _members(inst):
            row = cells.setdefault(peer[0].lower(), [None] * len(instances))
            row[i] = peer
    groups: dict[tuple[int, ...], list[tuple[str, list[_Peer | None]]]] = {}
    for row in cells.values():
        on = tuple(i for i, peer in enumerate(row) if peer is not None)
        name = next(peer[0] for peer in row if peer is not None)
        groups.setdefault(on, []).append((name, row))

    def row_key(item: tuple[str, list[_Peer | None]]) -> tuple[int, str]:
        return min(_peer_sort_key(peer) for peer in item[1] if peer is not None)

    return [
        sorted(groups[on], key=row_key)
        for on in sorted(groups, key=lambda on: (-len(on), on))
    ]


def _peer_cells(peer: _Peer | None, verbose: bool) -> list[str]:
    """The status cell (and IP cell, if verbose) for one machine on one instance."""
    if peer is None:
        return ["", ""] if verbose else [""]
    _, status, ip, last_seen = peer
    if status == "self":
        cell = "[cyan]◆ self[/cyan]"
    else:
        glyph = _STATUS_GLYPH.get(status.lower(), "✕")
        style = _STATUS_STYLE.get(status.lower(), "dim")
        age = "—" if last_seen == "Never" else last_seen.removesuffix(" ago")
        cell = f"[{style}]{glyph}[/{style}] {age}"
    return [cell, ip or "-"] if verbose else [cell]


def _print_peers_table(instances: list[_InstancePeers], verbose: bool) -> None:
    table = Table(
        box=box.SIMPLE_HEAD,
        pad_edge=False,
        show_edge=False,
    )
    table.add_column("NAME", style="bold", no_wrap=True)
    for inst in instances:
        domain = f" [dim]{inst.domain}[/dim]" if inst.domain else ""
        table.add_column(f"{inst.name.upper()}{domain}", no_wrap=True)
        if verbose:
            table.add_column("IP", style="dim", no_wrap=True)

    groups = _peer_groups(instances)
    for g, group in enumerate(groups):
        for r, (name, row) in enumerate(group):
            statuses = {peer[1].lower() for peer in row if peer is not None}
            if "self" in statuses:
                name_cell = f"[cyan]{name}[/cyan]"
            elif "connected" in statuses:
                name_cell = name
            else:  # not connected on any instance
                name_cell = f"[not bold dim]{name}[/]"
            table.add_row(
                name_cell,
                *(cell for peer in row for cell in _peer_cells(peer, verbose)),
                end_section=r == len(group) - 1 and g < len(groups) - 1,
            )
    _console.print(table)
    _console.print(_LEGEND, style="dim")


def peers(name: str | None = None, verbose: bool = False) -> None:
    platform = get_platform_config()

    names = [name] if name else list_instances(platform.config_root)
    if not names:
        typer.echo("No instances found.")
        return
    instances = [
        inst
        for n in names
        if (inst := _collect_instance_peers(n, platform)) is not None
    ]
    if instances:
        _print_peers_table(instances, verbose)
    _warn_fqdn_collisions(_find_fqdn_collisions({i.name: i.fqdns for i in instances}))


def list_all() -> None:
    platform = get_platform_config()
    instances = list_instances(platform.config_root)

    if not instances:
        typer.echo("No instances found.")
        return

    for name in instances:
        alive = is_service_active(name)
        if not alive:
            pid = read_pid(platform.config_root, name)
            alive = pid is not None and is_process_alive(pid)
        if not alive:
            metadata = read_metadata(platform.config_root, name)
            if metadata and is_daemon_reachable(metadata.daemon_addr):
                alive = True
        state = "running" if alive else "stopped"
        if alive and is_service_registered(name):
            state = "running (persistent)"
        typer.echo(f"{name}: {state}")
