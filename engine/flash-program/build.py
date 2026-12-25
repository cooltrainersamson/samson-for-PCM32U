#!/usr/bin/env python3
"""Build Samson's own flash program: samson_flash.s -> samson_flash.bin.

    python3 build.py            build it, and say what goes into PROVEN in ../pcm_tuner/live.py
    python3 build.py --check    build it, but only say whether samson_flash.bin is what the source gives

Needs GNU binutils for the 68000 family: `brew install m68k-elf-binutils`, or on Debian `binutils-m68k-linux-gnu`.
There is no compiler in this, so anybody can check the file in the repository.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE, BINARY = os.path.join(HERE, "samson_flash.s"), os.path.join(HERE, "samson_flash.bin")
#: The program is at 0xFF8000 and keeps its tables from 0xFF9000 on.
LONGEST = 0x1000


class CantBuild(Exception):
    pass


def tool(name: str) -> str:
    """The assembler, or whichever of its companions."""
    for prefix in ("m68k-elf-", "/opt/homebrew/bin/m68k-elf-", "/usr/local/bin/m68k-elf-", "m68k-linux-gnu-"):
        if found := shutil.which(prefix + name):
            return found
    raise CantBuild(f"no {name} for the 68000 family: brew install m68k-elf-binutils")


def crc(data: bytes) -> int:
    """The CRC the program uses: polynomial 04C11DB7, highest bit first, from 0."""
    c = 0
    for b in data:
        c ^= b << 24
        for _ in range(8):
            c = (c << 1 ^ 0x04C11DB7) & 0xFFFFFFFF if c & 0x80000000 else c << 1
    return c


def build(source: str = SOURCE) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        obj, out = os.path.join(tmp, "program.o"), os.path.join(tmp, "program.bin")
        # For this processor only: it knows less than a 68020, which is what the simulator has.
        subprocess.run([tool("as"), "-mcpu=68332", "--fatal-warnings", source, "-o", obj], check=True)
        if b"R_68K" in subprocess.run([tool("objdump"), "-r", obj], check=True, stdout=subprocess.PIPE).stdout:
            raise CantBuild("the program holds an absolute reference to itself, and nothing here would fill that in")
        subprocess.run([tool("objcopy"), "-O", "binary", "-j", ".text", obj, out], check=True)
        with open(out, "rb") as f:
            code = f.read()
    if len(code) % 4 or code[-4:] != bytes(4):
        raise CantBuild("the source has to end with an empty long word for the CRC")
    if len(code) > LONGEST:
        raise CantBuild(f"{len(code)} bytes are too many: its own tables start {LONGEST} bytes behind its start")
    return code[:-4] + crc(code[:-4]).to_bytes(4, "big")


def main() -> int:
    if sys.argv[1:] not in ([], ["--check"]):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        program = build()
    except (CantBuild, subprocess.CalledProcessError) as e:
        print(f"not built: {e}", file=sys.stderr)
        return 1
    digest = hashlib.sha256(program).hexdigest()
    if sys.argv[1:]:
        with open(BINARY, "rb") as f:
            same = f.read() == program
        print("samson_flash.bin is " + ("what the source gives" if same else "NOT what the source gives"))
        return not same
    with open(BINARY, "wb") as f:
        f.write(program)
    print(f"samson_flash.bin: {len(program)} bytes, SHA-256 {digest}")
    with open(os.path.join(HERE, "..", "pcm_tuner", "live.py")) as f:
        if digest not in f.read():
            print("Put that into ../pcm_tuner/live.py. Until then Samson refuses to load this version.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
