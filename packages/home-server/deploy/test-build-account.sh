#!/bin/sh
# Run as the operator in a reviewed checkout, with a dedicated Standard account.
set -eu
fail() { echo "$*" >&2; exit 1; }
[ "$(uname -sm)" = "Darwin arm64" ] || fail "This test needs an Apple Silicon Mac."
[ "$(id -u)" != 0 ] || fail "Start from your ordinary administrator terminal."
builder=sn-build
uid=$(id -u "$builder")
if [ "$uid" -eq 0 ] || [ "$uid" = "$(id -u)" ]; then fail "Use a separate Standard account."; fi
case " $(id -Gn "$builder") " in *" admin "*) fail "$builder belongs to admin." ;; esac
[ "$(/usr/bin/dscl . -read "/Users/$builder" UserShell)" = "UserShell: /usr/bin/false" ] ||
  fail "$builder needs the noninteractive shell in the guide."
# Both entry points lock the same file for the lifetime of the build shell.
build_lock="/Users/Shared/.org.standardnotes.home-server-build-$uid.lock"
if [ ! -e "$build_lock" ]; then
  (umask 022; set -C; : > "$build_lock") 2>/dev/null || [ -f "$build_lock" ] || fail "Cannot create $build_lock"
fi
if [ ! -f "$build_lock" ] || [ -L "$build_lock" ]; then fail "Expected a regular file at $build_lock"; fi
exec 9<"$build_lock"
/usr/bin/python3 -I - <<'PY'
import fcntl, os, sys
try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print("A Home Server build is already running.", file=sys.stderr)
    sys.exit(os.EX_TEMPFAIL)
PY
tools=/Library/PrivilegedHelperTools/org.standardnotes.home-server-update
destination=
case "$#" in
  0)
    sudo -v
    sudo_list=$(sudo /usr/bin/env LC_ALL=C /usr/bin/sudo -n -l -U "$builder" 2>&1) || :
    case "$sudo_list" in *"User $builder is not allowed to run sudo on "*) ;; *) fail "Cannot confirm $builder has no sudo grants: $sudo_list" ;; esac
    repo=$(git rev-parse --show-toplevel)
    rev=$(git -C "$repo" rev-parse HEAD)
    ;;
  4)
    [ "$1" = --unattended ] || fail "Expected --unattended MIRROR COMMIT DESTINATION"
    repo=$2 rev=$3 destination=$4
    [ ! -e "$destination" ] || fail "Release already exists"
    ;;
  *) fail "Run without arguments for the interactive build." ;;
esac
node=/opt/homebrew/opt/node@24/bin/node
[ -x "$node" ] || fail "Install Homebrew node@24 first."
# Exercise dyld as the builder before starting any project code. The unattended worker does this itself.
if [ -z "$destination" ]; then
  (cd / && sudo -u "$builder" /usr/bin/env -i PATH=/usr/bin:/bin "$node" --version) ||
    fail "Node cannot start as $builder before Seatbelt. Check the Homebrew libraries named by dyld."
fi
umask 077
lab=$(mktemp -d /private/tmp/sn-build.XXXXXXXX)
work=$lab/work
echo "Disposable test directory: $lab"
mkdir -m 755 "$work"
if [ -n "$destination" ]; then
  trap 'rm -rf "$lab"' EXIT
  # Only the builder can traverse this private parent in addition to its owner.
  chmod +a "user:$builder allow search,readattr" "$lab"
  chmod +a "user:$builder allow list,search,add_file,add_subdirectory,delete_child,readattr" "$work"
  # The operator needs to collect output and remove builder-owned scratch.
  chmod +a "user:$(id -un) allow list,search,delete_child,readattr,directory_inherit" "$work"
else
  sudo chown "$builder" "$work"
fi
deploy=packages/home-server/deploy
git -C "$repo" archive -o "$lab/source.tar" "$rev"
git -C "$repo" show "$rev:$deploy/build-account.sb" > "$lab/build.sb"
asset=napi-v6-darwin-unknown-arm64
curl -qfsSL --max-time 180 --proto '=https' --proto-redir '=https' -o "$lab/sqlite.tgz" \
  "https://github.com/TryGhost/node-sqlite3/releases/download/v5.1.6/$asset.tar.gz"
