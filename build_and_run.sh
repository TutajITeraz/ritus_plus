#!/usr/bin/env bash
# Build the web interface, copy it into the server's static folder and start
# the server (ritus-server/run_server.sh).
#
# For the run, SERVER_URL in ritus-client/src/config.js and
# ritus-server/config.py is switched to the local server (the remote line is
# commented out). When the script ends - Ctrl+C, a failed build or the server
# stopping - both files are switched back to the remote server.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
CLIENT="$ROOT/ritus-client"
SERVER="$ROOT/ritus-server"
CONFIG_JS="$CLIENT/src/config.js"
CONFIG_PY="$SERVER/config.py"

# set_server_url <local|remote> <file> <comment prefix>
# Uncomments the SERVER_URL line of the chosen kind and comments out the other
# (a line pointing at 127.0.0.1 / localhost is the local one).
set_server_url() {
  MODE="$1" C="$3" perl -pi -e '
    if (/SERVER_URL\s*=/) {
      my $is_local = /127\.0\.0\.1|localhost/;
      s/^(\s*)(?:#|\/\/)\s*/$1/;
      $_ = "$ENV{C}$_" if (($ENV{MODE} eq "local") xor $is_local);
    }' "$2"
}

use_server() {
  set_server_url "$1" "$CONFIG_JS" "//"
  set_server_url "$1" "$CONFIG_PY" "#"
}

restore_remote() {
  trap - EXIT INT TERM
  echo
  echo "==> Switching SERVER_URL back to the remote server"
  use_server remote
}
trap restore_remote EXIT
trap 'exit 130' INT TERM

echo "==> Switching SERVER_URL to the local server"
use_server local
grep -h "SERVER_URL" "$CONFIG_JS" "$CONFIG_PY" | sed 's/^/    /'

echo "==> Building the interface"
cd "$CLIENT"
[ -d node_modules ] || npm install
npm run build

echo "==> Copying the build to ritus-server/static"
mkdir -p "$SERVER/static"
rm -rf "$SERVER/static/assets"          # drop old hashed bundles
cp -R "$CLIENT/dist/." "$SERVER/static/"

echo "==> Starting the server (Ctrl+C to stop)"
cd "$SERVER"
bash ./run_server.sh
