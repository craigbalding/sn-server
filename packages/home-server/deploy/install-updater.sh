#!/bin/sh
# Install from a reviewed checkout, as the user who runs the live LaunchAgent.
set -eu
PATH=/usr/bin:/bin:/usr/sbin:/sbin
export PATH
umask 077
fail() { echo "$*" >&2; exit 1; }
[ "$(uname -sm)" = "Darwin arm64" ] || fail "Run on an Apple Silicon Mac."
[ "$(id -u)" -ne 0 ] || fail "Run as the service user."
mode=${1:-enable}
case "$mode" in enable|--helpers-only) ;; *) fail "Use no arguments or --helpers-only for Tart." ;; esac
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
helper_parent=/Library/PrivilegedHelperTools
tools="$helper_parent/org.standardnotes.home-server-update"
root="$HOME/Library/Application Support/Standard Notes Home Server Updates"
domain="gui/$(id -u)"
label=org.standardnotes.home-server-update
agents="$HOME/Library/LaunchAgents"
operator=$(id -un)
case "$operator" in ''|*[!a-zA-Z0-9_-]*|sn-build) fail "Expected a separate service user with a standard short name." ;; esac
if launchctl print "$domain/$label" >/dev/null 2>&1 || [ -e "$root/transaction" ]; then
  fail "Let the updater finish and unload the update agent before reinstalling."
fi
if [ "$mode" = enable ]; then
  launchctl print "$domain/org.standardnotes.home-server" >/dev/null || fail "Start the service LaunchAgent first."
fi
id sn-build >/dev/null
case " $(id -Gn sn-build) " in *" admin "*) fail "Remove sn-build from admin." ;; esac
[ "$(dscl . -read /Users/sn-build UserShell)" = 'UserShell: /usr/bin/false' ] || fail "Set the sn-build shell as in the build guide."
grants=$(sudo /usr/bin/env LC_ALL=C /usr/bin/sudo -n -l -U sn-build 2>&1) || :
case "$grants" in *'User sn-build is not allowed to run sudo on '*) ;; *) fail "Cannot confirm sn-build has no sudo grants: $grants" ;; esac
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
printf '%s ALL=(sn-build) TIMEOUT=30m NOPASSWD: NOSETENV: %s/worker ""\n' "$operator" "$tools" > "$tmp/rule"
sudo /usr/sbin/visudo -cf "$tmp/rule"
# With umask 077, install -d can create an implicit parent with mode 0700.
[ ! -L "$helper_parent" ] || fail "Expected a directory at $helper_parent, found a symlink."
if [ ! -e "$helper_parent" ]; then
  sudo install -d -o root -g wheel -m 755 "$helper_parent"
fi
if [ ! -d "$helper_parent" ] || [ "$(stat -f %u "$helper_parent")" != 0 ]; then
  fail "Expected a root-owned directory at $helper_parent."
fi
[ -x "$helper_parent" ] || fail "$operator needs search access to $helper_parent."
sudo -u sn-build /bin/test -x "$helper_parent" || fail "sn-build needs search access to $helper_parent."
sudo install -d -o root -g wheel -m 755 "$tools"
for name in test-build-account.sh test-standalone.py start.sh seatbelt-exec.sh home-server.sb \
            build-account.sb worker nightly-update.py install-updater.sh; do
  sudo install -S -o root -g wheel -m 755 "$here/$name" "$tools/$name"
done
sudo install -S -o root -g wheel -m 440 "$tmp/rule" /private/etc/sudoers.d/sn-home-server-build
sudo /usr/sbin/visudo -c
[ "$mode" = enable ] || exit 0
mkdir -p "$agents" "$root"
chmod 700 "$root"
/usr/bin/python3 -I - "$agents/$label.plist" "$tools" "$root" "$label" <<'PY'
from pathlib import Path
import os, plistlib, sys, tempfile
path, tools, root = map(Path, sys.argv[1:4])
job = dict(Label=sys.argv[4], ProgramArguments=["/usr/bin/python3", "-I", str(tools / "nightly-update.py")],
           RunAtLoad=True, StartInterval=1800, StartCalendarInterval=dict(Hour=3, Minute=0),
           EnvironmentVariables=dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", GIT_TERMINAL_PROMPT="0",
                                     GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1"),
           StandardOutPath=str(root / "update.log"), StandardErrorPath=str(root / "update.error.log"))
with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
    plistlib.dump(job, out)
os.replace(out.name, path)
PY
launchctl bootstrap "$domain" "$agents/$label.plist"
echo "Updater loaded. Logs are in $root"
