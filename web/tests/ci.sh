#!/bin/sh
# Runs the sound tests on a machine without a sound card, like a GitHub runner: PipeWire starts with nothing to play on.
# Never run this on your own PC, it starts a second PipeWire. Usage: dbus-run-session -- web/tests/ci.sh
set -e
cd "$(dirname "$0")/../.."
export XDG_RUNTIME_DIR="$(mktemp -d)"
trap 'kill -INT $server; wait $server; kill $sound' EXIT # the server still needs the sound to clean up
pipewire & sound=$!
wireplumber & sound="$sound $!"
pipewire-pulse & sound="$sound $!"
for _ in $(seq 20); do pactl info >/dev/null 2>&1 && break; sleep 0.5; done
pactl load-module module-null-sink sink_name=speakers
pactl set-default-sink speakers

./server.py --help >/dev/null # downloads what it needs, so the start below is quick
./server.py & server=$!
for _ in $(seq 30); do curl -so /dev/null http://127.0.0.1:8765 && break; sleep 1; done
address="http://$(hostname -I | cut -d' ' -f1):8765"
node web/tests/e2e.mjs "$address"
node web/tests/microphone.mjs "$address"
