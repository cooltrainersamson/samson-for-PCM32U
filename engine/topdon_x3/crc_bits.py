"""Tables of bits for the CRCs. A CRC is linear, so what a byte adds to it is the sum (XOR) of one row for each of its bits
that is set. A table is a list of rows, and a row is a 32-bit number."""
import json
import os
import struct

_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "x3_crc_tables.json")


def rows(raw: bytes) -> list[int]:
    return list(struct.unpack(f"<{len(raw) // 4}I", raw))


def add_up(table: list[int], bits: int) -> int:
    """The sum of the rows whose bit is set."""
    total = 0
    while bits:
        lowest = bits & -bits
        total ^= table[lowest.bit_length() - 1]
        bits ^= lowest
    return total


def captured() -> tuple[int, dict[int, list[int]]]:
    """(the constant of the 40-byte frames, {length of a frame: the rows of its bytes, eight for each}), as solved from
    captured frames."""
    with open(_FILE) as f:
        found = json.load(f)
    return int(found["constant"], 16), {int(length): rows(bytes.fromhex(table)) for length, table in found["rows"].items()}
