# Wingman

> **Keep this file up to date.** After any significant change — new CLI commands, added modules,
> renamed files, changed platform logic, new env vars — update the relevant sections
> below. Stale instructions lead to wasted effort and broken assumptions. When in doubt, re-read
> the codebase and correct anything that has drifted.

## Overview

Cross-platform Python CLI tool for running multiple NetBird instances alongside the primary
installation. Each named instance gets an isolated config dir, daemon socket, and WireGuard
interface name.

## Project Structure

- `src/wingman/cli.py` — Typer app, subcommands (`up`, `down`, `status`, `list`)
- `src/wingman/instance.py` — Instance lifecycle orchestration
- `src/wingman/config.py` — Config dir resolution, instance metadata, PID files
- `src/wingman/daemon.py` — Daemon process management
- `src/wingman/netbird.py` — Shelling out to netbird binary
- `src/wingman/platform.py` — OS-specific logic (paths, sockets, interface names)
- `src/wingman/browser.py` — `wingman-open-browser` launcher: opens the SSO page with the user's own environment
- `tests/` — Unit tests (mocked, no real netbird needed)
- `packaging/arch/` — AUR package, pacman capability hook, wheel-group DNS rule
- `packaging/debian/` + `debian/` — native Debian package, dpkg path trigger, sudo-group DNS rule

## Commands

```
uv sync                    # Install dependencies
uv run pytest -v           # Run tests
uv run ruff format .       # Format code
uv run ruff check --fix .  # Lint code
uv run wingman --help     # Run CLI
```

## Architecture Notes

