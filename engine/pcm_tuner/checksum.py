"""pcm_tuner.checksum — the ECU's checksum of its own flash, and how to keep it right after an edit.

If it is wrong the ECU sets P0601 and limits engine power. It is the 16-bit sum of all big-endian words in some
ranges, which must come out as zero. There are two lists of ranges: A covers the software, B the calibration.
Where they are differs from one ECU to the next. An edit is balanced by changing one spare word in the same
list; which word is spare is proven in tabledefs.find_comp_slot(). Offline only.
"""
from __future__ import annotations


class ChecksumError(ValueError):
    """The checksum can't be found, or not corrected safely."""


def _rd32(img: bytes, o: int) -> int:
    return (img[o] << 24) | (img[o + 1] << 16) | (img[o + 2] << 8) | img[o + 3]


def parse_ranges(img: bytes, base: int, maxpairs: int = 8) -> list[tuple[int, int]]:
    """The list at `base`: [(start, end)], the end not included. A pair of zeros closes it."""
    out: list[tuple[int, int]] = []
    o = base
    for _ in range(maxpairs):
        s, e = _rd32(img, o), _rd32(img, o + 4)
        o += 8
        if s == 0 and e == 0:
            break
        out.append((s, e))
    return out


def table_sum(img: bytes, ranges: list[tuple[int, int]]) -> int:
    """What the ECU gets for these ranges. Zero is right."""
    acc = 0
    for lo, hi in ranges:
        hi = min(hi, len(img))
        for i in range(lo, hi, 2):
            acc = (acc + ((img[i] << 8) | img[i + 1])) & 0xFFFF
    return acc


def find_checksum_dir(image: bytes) -> tuple[int, int]:
    """Where lists A and B are. A is recognised by its ranges: from 0, from 0x20000 and from 0x90000. B
    follows it and starts with the calibration, at 0x8000."""
    n = len(image)
    for a in range(0, n - 40, 2):
        if (_rd32(image, a) == 0
                and 0 < _rd32(image, a + 4) < 0x10000
                and _rd32(image, a + 8) == 0x00020000
                and _rd32(image, a + 16) == 0x00090000
                and _rd32(image, a + 24) == 0
                and _rd32(image, a + 28) == 0
                and _rd32(image, a + 32) == 0x00008000):
            return a, a + 32

    # The same with more ranges in A.
    for a in range(0, n - 8, 2):
        if _rd32(image, a) != 0x00020000:
            continue
        saw_90 = False
        o = a + 8
        for _ in range(8):
            if o + 8 > n:
                break
            s, e = _rd32(image, o), _rd32(image, o + 4)
            if s == 0 and e == 0:
                if saw_90 and o + 8 <= n and _rd32(image, o + 8) == 0x00008000:
                    base = a - 8
                    if base >= 0 and _rd32(image, base) == 0:
                        return base, o + 8
                break
            if s == 0x00090000:
                saw_90 = True
            o += 8

    raise ChecksumError("the ECU's list of checksum ranges was not found")


def _in_span(addr: int, ranges: list[tuple[int, int]]) -> bool:
    return any(lo <= addr < hi for lo, hi in ranges)


def _apply_edits(image: bytes, edits: dict[int, int]) -> bytearray:
    buf = bytearray(image)
    n = len(buf)
    for a, b in edits.items():
        if not (0 <= a < n):
            raise ChecksumError(f"edit address 0x{a:06X} is outside the image")
        if not (0 <= b <= 0xFF):
            raise ChecksumError(f"edit value 0x{b:X} at 0x{a:06X} is not a byte")
        buf[a] = b
    return buf


def compute_comp(image: bytes, edits: dict[int, int], *, comp_slots: dict[str, int]) -> dict[int, int]:
    """{address: word} that brings each list which `edits` {address: byte} touch back to zero.

    `image` is right before the edits. comp_slots {"B": address} names the spare word to use for a list. It must
    be FFFF, inside that list's ranges and not edited itself."""
    image = bytes(image)
    if not edits:
        return {}

    desc_a, desc_b = find_checksum_dir(image)
    edited = _apply_edits(image, edits)

    out: dict[int, int] = {}
    for tag, desc in (("A", desc_a), ("B", desc_b)):
        ranges = parse_ranges(image, desc)
        if not ranges or not any(_in_span(a, ranges) for a in edits):
            continue
        slot = comp_slots.get(tag)
        if slot is None:
            raise ChecksumError(f"an edit changes checksum {tag}, and no spare word is known for that one")
        if not _in_span(slot, ranges):
            raise ChecksumError(f"the spare word 0x{slot:06X} is not covered by checksum {tag}")
        if slot in edits or (slot + 1) in edits:
            raise ChecksumError(f"the spare word 0x{slot:06X} is edited too")
        if not (image[slot] == 0xFF and image[slot + 1] == 0xFF):
            raise ChecksumError(f"the spare word 0x{slot:06X} is already used")

        S = table_sum(bytes(edited), ranges)         # with the spare word still FFFF
        comp = (0xFFFF - S) & 0xFFFF

        edited[slot], edited[slot + 1] = (comp >> 8) & 0xFF, comp & 0xFF
        if table_sum(bytes(edited), ranges) != 0:
            raise ChecksumError(f"checksum {tag} does not come out as zero")
        edited[slot] = edited[slot + 1] = 0xFF
        out[slot] = comp

    return out
