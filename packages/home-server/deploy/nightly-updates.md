# Automatic updates on the Mac mini

Once enabled, routine updates go from a screened GitHub merge to a running release without an approval click. The GitHub dependency policy must be active on `main` for the screening and automatic merge steps. The mini trusts the public `craigbalding/sn-server` repository's `main` branch, including changes a maintainer merges manually.

| When | What happens |
| --- | --- |
| At login, every 30 minutes while awake, and at 03:00 local time | A separate user LaunchAgent fetches the current commit. An already-live commit needs no work. |
| A new commit appears | The service user stages it. The dedicated `sn-build` account builds offline under Seatbelt with install hooks disabled. The service user tests HTTPS, notes, attachments, restart and restore against disposable state. The live server keeps running. |
| Between 03:00 and 04:00 on the mini | The updater rechecks `main` and the current service. It stops the live job, makes a same-volume copy of its state using macOS copy-on-write cloning where available, then starts the candidate with the same port, state and Serve URL. Clients receive HTTP 503 with a retry interval during the trial. |
| Both loopback and trusted Serve HTTPS pass | The updater records acceptance and opens the service to clients. It keeps the previous release, plist and pre-upgrade snapshot. |
| A live trial fails | The updater stops the candidate, restores the previous state and launcher, and restarts the previous release. It sets that revision aside. An interrupted update resumes recovery at the next run. Recovery can run at any hour. |

The window follows the mini's own clock. A missed window defers promotion until the next eligible run. Both LaunchAgents require the service user's login session. The updater does not wake the mini. Leave sufficient disk space for the staged release and snapshot. The local snapshot complements your independent encrypted backup.

## Rehearse on Tart

Use a disposable Apple Silicon guest with the build account and Homebrew prerequisites from the [macOS guide](README.md#build-with-a-separate-macos-account). Run these commands as the operator in a checkout of the review branch. The guest needs a logged-in GUI domain for launchd. Use a disposable guest or a snapshot you can revert because the helper installation creates a persistent local sudoers rule.

For the fresh-install regression, start from a guest snapshot where `/Library/PrivilegedHelperTools` is absent. This command installs the helpers, checks that the new parent is owned by `root:wheel` with mode `0755`, then runs the full rehearsal under the two accounts. Look for `PASS fresh helper parent` and the final `PASS` with the commit ID.

```sh
cd "$(git rev-parse --show-toplevel)" &&
  PATH="/opt/homebrew/opt/openssl@3/bin:/opt/homebrew/opt/openssl@4/bin:$PATH" /usr/bin/python3 -I -B packages/home-server/deploy/test-nightly.py --tart-fresh
```

For a guest with an existing helper parent, use the following block. The installer checks that the service user and `sn-build` can traverse the directory and preserves its permissions and ACLs.

```sh
cd "$(git rev-parse --show-toplevel)" &&
  ./packages/home-server/deploy/install-updater.sh --helpers-only &&
  PATH="/opt/homebrew/opt/openssl@3/bin:/opt/homebrew/opt/openssl@4/bin:$PATH" /usr/bin/python3 -I -B packages/home-server/deploy/test-nightly.py --tart
```

Record the printed commit and final `PASS`. The rehearsal uses the exact checkout, the passwordless worker, the full sandboxed build and the service smoke test. It exercises a closed window, a failed trial and a successful promotion using a temporary LaunchAgent, private state and locally trusted HTTPS proxy. Its clock overrides apply only inside that test process. The production updater always reads the actual local clock and public `main`. On the mini, the live health checks use the real Serve HTTPS URL with certificate verification.

On Tart, `9d5fc47b` passed the ARM64 build, service smoke test and real launchd trial, rollback and promotion over trusted local HTTPS. With the updater's sudoers rule withheld, the worker required a password. That rehearsal needed temporary search ACLs because the installer created the shared helper parent with mode `0700`. The tester removed the ACLs and verified cleanup. The fresh-install command above exercises the fix.

## Enable once on the mini

After the Tart rehearsal passes and the reviewed updater is merged, use the service user's terminal in a reviewed checkout matching `main`. First complete the [service and Tailscale setup](README.md#configure-and-run), verify HTTPS, and make a backup. Keep the existing service agent loaded. Sign in as the same user who owns it.

```sh
cd "$(git rev-parse --show-toplevel)" &&
  ./packages/home-server/deploy/install-updater.sh
```

The installer uses administrator access once. It installs root-owned tools and grants the service user one passwordless command as `sn-build`. That worker checks the Homebrew Node executable, then applies the installed build profile before reading shell input. The scheduled job runs as the service user. The updater pauses if a merged revision changes its installed controller, build or launch scripts, smoke test, or confinement profiles. Review those changes and reinstall once from the reviewed checkout. A normal dependency update reuses the installed tools.

## Check progress or pause updates

```sh
UPDATES="$HOME/Library/Application Support/Standard Notes Home Server Updates"
JOB="gui/$(id -u)/org.standardnotes.home-server-update"
launchctl print "$JOB"
tail -n 25 "$UPDATES/update.log" "$UPDATES/update.error.log"
plutil -extract ProgramArguments.0 raw "$HOME/Library/LaunchAgents/org.standardnotes.home-server.plist"
```

The launcher path includes the full commit after the first automated promotion. A build or smoke-test error leaves the existing service serving clients. Read `update.error.log` for the failed command. A failed live trial records its commit in `rejected` and keeps the failed candidate's state in `last-promotion/failed-state`. The updater will consider the next `main` commit automatically. After fixing an environmental cause, rename `rejected` to `rejected.previous` to retry the same commit.

To pause scheduled updates, wait for the update job to be idle and for any open `transaction` to finish. Running the following also disables automatic reload at the next login. The Home Server stays up.

```sh
JOB="gui/$(id -u)/org.standardnotes.home-server-update"
launchctl disable "$JOB" && launchctl bootout "$JOB"
```

To resume, run the following. After reviewing changed updater tools, run the installer in place of the bootstrap command.

```sh
DOMAIN="gui/$(id -u)"
LABEL=org.standardnotes.home-server-update
launchctl enable "$DOMAIN/$LABEL" &&
  launchctl bootstrap "$DOMAIN" "$HOME/Library/LaunchAgents/$LABEL.plist"
```

A successful trial keeps the stopped-state snapshot under `last-promotion/snapshot` beside `prior.plist`. For a later manual restore, pause updates, preserve any newer notes and attachments, and follow the [paired release and state rollback procedure](README.md#backup-restore-upgrade-and-rollback). The next completed trial replaces that local recovery set.

To retire the updater permanently after pausing it, remove the update agent plist and the dedicated sudoers rule. The following retains the live release, state and recovery data. Revert the guest snapshot after rehearsing on a disposable Tart VM.

```sh
rm -f "$HOME/Library/LaunchAgents/org.standardnotes.home-server-update.plist"
sudo rm -f /private/etc/sudoers.d/sn-home-server-build
sudo /usr/sbin/visudo -c
```
