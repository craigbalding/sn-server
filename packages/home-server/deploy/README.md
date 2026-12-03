# Headless Standard Notes Home Server on macOS

Home Server runs as your macOS user with SQLite, local attachments and in-memory caches. Tailscale Serve terminates TLS and proxies to `127.0.0.1:3127`. Windows, macOS, Android and iOS clients use the same tailnet HTTPS URL as their custom sync server. Keep that hostname stable because the server advertises it to clients for attachments.

## Build from source

This deployment was developed against upstream revision `b6029d5fd8c7835cfb41edb1d17392b12c500cf0`. Use a checkout of this patch and record `git rev-parse HEAD` for each installed release. The lockfile resolves internal packages from the workspace, including `@standardnotes/domain-events-infra`.

Install native ARM64 Node 24 LTS and the Xcode Command Line Tools. For example, with Apple Silicon Homebrew use `brew install node@24` and `xcode-select --install` if the tools are missing. The upstream `.nvmrc` and workspace engine ranges describe Node 20-era CI. Node 24.22.3 was verified on Linux with the pinned Yarn 4.0.2 and SQLite 5.1.6 N-API binding. Yarn 4 can run this source build with the existing engine metadata. The published SQLite 5.1.6 and gRPC 1.12.4 ARM64 macOS artifacts are available. Run the native SQLite check below on the Mac before enabling the service.

Open Terminal in the patched checkout. You can also type `cd ` with a trailing space, drag the checkout folder from Finder into Terminal, then press Return. Paste the commands below from anywhere inside that checkout. Keep using the same Terminal session so the later commands can reuse the settings.

```sh
REPO="$(git rev-parse --show-toplevel)" && cd "$REPO"
export SN_NODE_BIN="$(brew --prefix node@24)/bin/node"
export PATH="$(dirname "$SN_NODE_BIN"):$PATH"
"$SN_NODE_BIN" -p 'process.version + " " + process.arch'
yarn() { node .yarn/releases/yarn-4.0.2.cjs "$@"; }
yarn install --immutable
yarn workspaces foreach -Rpt --from @standardnotes/home-server run build
yarn workspace @standardnotes/auth-server node -e '
  const db = new (require("sqlite3").Database)(":memory:");
  db.get("SELECT sqlite_version() AS version", (err, row) => {
    if (err) throw err;
    console.log(row.version);
    db.close();
  });
'
```

The version check should print `v24.x` and `arm64`. If native installation falls back to a source build, provide the Command Line Tools and Python 3 for node-gyp. If the checkout previously installed dependencies under Rosetta, use a fresh ARM64 checkout or run `yarn rebuild sqlite3 microtime` with the native runtime.

## Configure and run

Sign in to Tailscale on the Mac and enable MagicDNS and HTTPS certificates for the tailnet. The commands below read the Mac's MagicDNS name from Tailscale and use port 3127 throughout. The launcher prints the HTTPS address you'll use in your clients.

```sh
STATE="$HOME/Library/Application Support/Standard Notes Home Server"
ORIGIN="$(tailscale status --json | "$SN_NODE_BIN" -e '
  const host = JSON.parse(require("node:fs").readFileSync(0, "utf8"))
    .Self?.DNSName?.replace(/\.$/, "");
  if (!host?.endsWith(".ts.net")) {
    console.error("Sign in to Tailscale and enable MagicDNS first.");
    process.exit(1);
  }
  console.log("https://" + host);
')"
PORT=3127
umask 077
mkdir -p "$STATE"
chmod 700 "$STATE"
if [ -n "$ORIGIN" ]; then
  printf 'Client sync URL: %s\n' "$ORIGIN"
  "$REPO/packages/home-server/deploy/start.sh" "$STATE" "$ORIGIN" "$PORT"
fi
```

In a separate shell, `curl --fail http://127.0.0.1:3127/healthcheck` should return `OK`. Verify with `lsof -nP -iTCP:3127 -sTCP:LISTEN` that the listening address is `127.0.0.1:3127`. Stop the foreground instance with Ctrl-C before loading the agent. Use one process per state directory.

The launcher generates its secrets on first start and stores them in `secrets.json` with mode 0600. It uses `database/` and `uploads/` beneath the same private state directory and forces `E2E_TESTING=false`. Account and session secrets survive restarts. Memory-mode upload sessions and outstanding attachment authorization tokens are invalidated on restart. Clients can request fresh attachment tokens for completed files.

### Tailscale Serve

Install and sign in to Tailscale on the Mac and client devices. Enable MagicDNS and HTTPS certificates for the tailnet. Confirm that tailnet grants or ACLs permit the intended users and devices to reach the Mac on TCP 443.

```sh
tailscale serve status
tailscale funnel status
```

