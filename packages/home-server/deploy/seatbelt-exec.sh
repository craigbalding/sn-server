#!/bin/sh
set -eu

state=$1
port=$2
shift 2

repo=$(CDPATH='' cd -- "$(dirname -- "$0")/../../.." && pwd -P)
node_bin=$(command -v "${SN_NODE_BIN:-node}")
realpath_bin=$(command -v realpath) || {
  printf '%s\n' 'Seatbelt startup requires realpath on PATH.' >&2
  exit 1
}
node_path=$("$realpath_bin" "$node_bin")
case "$node_path" in
  */Cellar/node@24/*/bin/node) brew_prefix=${node_path%/Cellar/node@24/*} ;;
  */Cellar/node/*/bin/node) brew_prefix=${node_path%/Cellar/node/*} ;;
  *)
    printf '%s\n' 'Seatbelt requires Node installed in a Homebrew Cellar. Set SN_NODE_BIN to its executable.' >&2
    exit 1
    ;;
esac

state=$("$realpath_bin" "$state")
home=$("$realpath_bin" "${HOME:?HOME is required}")
case "$state/" in
  "$repo/"*|/) printf '%s\n' 'Use a private state directory outside the checkout.' >&2; exit 1 ;;
esac
for protected in "$repo" "$home" "$brew_prefix"; do
  case "$protected/" in
    "$state/"*) printf '%s\n' 'Use a dedicated state directory, separate from the home, checkout and runtime roots.' >&2; exit 1 ;;
  esac
done
case "$state/" in
  "$brew_prefix/"*) printf '%s\n' 'Keep state outside the Homebrew prefix.' >&2; exit 1 ;;
esac
if [ ! -d "$state" ] || [ "$(/usr/bin/stat -f '%u:%Lp' "$state")" != "$(id -u):700" ]; then
  printf '%s\n' 'Create the state directory with mode 700 as the service user before starting.' >&2
  exit 1
fi

case "$port" in
  ''|*[!0-9]*) printf '%s\n' 'Seatbelt requires a numeric listener port.' >&2; exit 1 ;;
esac

# Node can query its working directory before the app starts.
cd "$state"

exec /usr/bin/sandbox-exec -f "$repo/packages/home-server/deploy/home-server.sb" \
  -D "NODE=$node_path" -D "REPO=$repo" -D "STATE=$state" \
  -D "BREW_PREFIX=$brew_prefix" -D "CELLAR=$brew_prefix/Cellar" \
  -D "LISTENER=localhost:$port" "$node_path" "$@"
