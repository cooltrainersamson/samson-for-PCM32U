#!/usr/bin/env bash
# The engine with a simulated cable and ECU instead of real ones, for `npm run dev:sim`. What you flash to it is
# gone when the app closes. Reading and flashing need the flash program here too, because it really runs.
#
# The ECU holds the full dump in SIM_DUMP. Without one it is the DJTF of tests/dumps if that is there, or else a
# made-up one. The cable is a TOPDON X3. SIM_ADAPTER=obdlink or SIM_ADAPTER=elm327 makes it one of those instead.
# Needs requirements-dev.txt.
set -euo pipefail
cd "$(dirname "$0")"

PY=python3
for p in ${PYTHON:+"$PYTHON"} python3 /usr/local/bin/python3 /opt/homebrew/bin/python3; do
  if "$p" -c "import numpy, serial, unicorn, usb" 2>/dev/null; then PY="$p"; break; fi
done

chip="$(mktemp -d)"
trap 'rm -rf "${chip:?}"' EXIT
if [[ -n "${SIM_DUMP:-}" ]]; then
  cat "$SIM_DUMP" > "$chip/flash.bin"
elif [[ -f tests/dumps/DJTF.bin && -f tests/dumps/DJTF.sa3.bin ]]; then
  cat tests/dumps/DJTF.bin > "$chip/flash.bin"
  dd if=tests/dumps/DJTF.sa3.bin of="$chip/flash.bin" bs=32768 seek=1 conv=notrunc 2>/dev/null
else
  "$PY" -m tests.made_up_ecu "$chip/flash.bin"
fi
if [[ -n "${SIM_ADAPTER:-}" ]]; then echo "$SIM_ADAPTER" > "$chip/adapter"; fi
"$PY" -m pcm_tuner.sim "$chip"
