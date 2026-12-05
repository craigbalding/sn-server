# Headless Standard Notes Home Server on macOS

Home Server runs as your macOS user with SQLite, local attachments and in-memory caches. Tailscale Serve terminates TLS and proxies to `127.0.0.1:3127`. Windows, macOS, Android and iOS clients use the same tailnet HTTPS URL as their custom sync server. Keep that hostname stable because the server advertises it to clients for attachments.

## Build from source

Build on the Apple Silicon Mac mini as `sn-build` with dependency install hooks disabled. The operator starts the build from a reviewed checkout. Seatbelt confines Yarn and the compiler to the build workspace and denies IP networking. The user who will run the LaunchAgent receives and tests a separate copy of the release. Tart is the rehearsal environment for this setup.

### Build with a separate macOS account

Install native ARM64 Homebrew Node 24, Python 3 and the Xcode Command Line Tools. Use `brew install node@24` and, if the tools are missing, `xcode-select --install`. Upstream declares Node `>=18.0.0 <21.0.0`. This fork tested Node 24.20.0 on Apple Silicon.

From the administrator account that will run the LaunchAgent, create the build account once. The command prompts for a new password. Keep the password with the operator. If the short name already exists, verify it is your dedicated build account before continuing.

```sh
sudo sysadminctl -addUser sn-build -fullName "Standard Notes Build" -shell /usr/bin/false -password -
```

