"""A made-up ECU, for tests and for trying the app without a dump of a real one.

It has what the engine looks for in an image and nothing else: the instructions that use each table, as
tabledefs.CODE spells them, tables with plausible numbers, the lists of trouble codes and checksums, and an ID
page. The rest is noise. None of it comes from an ECU, and its code does not run.

    python3 -m tests.made_up_ecu ecu.bin
"""
from __future__ import annotations

import random
import sys

from pcm_tuner import dtc, formats, layouts, tabledefs
from pcm_tuner.checksum import table_sum

SOFTWARE, CALIBRATION = [(0, 0x4000), (0x20000, 0x90000), (0x90000, 0xC0000)], [(0x8000, 0x18A00)]
#: What the first and the last cell of each table hold. Those in between lie on a line.
VALUES = {
    "maf": (0.5, 240), "maf_trim": (1, 1), "air_model": (2, 240), "air_model_iat": (1.12, 0.8), "map_model": (30, 99),
    "afr_open": (14.6, 11.8), "afr_open_ect": (0.8, 1), "rear_o2": (50, 50), "spark_main": (8, 40), "spark_ect": (6, -4), "spark_iat": (3, -6),
    "spark_idle": (12, 20), "spark_idle_ect": (5, -3), "pe_afr": (12.8, 10.5), "pe_ect": (0.9, 0.99), "pe_throttle": (60, 20),
    "pe_delay": (10, 10), "pe_skip": (30, 10), "pe_rpm": (5000, 5000), "rev_limit": (6600, 6300), "speed_limit": (200, 190),
    "idle_gear": (1300, 700), "idle_load": (1350, 750), "idle_park": (1400, 750), "inj_flow": (3.3, 3.3), "inj_volts": (1.33, 0.96),
    "inj_short": (1.15, 1),
}
CODES_ON = (*dtc.MANUAL_SWAP, 0x0101, 0x0300, 0x0420, 0x0565, 0x0601, 0x1271)
CODES_OFF = (0x0410,)


def word(n: int) -> bytes:
    return (n & 0xFFFF).to_bytes(2, "big")


def long(n: int) -> bytes:
    return n.to_bytes(4, "big")


def build() -> bytes:
    noise = random.Random(1)
    img = bytearray(b"\xff" * 0x100000)
    for lo, hi in SOFTWARE + CALIBRATION:
        img[lo:hi] = noise.randbytes(hi - lo)
    free = {"calibration": 0x8100, "software": 0x30000}

    def put(where: str, data: bytes) -> int:
        at = free[where]
        img[at:at + len(data)] = data
        free[where] += len(data) + 0x20
        return at

    # The tables. `named` is what the names in tabledefs.CODE stand for.
    named: dict[str, int] = {}
    records: dict[str, list[int]] = {}       # the axis records that belong to a table
    for d in tabledefs.DEFS:
        first, last = VALUES[d.name]
        n = d.rows * d.cols
        cells = [word(formats.encode(d.encoding, first + (last - first) * i / max(1, n - 1))) for i in range(n)]
        for name, cell in zip(d.cells, cells):
            named[name] = put("calibration", cell)
        for name, header, axes in () if d.cells else d.pieces():
            size = header[0] * header[1] if len(header) == 2 else header[0]
            named[name] = put("calibration", b"".join(map(word, header)) + b"".join(cells[:size]))
            cells = cells[size - 1:]                         # a curve's next piece starts where this one ends
            records[name] = [put("software", b"".join(map(word, axis))) for axis in axes]
    named["TRANSMISSION"] = put("calibration", b"\x01\x00")

    # The ECU's OBD-II data table, with a routine for each item that reads one word in RAM.
    ram = iter(range(0x9000, 0xA000, 2))
    items = b""
    for item, name in ((0x0B, "-"), (0x0C, "RPM"), (0x0D, "SPEED"), (0x0E, "-"), (0x0F, "-"), (0x10, "AIRFLOW")):
        named[name] = next(ram)
        items += word(item) + bytes(4) + long(put("software", b"\x30\x38" + word(named[name]) + b"\x4e\x75"))
    put("software", items)

    # The code that uses the tables. Each piece is a routine that also looks at its tables' axis records.
    for text in tabledefs.CODE:
        code, looks_at = b"", []
        for token in text.split():
            name = token.lstrip("=@")
            if token == "~":
                code += b"\x4e\x71"
            elif token[0] == "+":
                pass                                         # room for other code
            elif name.isupper():
                if name not in named:
                    named[name] = next(ram)
                looks_at += records.get(name, [])
                code += long(named[name]) if token[0] == "@" else word(named[name])
            else:
                code += bytes.fromhex(token.replace(".", "0"))
        put("software", b"\x4e\x75" + b"".join(b"\x41\xf9" + long(at) for at in looks_at) + code + b"\x4e\x75")

    # A 13 x 19 map that nothing uses, because its check is switched off. The checksum word goes in there.
    spare, off, ram_word = put("calibration", word(19) + word(13) + b"\xff\xff" * (19 * 13)), put("calibration", bytes(2)), word(next(ram))
    put("software", b"\x28\x7c" + long(spare) + b"\x31\xc2" + ram_word + b"\xbc\x78" + ram_word + b"\x63\x12\x10\x39" + long(off) + b"\x53\x00")

    # The trouble codes, and the check that every one of them goes through.
    first = put("calibration", b"".join(bytes([0xC0 if code in CODES_ON else 0, 0]) + word(code) for code in CODES_ON + CODES_OFF))
    blocks = [first + 4 * i for i in range(len(CODES_ON + CODES_OFF))]
    listed = put("software", b"".join(map(long, blocks)) + long(len(blocks)))
    put("software", b"\x20\x7c" + long(listed) + bytes.fromhex("48c445f04c0028521014ec88c0bc00000003"))

    # Who it is, where it starts, and its lists of checksums.
    img[0:8] = long(0xFFFFC000) + long(0x400)
    page = bytearray(0x400)
    page[0:2], page[0x0A:0x0E], page[0x4A:0x54], page[0x56:0x67] = b"\x80\x80", b"MADE", b"MADEUPECU1", b"MADEUPVIN00000001"
    img[0x4000:0x4400] = page
    text = b"MADE" + bytes(4) + b"02 UESUS AT"
    img[0x18200:0x18236] = text.ljust(0x18, b"\0") + b"LWB".ljust(20) + b"SWIMADEUP0"
    lists = b"".join(long(lo) + long(hi) for lo, hi in SOFTWARE + [(0, 0)] + CALIBRATION + [(0, 0)])
    img[0x24100:0x24100 + len(lists)] = lists
    for ranges, spare_word in ((SOFTWARE, 0x2F000), (CALIBRATION, 0x18900)):
        img[spare_word:spare_word + 2] = bytes(2)
        img[spare_word:spare_word + 2] = word(-table_sum(bytes(img), ranges))
    assert free["calibration"] < 0x10000 and free["software"] < 0x90000
    return bytes(img)


def layout(img: bytes) -> layouts.Layout:
    """Where it keeps everything, in the form that layouts.py has it for real ones."""
    names = {token[1:] for line in tabledefs.CODE for token in line.split() if token[0] == "@"}
    found, codes = tabledefs._from_code(img)[0], dtc.enumerate_dtcs(img)
    return layouts.Layout({name: found[name] for name in names}, (min(a for c in codes for a in c.addrs), sum(len(c.addrs) for c in codes)),
                          CALIBRATION[0][1], tabledefs._spare_map(img))


if __name__ == "__main__":
    with open(sys.argv[1], "wb") as out:
        out.write(build())