If port 443 already has an HTTPS root handler, or Funnel exposes that port publicly, resolve that configuration before adding this service. Use Serve for private tailnet access.

```sh
tailscale serve --bg --https=443 http://127.0.0.1:3127
tailscale serve status
tailscale funnel status
curl --fail "$ORIGIN/healthcheck"
```

From another tailnet device, verify trusted HTTPS and use `ORIGIN` as the client’s custom sync server. Create an account on this server or import a client backup. A cloud account and its existing data do not move automatically when the sync URL changes.

### Enable attachments for your account

Create your account on this Home Server, then stop the foreground service with Ctrl-C. If you already installed the LaunchAgent, stop it with the command below the installation block.

For a file entitlement you administer, paste this block and enter the email you registered on this server when prompted. It assigns a local subscription ID from the current Unix time, sets expiration ten years from today, and gives the account 100 GiB of attachment storage. The quota caps uploads and uses disk space as files are added. This replaces any active entitlement on the account.

```sh
printf 'Email for your Home Server account: '
IFS= read -r ACCOUNT_EMAIL </dev/tty
SUBSCRIPTION_ID="$(date +%s)"
EXPIRATION_UTC="$(date -u -v+10y '+%Y-%m-%dT%H:%M:%SZ')"
QUOTA_BYTES=$((100 * 1024 * 1024 * 1024))
if [ -n "$ACCOUNT_EMAIL" ] && [ -n "$EXPIRATION_UTC" ]; then
  "$REPO/packages/home-server/deploy/start.sh" "$STATE" "$ORIGIN" \
    --provision-files "$ACCOUNT_EMAIL" "$SUBSCRIPTION_ID" "$EXPIRATION_UTC" "$QUOTA_BYTES"
fi
```

Start the server again and sign in or refresh subscription features in your client. Provisioning runs locally as the user who owns the state directory. If port 13128 is already in use, append a free port to the provisioning command. Choose a port outside your Serve mappings.

### Install the user LaunchAgent

The user must log in after boot, and the agent stops at logout. This setup uses the graphical login domain, including when you manage an already logged-in Mac over SSH.

```sh
LABEL=org.standardnotes.home-server
DOMAIN="gui/$(id -u)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
umask 077
mkdir -p "$HOME/Library/LaunchAgents"
cp -n "$REPO/packages/home-server/deploy/$LABEL.plist" "$PLIST"
plutil -replace ProgramArguments.0 -string "$REPO/packages/home-server/deploy/start.sh" "$PLIST"
plutil -replace ProgramArguments.1 -string "$STATE" "$PLIST"
plutil -replace ProgramArguments.2 -string "$ORIGIN" "$PLIST"
plutil -replace ProgramArguments.3 -string "$PORT" "$PLIST"
plutil -replace EnvironmentVariables.SN_NODE_BIN -string "$SN_NODE_BIN" "$PLIST"
plutil -replace StandardOutPath -string "$STATE/home-server.log" "$PLIST"
plutil -replace StandardErrorPath -string "$STATE/home-server.error.log" "$PLIST"
plutil -lint "$PLIST"
launchctl bootstrap "$DOMAIN" "$PLIST"
```

Use `launchctl print "$DOMAIN/$LABEL"` for status and `launchctl bootout "$DOMAIN/$LABEL"` to stop. Run `bootstrap` again to start after stopping. Inspect the two log files and the health check after startups. To uninstall, stop the agent, remove its plist, and leave the state directory in place. If the Serve mapping at 443 is dedicated to this server, remove it with `tailscale serve --https=443 off` after inspecting `tailscale serve status`. Keep any unrelated Serve mappings.

## Test the Seatbelt sandbox

On macOS, the same launcher applies the default-deny Seatbelt profile from Terminal and launchd. It requires Homebrew Node, a pre-created owner-only state directory, and macOS with `realpath` on PATH and `/usr/bin/sandbox-exec`. Startup fails if the profile cannot be applied. Apple has deprecated `sandbox-exec`. Test again after macOS or Node upgrades.

The profile gives Node read access to the application workspaces, Yarn packages, and the Homebrew runtime and libraries. Keep unrelated private files outside those paths. The service can write within its state directory and accept loopback traffic on the selected port. Tailscale Serve runs separately. The file entitlement command uses the same profile with a separate loopback listener on port 13128, outside the default Serve mapping. The listener closes when provisioning finishes.

From the setup Terminal, paste this block while still in the checkout. The launcher enters the private state directory before starting Node, and the probe checks that working directory. It uses disposable state and port 13127, so you can run it alongside the normal service. First it prints the Node version under Seatbelt, without starting Home Server. The permission probe runs only if Node starts successfully.