Keep `sn-build` free of sudo grants, credentials, login sessions and scheduled jobs. It needs no SSH or Tailscale access. The [SafeYOLO account setup](https://github.com/craigbalding/safeyolo/blob/a6f4ed99953e71ffbe403ab7b8106713f49a4859/contrib/macos-seatbelt-agent/README.md) provides the precedent for attaching Seatbelt before starting a shell. This build uses its own [local build profile](build-account.sb).

Open Terminal in the checkout of the reviewed revision. From that account, run the following and keep the Terminal session open for setup.

```sh
cd "$(git rev-parse --show-toplevel)" && ./packages/home-server/deploy/test-build-account.sh
```

The operator preflights Node as `sn-build` and stages the [SQLite 5.1.6 ARM64 binding](https://github.com/TryGhost/node-sqlite3/releases/tag/v5.1.6) after verifying its pinned SHA-256. The builder uses the committed Yarn cache and `yarn install --immutable --mode=skip-build`, then explicitly builds the Home Server workspaces. If an update adds, removes or changes an install hook, the code it calls, or a native binary, have an agent or operator assess the change before approving that revision. Keep hooks disabled during that assessment.

Look for `PASS build boundary`, `PASS SQLite`, and the final `PASS` line naming the Git commit and disposable directory. The final line follows the service user's local HTTPS, note, attachment, restart and restore checks. A failed Node preflight that names a Homebrew library is a filesystem access issue. Check directory traversal and library read access for `sn-build` on the paths dyld reports.

**Tart verification.** The operator reported a successful replay of [`eaedf45b`](https://github.com/craigbalding/sn-server/commit/eaedf45b38c5177aa46933abb3e7167e14dac6fa) on Apple Silicon macOS 26.6.2 (25G83), Node 24.20.0 and SQLite 3.41.1. The outside read, write and TCP denial checks, build and service tests passed in 21.8 seconds. Owner-only Brotli paths required temporary per-account ACLs. The unattended operator used its existing sudo grant in place of the interactive `sudo -v` step. The ACLs were restored and the temporary builder and run state removed.

### Review dependency updates on GitHub

**Routine Dependabot npm patch and minor updates merge automatically.** Once the new versions are at least seven days old, the dependency screen is clear and GitHub's checks and branch rules permit merging, there is nothing for you to approve or click. Only verified Dependabot commits in a dependency-only PR to `main` qualify. The workflow merges the exact commit it screened. Open bot PRs are reconsidered every six hours, including after a cooldown or a pending check.

The **Dependency policy** status also screens manual PRs and upstream updates, including transitive dependencies. Those PRs keep their usual merge process. Open **Details** beside the status to see what triggered review. Major changes, install hooks, native binaries, changes to their dependencies, and unfamiliar inputs need assessment. An agent can investigate. The owner makes the exception decision. Merging updates GitHub. Building and deploying the release on the mini is a separate operator action.

- **Review required.** Have an agent inspect the flagged versions and the changed files. For a native change, record the Apple Silicon test result. To accept the risk, the repository owner comments on that PR with `/dependency-approve`, the full head commit SHA and the findings, separated by spaces. The run summary supplies the prefix and SHA. A new head requires a fresh decision.
- **Under seven days.** A routine bot PR waits and retries automatically. To recheck any PR sooner, comment `/dependency-recheck` as the owner. An urgent security fix can go early with `/dependency-security`, the full head SHA, a GHSA or CVE ID, and the reason. This assessment must cover any other flagged changes too.
- **Inspection error.** Fix the inputs or rerun a transient failure. The status covers dependency review. The separate Mac build and service tests must pass before deployment.

In the fork, enable GitHub Actions and Dependabot version updates. After the first run, require the **Dependency policy** status from **GitHub Actions** on `main` in **Settings → Rules → Rulesets** and require a pull request. A rule requiring a human approval on every PR would also apply to routine updates. The workflow uses GitHub's merge API with a pinned head SHA and respects repository protections. Without the status rule, a human can merge despite a red status. For a local review, run `python3 scripts/review-dependencies.py origin/main HEAD` from trusted policy code with PyYAML installed and the refs fetched. Exit codes 0, 2 and 3 mean clear, assessment required and cooldown respectively. Other failures require investigation.

### Keep the tested release on the mini

After the final `PASS`, paste the disposable directory from that line at the prompt below. This moves the service user's tested `release` out of temporary storage, gives it a fresh private installation directory, and sets `REPO` for the remaining commands. The builder's writable work tree stays in the disposable directory.

```sh
umask 077
export SN_NODE_BIN=/opt/homebrew/opt/node@24/bin/node
RELEASES="$HOME/Library/Application Support/Standard Notes Home Server Releases"
printf 'Directory from the final PASS line: '
IFS= read -r BUILD_DIR </dev/tty
if [ -O "$BUILD_DIR" ] && [ ! -L "$BUILD_DIR" ] &&
   [ -O "$BUILD_DIR/release" ] && [ ! -L "$BUILD_DIR/release" ] &&
   [ -x "$BUILD_DIR/release/packages/home-server/deploy/start.sh" ]; then
  mkdir -p "$RELEASES" &&
    INSTALL_DIR=$(mktemp -d "$RELEASES/$(git rev-parse --short HEAD).XXXXXXXX") &&
    mv "$BUILD_DIR/release" "$INSTALL_DIR/server" &&
    REPO="$INSTALL_DIR/server" &&
    printf 'Release ready: %s\n' "$REPO"
else
  printf 'Check the directory on the final PASS line.\n' >&2
fi
```

Continue when `Release ready` shows the new installation path. Use this same Terminal for the following commands.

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

Start the server again after `File entitlement saved.` This confirms that the mini recorded the local subscription and upload quota. Provisioning runs locally as the user who owns the state directory. If port 13128 is already in use, append a free port to the provisioning command. Choose a port outside your Serve mappings.

The official app checks a separate subscription for **Super notes** and **encrypted files** when you sign in to a custom sync server. On desktop or web, open **Preferences → General → Offline activation**, enter your Standard Notes offline subscription code for a plan that includes those features, and select **Submit**. The client confirms activation. Try attaching a small file to a note. [Standard Notes offline subscription guide](https://standardnotes.com/help/59/can-i-use-standard-notes-totally-offline)

### Install the user LaunchAgent

The user must log in after boot, and the agent stops at logout. This setup uses the graphical login domain, including when you manage an already logged-in Mac over SSH.

```sh
LABEL=org.standardnotes.home-server
DOMAIN="gui/$(id -u)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
umask 077
ARGS=$(/usr/bin/python3 -I -c 'import json, sys; print(json.dumps(sys.argv[1:]))' \
  "${REPO:?}/packages/home-server/deploy/start.sh" "${STATE:?}" "${ORIGIN:?}" "${PORT:?}") &&
  mkdir -p "$HOME/Library/LaunchAgents" &&
  cp -n "$REPO/packages/home-server/deploy/$LABEL.plist" "$PLIST" &&
  plutil -replace ProgramArguments -json "$ARGS" "$PLIST" &&
  plutil -replace EnvironmentVariables.SN_NODE_BIN -string "${SN_NODE_BIN:?}" "$PLIST" &&
  plutil -replace StandardOutPath -string "$STATE/home-server.log" "$PLIST" &&
  plutil -replace StandardErrorPath -string "$STATE/home-server.error.log" "$PLIST" &&
  plutil -lint "$PLIST" &&
  launchctl bootstrap "$DOMAIN" "$PLIST"
```

Use `launchctl print "$DOMAIN/$LABEL"` for status and `launchctl bootout "$DOMAIN/$LABEL"` to stop. Run `bootstrap` again to start after stopping. Inspect the two log files and the health check after startups. To uninstall, stop the agent, remove its plist, and leave the state directory in place. If the Serve mapping at 443 is dedicated to this server, remove it with `tailscale serve --https=443 off` after inspecting `tailscale serve status`. Keep any unrelated Serve mappings.

## Test the Seatbelt sandbox

On macOS, the same launcher applies the default-deny Seatbelt profile from Terminal and launchd. It requires Homebrew Node, a pre-created owner-only state directory, and macOS with `realpath` on PATH and `/usr/bin/sandbox-exec`. Startup fails if the profile cannot be applied. Apple has deprecated `sandbox-exec`. Test again after macOS or Node upgrades.

The profile gives Node read access to the application workspaces, Yarn packages, and the Homebrew runtime and libraries. Keep unrelated private files outside those paths. The service can write within its state directory and accept loopback traffic on the selected port. Tailscale Serve runs separately. The file entitlement command uses the same profile with a separate loopback listener on port 13128, outside the default Serve mapping. The listener closes when provisioning finishes.

From the setup Terminal with `REPO` set to the installed release, paste this block. The launcher enters the private state directory before starting Node, and the probe checks that working directory. It uses disposable state and port 13127, so you can run it alongside the normal service. First it prints the Node version under Seatbelt, without starting Home Server. The permission probe runs only if Node starts successfully.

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

## Automatic updates on the mini

The mini can build and test each new `main` revision and automatically promote a passing release between 03:00 and 04:00 local time. Rehearse on Tart first, then enable the updater once on the mini. [Nightly update setup and test](nightly-updates.md)

## Backup, restore, upgrade and rollback

1. Stop the agent and wait for it to exit before copying SQLite and attachments. The commands below write a dated archive to a private directory under your home folder. Treat the backup as sensitive and store it encrypted.
2. To restore, stop the agent, move the current state directory aside, create an empty owner-only directory at `STATE`, and extract with `tar -xzf "$BACKUP" -C "$STATE"`. Restore it as the service user. Check ownership and permissions, then start and verify sign-in, a known note and a known attachment.
3. For an upgrade, build the reviewed revision with `sn-build` and keep its tested release in a new private installation directory as above. Stop the agent, back up its state, update the LaunchAgent launcher path to the new release and bootstrap. Keep the prior release and pre-upgrade backup. For rollback, stop and restore that paired release and backup together. Using the newer database on older code may fail after migrations. Preserve any post-upgrade data separately before restoring an earlier snapshot.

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