(cd "$lab" && echo '2e6d219ba28115aca02961a4395a958c5bcc870017c955662f8c1ed56817ab05  sqlite.tgz' | shasum -a 256 -c -)
/usr/bin/tar -xzOf "$lab/sqlite.tgz" "$asset/node_sqlite3.node" > "$lab/sqlite.node"
printf 'disposable boundary probe\n' > "$lab/outside"
chmod 644 "$lab/source.tar" "$lab/build.sb" "$lab/sqlite.node"
chmod 666 "$lab/outside"
run_builder() {
  if [ -n "$destination" ]; then
    sudo -kn -u "$builder" "$tools/worker"
  else
    sudo -u "$builder" /usr/bin/env -i HOME="$work/.home" TMPDIR="$work/.tmp" \
      PATH="/opt/homebrew/opt/node@24/bin:/usr/bin:/bin" CI=1 YARN_ENABLE_NETWORK=0 \
      /usr/bin/sandbox-exec -D "WORK=$work" -D "SOURCE=$lab/source.tar" -D "SQLITE=$lab/sqlite.node" \
      -f "$lab/build.sb" /bin/sh -eu -s -- "$lab" "$uid" "$asset"
  fi
}
if [ -z "$destination" ]; then
  chmod 711 "$lab"
  sudo -u "$builder" /bin/test -r "$lab/outside"
  sudo -u "$builder" /bin/test -w "$lab/outside"
fi
echo "Commit $rev, macOS $(sw_vers -productVersion) ($(sw_vers -buildVersion)), builder UID $uid"
(
  cd "$work"
  run_builder <<'BUILD'
lab=$1 uid=$2 asset=$3
umask 022
mkdir "$HOME" "$TMPDIR"
node - "$lab/outside" "$uid" <<'PROBE'
const assert = require('node:assert/strict')
const fs = require('node:fs')
const net = require('node:net')
const [file, uid] = process.argv.slice(2)
assert.equal(process.getuid(), Number(uid))
assert.equal(process.arch, 'arm64')
assert.equal(process.versions.node.split('.')[0], '24')
const denied = e => ['EPERM', 'EACCES'].includes(e.code)
assert.throws(() => fs.readFileSync(file), denied)
assert.throws(() => fs.closeSync(fs.openSync(file, 'a')), denied)
const socket = net.connect(443, '127.0.0.1')
socket.on('connect', () => { socket.destroy(); assert.fail('Unexpected TCP access') })
socket.on('error', e => { assert.ok(denied(e), e.message); console.log('PASS build boundary', process.version) })
PROBE
tar -xf "$lab/source.tar"
yarn() { node .yarn/releases/yarn-4.0.2.cjs "$@"; }
yarn install --immutable --mode=skip-build
for sqlite in .yarn/unplugged/*/node_modules/sqlite3; do
  [ -f "$sqlite/package.json" ] || { echo "Yarn did not unpack sqlite3." >&2; exit 1; }
  version=$(node -p 'require(process.argv[1]).version' "$PWD/$sqlite/package.json")
  [ "$version" = 5.1.6 ] || { echo "The staged binding is for sqlite3 5.1.6. Found $version." >&2; exit 1; }
  mkdir -p "$sqlite/lib/binding/$asset"
  cp "$lab/sqlite.node" "$sqlite/lib/binding/$asset/node_sqlite3.node"
done
yarn workspaces foreach -Rpt --from @standardnotes/home-server run build
yarn workspace @standardnotes/auth-server node -e '
  const db = new (require("sqlite3").Database)(":memory:")
  db.get("SELECT sqlite_version() AS version", (err, row) => {
    if (err) throw err
    console.log("PASS SQLite", row.version)
    db.close()
  })'
BUILD
)
# The service user takes only generated directories. All scripts that execute
# before runtime Seatbelt, the profile, PnP loader and cache come from Git.
release=${destination:-$lab/release}
mkdir -m 700 "$release"
tar -xf "$lab/source.tar" -C "$release"
cmp "$work/.pnp.cjs" "$release/.pnp.cjs"
/usr/bin/rsync -r --include='/.yarn/' --include='/.yarn/unplugged/' --include='/.yarn/unplugged/**' \
  --include='/packages/' --include='/packages/*/' --include='/packages/*/dist/' --include='/packages/*/dist/**' \
  --exclude='*' "$work/" "$release/"
if [ -n "$destination" ]; then
  for name in test-standalone.py start.sh seatbelt-exec.sh home-server.sb; do
    cmp "$tools/$name" "$release/$deploy/$name"
  done
fi
PATH="/opt/homebrew/opt/openssl@3/bin:/opt/homebrew/opt/openssl@4/bin:$PATH" SN_NODE_BIN="$node" python3 -I "$release/$deploy/test-standalone.py"
if [ -n "$destination" ]; then
  echo "PASS $rev: tested release is in $release"
else
  echo "PASS $rev: isolated build and service-user test. Test files are in $lab"
fi