```sh
CHECK_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/sn-seatbelt.XXXXXXXX")"
mkdir -m 700 "$CHECK_ROOT/state"
printf 'outside the service state\n' > "$CHECK_ROOT/outside"
"$REPO/packages/home-server/deploy/seatbelt-exec.sh" "$CHECK_ROOT/state" 13127 --version &&
  "$REPO/packages/home-server/deploy/seatbelt-exec.sh" "$CHECK_ROOT/state" 13127 \
  "$REPO/packages/home-server/deploy/check-seatbelt.cjs" \
  "$CHECK_ROOT/state" "$CHECK_ROOT/outside" 13127
```

Look for the Node version followed by `PASS`. If Node aborts before printing its version, capture the full `dyld` error and the matching crash report from Console, then run the log command below before continuing. A loader abort can produce an empty sandbox log. A busy port also causes the probe to fail. The probe checks state writes and the allowed listener, then expects permission errors for reads and writes outside state, other listeners, and an outgoing connection. If it passes, run the real service with the same disposable state.

```sh
"$REPO/packages/home-server/deploy/start.sh" "$CHECK_ROOT/state" "$ORIGIN" 13127
```

From another Terminal, run the following. Expect `OK` and a listener at `127.0.0.1:13127`.

```sh
curl --fail http://127.0.0.1:13127/healthcheck
lsof -nP -iTCP:13127 -sTCP:LISTEN
```

Stop the test server with Ctrl-C. Install or restart the regular LaunchAgent using the commands above. If you already have the agent running, this block reloads it and waits for the sandboxed service.

```sh
launchctl bootout "$DOMAIN/$LABEL" &&
  launchctl bootstrap "$DOMAIN" "$PLIST" &&
  curl --fail --retry 10 --retry-connrefused --retry-delay 1 "http://127.0.0.1:$PORT/healthcheck" &&
  curl --fail "$ORIGIN/healthcheck"
```

Verify sign-in, note sync, attachment upload and download through the HTTPS URL. Restart once more and verify the same note and attachment are present. To investigate a startup denial, run the foreground test with disposable state and check the macOS unified log.

```sh
log show --last 5m --style compact --predicate 'eventMessage CONTAINS[c] "Sandbox: node"'
```

## Backup, restore, upgrade and rollback

1. Stop the agent and wait for it to exit before copying SQLite and attachments. The commands below write a dated archive to a private directory under your home folder. Treat the backup as sensitive and store it encrypted.
2. To restore, stop the agent, move the current state directory aside, create an empty owner-only directory at `STATE`, and extract with `tar -xzf "$BACKUP" -C "$STATE"`. Restore it as the service user. Check ownership and permissions, then start and verify sign-in, a known note and a known attachment.
3. For an upgrade, stop and back up first. Build the new revision in a separate checkout with the same commands, then update the LaunchAgent launcher path and bootstrap. Keep the prior checkout and pre-upgrade backup. For rollback, stop and restore that paired checkout and backup together. Using the newer database on older code may fail after migrations. Preserve any post-upgrade data separately before restoring an earlier snapshot.

Run this block after stopping the server. It prints the archive path and sets `BACKUP` for a restore in the same Terminal session.

```sh
umask 077
BACKUP_DIR="$HOME/Standard Notes Home Server Backups"
mkdir -p "$BACKUP_DIR"
BACKUP="$BACKUP_DIR/home-server-$(date -u '+%Y%m%dT%H%M%SZ').tar.gz"
tar -C "$STATE" -czf "$BACKUP" secrets.json database uploads &&
  printf 'Backup saved to %s\n' "$BACKUP"
```

For a later restore, drag the chosen archive from Finder into Terminal to get its full path and use that path as `BACKUP` in step 2.

## Development checks

With the source build complete, run `python3 packages/home-server/deploy/test-standalone.py` from the repository root. This uses disposable state, Python 3 and the OpenSSL CLI to verify the launcher over a locally trusted HTTPS proxy, including attachment integrity and stopped-service backup and restore.

The upstream SNJS browser suite in `.github/workflows/e2e-home-server.yml` covers the client encryption and sync protocol. Run it against separate test state with `DB_TYPE=sqlite`, `CACHE_TYPE=memory` and `E2E_TESTING=true` using the legacy workspace start command. The production launcher always disables test activation.

## On-device acceptance checks

- Confirm native `arm64` Node, the SQLite query, loopback-only listening and successful LaunchAgent startup after logout and login.
- Verify Serve presents a trusted certificate on the actual MagicDNS name and is reachable only from authorized tailnet devices.
- On Windows and macOS, sign in, create, edit and delete a synced note, then edit offline and resync. Upload a known attachment and check its contents from a second device.
- Repeat note sync and attachment download on Android over mobile data with Tailscale active and on iOS. Restart the LaunchAgent and verify accounts, existing sessions, notes and attachments remain accessible.
