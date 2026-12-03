#!/bin/sh
set -eu
export NODE_ENV=production

repo=$(CDPATH='' cd -- "$(dirname -- "$0")/../../.." && pwd)
node_bin=${SN_NODE_BIN:-node}
exec "$node_bin" --require "$repo/.pnp.cjs" "$repo/packages/home-server/dist/bin/standalone.js" "$@"
