#!/bin/sh
set -eu
export NODE_ENV=production

repo=$(CDPATH='' cd -- "$(dirname -- "$0")/../../.." && pwd)
node_bin=${SN_NODE_BIN:-node}
if [ "$(uname -s)" = Darwin ]; then
  port=${3:-3127}
  if [ "$port" = --provision-files ]; then
    port=${8-13128}
  fi
  exec "$repo/packages/home-server/deploy/seatbelt-exec.sh" "${1:?State directory is required}" "$port" \
    --require "$repo/.pnp.cjs" "$repo/packages/home-server/dist/bin/standalone.js" "$@"
fi
exec "$node_bin" --require "$repo/.pnp.cjs" "$repo/packages/home-server/dist/bin/standalone.js" "$@"
