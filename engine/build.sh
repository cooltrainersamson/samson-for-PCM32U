#!/usr/bin/env bash
# Pack the engine into one file that needs no Python, dist/pcm-tuner-engine. The app is shipped with it.
#
#   ./build.sh              for everyone. The flash program may not be passed on, so it is not in there and the
#                           app can't read a whole ECU or write to one
#   ./build.sh --own-use    with the flash program, if you have it. Don't pass such a build on
#   ./build.sh --trial      with Samson's own flash program instead, which no real ECU has run yet. The app uses it then
#
# Needs libusb and requirements-dev.txt. PYTHON chooses the Python to build with.
set -euo pipefail
cd "$(dirname "$0")"

export SAMSON_FLASH_PROGRAM=""
case "${1:-}" in
  "") ;;
  --own-use) [[ ! -f flash-program/pcm32u_write_kernel.bin ]] || SAMSON_FLASH_PROGRAM=flash-program/pcm32u_write_kernel.bin ;;
  --trial) SAMSON_FLASH_PROGRAM=flash-program/samson_flash.bin ;;
  *) echo "usage: $0 [--own-use | --trial]" >&2; exit 2 ;;
esac

PY=""
for p in ${PYTHON:+"$PYTHON"} python3 /usr/local/bin/python3 /opt/homebrew/bin/python3; do
  if "$p" -c "import PyInstaller, numpy, serial, usb" 2>/dev/null; then PY="$p"; break; fi
done
if [[ -z $PY ]]; then
  echo "This needs a Python with the packages in engine/requirements-dev.txt:" >&2
  echo "  python3 -m pip install -r engine/requirements-dev.txt" >&2
  exit 1
fi

"$PY" -m PyInstaller --noconfirm --clean --log-level WARN --distpath dist --workpath dist/work pcm-tuner-engine.spec

# Have the finished file check itself: is the driver complete, and does it find its way in an ECU?
ecu="$(mktemp)"
trap 'rm -f "$ecu"' EXIT
"$PY" -m tests.made_up_ecu "$ecu"
printf '{"id":1,"cmd":"ping"}\n{"id":2,"cmd":"locate","args":{"path":"%s"}}\n' "$ecu" | dist/pcm-tuner-engine | "$PY" -c '
import json, os, sys
found = {e["key"]: e["value"] for e in map(json.loads, sys.stdin) if e["type"] == "result"}
engine, tables = found.get("engine", {}), len(found.get("dump", {}).get("tables", []))
problems = [] if engine and tables else ["it does not answer"]
if engine.get("driver_problem"):
    problems.append("the cable driver: " + engine["driver_problem"])
can_write = engine.get("flash_program_problem", "") is None
if can_write != bool(os.environ["SAMSON_FLASH_PROGRAM"]):
    problems.append("the flash program is " + ("in it, and should not be" if can_write else "not in it"))
print("engine/dist/pcm-tuner-engine:", "; ".join(problems) or f"complete, {tables} tables found, "
      + ("without the flash program" if not can_write else "with the flash program that is on trial"
         if os.environ["SAMSON_FLASH_PROGRAM"].endswith("samson_flash.bin") else "WITH the flash program: for your own use only"))
sys.exit(bool(problems))'