- All platform branching is in `platform.py` — other modules are OS-agnostic
- `platform.derive_netbird_runtime` resolves how to run NetBird for an instance: a `NetbirdRuntime` with the config path, `daemon_env` (for `netbird service run`, written into the systemd unit) and `client_env` (for every CLI call)
- On Linux both envs isolate two directories. `NB_STATE_DIR=<instance>` holds the daemon's state. `XDG_CONFIG_HOME=<instance>/xdg-config` moves NetBird's **per-user client config** (`<XDG_CONFIG_HOME>/netbird`), which `NB_STATE_DIR` doesn't cover: `<profile-id>.state.json`, with the account email the CLI sends as login hint, and `active_profile.txt`, which `up --profile` rewrites. Every instance has the profile ID `default`, so without it instances share one email and the daemon rejects the second account's login (`login returned an account other than the one this profile is bound to`), and each `up` overwrites the primary install's active profile. NetBird has no flag or variable of its own for this directory. The same check now works per instance: logging in to an instance with another account is refused until its `xdg-config/netbird/*.state.json` is removed
- That isolation has limits: under `sudo` NetBird ignores `XDG_CONFIG_HOME` and reads the invoking user's `~/.config`; on macOS the path is hardcoded; on Windows wingman sets no env
- The browser NetBird opens for SSO inherits `client_env`, and an isolated `XDG_CONFIG_HOME` would give it the wrong default browser or an empty Chromium profile. So `client_env` sets `BROWSER` to the `wingman-open-browser` console script (found next to the running `wingman`), which restores the user's `BROWSER`/`XDG_CONFIG_HOME` from `WINGMAN_USER_*` and execs their browser or `xdg-open`. It is set only when the user's env already shows a graphical session: NetBird takes a non-empty `BROWSER` as proof of one and would drop the device code flow on headless hosts
- `netbird.py` shells out to NetBird; `env` is a required keyword on every `run_*` function, so the type checker flags a call that forgets the instance's env. `run_up` also selects the instance's `--profile` (NetBird 0.72+) so the client doesn't fall back to the user's default profile
- `instance.py` orchestrates but delegates to `config`, `daemon`, `netbird`, and `service` modules
- Linux user systemd units include required runtime environment variables (for example `NB_STATE_DIR`) when persistence is registered; after registering a `--user` unit, `service.py` points the user at `loginctl enable-linger` if linger is off (a `--user` unit only starts on boot once linger is enabled)
- On Linux the daemon lifecycle is **owned by systemd**: `up` registers + `systemctl [--user] start`s the unit (waiting for the socket) and `down` stops it, so the running daemon is the unit (`systemctl status` shows `active`, no orphaned process). `service.py` exposes `start_service`/`stop_service`/`is_service_active`/`service_main_pid`; `status`/`list` query systemd first. Where no service manager exists (containers, macOS, Windows) wingman falls back to a directly-supervised daemon tracked via PID files with stale-PID detection
- `up` on an instance whose daemon is already running checks the session, not just the process (`_instance_connected`: `netbird status --json` → `management.connected`; the logged-out states print a plain-text hint instead of JSON and count as not connected). If it isn't connected (NeedsLogin, SessionExpired, Idle after `netbird down`), `up` re-runs `netbird up` against the existing daemon using the management URL, daemon address and interface from the instance's metadata — not the CLI defaults — and only prints "already running" when the session is live
- The recommended Linux setup is **rootless**: the daemon runs as the user (config under `~/.config/wingman`, no `sudo` for everyday commands), with file capabilities granted to the `netbird` binary — `CAP_NET_ADMIN` (create the WireGuard interface) and `CAP_NET_BIND_SERVICE` (bind the DNS resolver to port 53; see the DNS note). Both are granted in one `setcap cap_net_admin,cap_net_raw,cap_net_bind_service+eip`. `instance.py` preflights `CAP_NET_ADMIN` (`_require_kernel_iface_capability`) and aborts a rootless `up` with the exact `setcap` command when it's missing. The Arch package restores these after NetBird upgrades with a pacman hook; the Debian package does so with a dpkg path trigger on `/usr/bin/netbird`.
- `peers` LAST SEEN is the peer's last WireGuard handshake. NetBird zeroes that on every daemon restart and for lazy/idle peers, so wingman keeps `<instance>/last_seen.json` (WireGuard public key -> newest handshake observed) and falls back to it when NetBird says none. It only updates when `peers` runs, so it's "last seen by this machine as of the last `peers` run"
- `peers` collects every instance first (`_collect_instance_peers`), then prints **one** table: a row per machine, a column per instance (headed with the account's DNS domain — self's FQDN minus its first label, `_dns_domain`), each cell a status glyph + last-handshake age; `-v` adds an IP column per instance. `_peer_groups` matches machines across instances by short hostname, case-insensitive (a machine has a different WireGuard key per account), and sections rows by membership: machines on every instance (self included) first, then each instance's own. `peers <name>` is the same table with one column
- **DNS** is entirely NetBird's job — wingman has no DNS code; it only keeps each instance's interface/state separate so NetBird's per-interface DNS doesn't collide. NetBird binds its resolver to each instance's interface IP and registers it per-link with systemd-resolved using `~`-prefixed match domains (split DNS), so instances coexist without a global resolver takeover. Rootless DNS first needs **systemd-resolved running and owning `/etc/resolv.conf`** (stub symlink or a copy naming 127.0.0.53): a non-root daemon can't rewrite resolv.conf, so on a NetworkManager-only host NetBird's host-DNS detection falls back to the `file` manager, logs `failed to apply DNS host manager update … permission denied`, and names silently never resolve even with both grants below in place (`resolvectl status` shows no `wt*` links at all). Then it needs **two** grants, both non-fatal if missing (the tunnel still works; only name resolution breaks): (1) **`CAP_NET_BIND_SERVICE`** so the resolver can bind **port 53** on the interface IP — resolved sends queries to `<iface-ip>:53`, but a rootless daemon that can't bind 53 falls back to `:5053`, which resolved never queries, so lookups get connection-refused even though `resolvectl status` shows DNS configured; and (2) a **polkit rule** authorizing the daemon's resolved calls (`org.freedesktop.resolve1.set-*`), without which resolved ignores the resolver entirely (`Current Scopes: none`, plus a `failed to apply DNS host manager update … requires interactive authentication` line in `daemon.log`). The polkit fix is `packaging/arch/wingman-netbird-dns.rules` (authorizing the `wheel` group) installed to `/usr/share/polkit-1/rules.d/`. `instance.py` preflights all three (`_warn_dns_unavailable`: `platform.resolved_dns_state` — `systemctl is-active` plus a resolv.conf ownership check — for resolved, `pkcheck` for polkit, `getcap` for the bind cap) and **warns without blocking** on a rootless `up`. The resolved fix (`systemctl enable --now systemd-resolved` + `ln -sf /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf`) is host setup the package can't do for you. Caveat: NetBird Cloud accounts all default to the `netbird.cloud` zone, so two accounts left on the default have overlapping match domains. resolved queries every link and takes the first answer, so a peer hostname present in two accounts resolves to either account's IP (often a stale/idle one → `No route to host`). `wingman peers` (all instances) detects this (`_find_fqdn_collisions`) and warns on stderr; the real fix is account-side — set a distinct DNS domain on one account (dashboard Settings > Networks > DNS domain)

## Environment Variables

| Variable | Purpose |
|---|---|
| `WINGMAN_MANAGEMENT_URL` | Default management URL |
| `WINGMAN_SETUP_KEY` | Default setup key |
| `WINGMAN_NETBIRD_BIN` | Path to netbird binary |
| `WINGMAN_CONFIG_DIR` | Override root config directory |
