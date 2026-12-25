"""pcm_tuner.image — a read of an ECU's flash: open it, say whose it is, check it, build a tune on it.

It is all of the flash, or only the calibration, which is what every cable can read. Then the rest of the image is
blank, and layouts.py knows what otherwise the software in it would tell.

Offline only. Anything that goes wrong is raised as a Problem, worded for the user.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass

FLASH_SIZE = 0x100000
SA3 = (0x8000, 0x10000)      # the 32 KB calibration sector the cable flasher reads and writes
SA3_SIZE = SA3[1] - SA3[0]
CAL = (0x8000, 0x20000)      # both sectors of the calibration. The ECU's own software gives out these, and no other flash
CAL_SIZE = CAL[1] - CAL[0]
SPARE = (0xE0000, 0xF0000)   # the unused sector a new calibration is copied through
_SP_CPU, _SP_SWAPPED = b"\xff\xff\xc0\x00", b"\xff\xff\x00\xc0"   # reset stack pointer
#: How a calibration describes itself: its code, what it was made for, 24 bytes from the start that car's
#: options, and the version of the software it belongs to.
_CAL_ID = re.compile(rb"([A-Z]{4})\0{4}(\d\d.[A-Z]{3}[A-Z ]{3}[AM]T|\d{8})")
_CAL_MORE = re.compile(rb"([A-Z0-9 ]{20})(SWI[A-Z0-9]{7})")
_MODELS = {"UES": "Rodeo", "UBS": "Trooper", "UPS": "Axiom"}
#: What identity() looks at, for reading just that from a live ECU.
IDENTITY_AREAS = ((0x4000, 0x4400), (0x6000, 0x6400), (0x18000, 0x18800))
#: What an ECU's own software tells about itself (Mode 3C), and where told_identity() puts it: {what is asked for:
#: (address, number of bytes)}. The same in every version of the software that the tests know, whose own code
#: answers in tests/test_ecu_code.py.
TOLD = {
    0x01: (0x4056, 5), 0x02: (0x405B, 6), 0x03: (0x4061, 6),                            # VIN, the first after a zero
    0x05: (0x404A, 4), 0x06: (0x404E, 4), 0x07: (0x4052, 4),                            # serial number
    0x14: (0x18000, 4), 0x16: (0x18008, 5), 0x17: (0x1800D, 6),                         # the calibration's name
    0x19: (0x18018, 2), 0x1A: (0x1801A, 6), 0x1B: (0x18020, 6), 0x1C: (0x18026, 6),     # the car's options
    0x1D: (0x1802C, 2), 0x1E: (0x1802E, 6), 0x1F: (0x18034, 6),                         # the software's version
}


class Problem(Exception):
    """Something to tell the user: what happened, why, and what to do about it."""

    def __init__(self, message: str, why: str | None = None, fix: str | None = None):
        super().__init__(message)
        self.message, self.why, self.fix = message, why, fix


def u16(img: bytes, a: int) -> int:
    return (img[a] << 8) | img[a + 1]


def swap(b: bytes) -> bytes:
    out = bytearray(b)
    out[0::2], out[1::2] = b[1::2], b[0::2]
    return bytes(out)


def crc32(data: bytes) -> int:
    """The flash kernel's CRC-32: polynomial 0x04C11DB7, initial value 0, nothing reflected."""
    c = 0
    for b in data:
        c = _CRC_TABLE[(c >> 24) ^ b] ^ ((c << 8) & 0xFFFFFFFF)
    return c


def _crc_entry(i: int) -> int:
    c = i << 24
    for _ in range(8):
        c = ((c << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if c & 0x80000000 else (c << 1)
    return c


_CRC_TABLE = tuple(_crc_entry(i) for i in range(256))


# ---- whose image is it ----------------------------------------------------------------------

@dataclass(frozen=True)
class Identity:
    ecu_id: str | None       # the ECU's own 4-letter code
    cal_text: str | None     # what its calibration calls itself
    serial: str | None
    vin: str | None
    options: str | None = None       # the options of the car it was made for, as it spells them
    software: str | None = None      # its software version

    @property
    def vehicle(self) -> str | None:
        """What it was made for, from its own text: 02 UESUS AT is a 2002 Rodeo with an automatic."""
        text = re.search(r"(\d\d).([A-Z]{3})[A-Z ]{3}([AM])T$", self.cal_text or "")
        if not text or text[2] not in _MODELS:
            return None
        sport = " Sport" if text[2] == "UES" and "SWB" in (self.options or "").split() else ""     # short wheelbase
        return f"20{text[1]} Isuzu {_MODELS[text[2]]}{sport}, {'automatic' if text[3] == 'A' else 'manual'}"

    @property
    def one_ecu(self) -> tuple:
        """Equal for two images only if they came from the same ECU (or a clone of it)."""
        return self.ecu_id, self.serial, self.vin

    @property
    def name(self) -> str:
        return " ".join(filter(None, (self.ecu_id or "unknown ECU", self.cal_text)))


def identity(img: bytes) -> Identity:
    """Read from whichever of the two data pages is in use (marked 80 80; the spare is A5 A0).
    The calibration can be another ECU's: the one called DJTF runs a calibration marked DSRM."""
    page = next((p for p in (0x4000, 0x6000) if img[p:p + 2] == b"\x80\x80"), None)

    def field(at: int, n: int) -> str | None:
        raw = img[page + at:page + at + n] if page is not None else b""
        return raw.decode().strip() if re.fullmatch(rb"[A-Z0-9 ]+", raw) and raw.strip() else None

    own = field(0x0A, 4)
    cal = _CAL_ID.search(img, 0x10000, 0x20000)
    code, text = (cal[1].decode(), cal[2].decode()) if cal else (None, None)
    more = _CAL_MORE.match(img, cal.start() + 0x18) if cal else None
    options, software = (" ".join(more[1].decode().split()), more[2].decode()) if more else (None, None)
    if cal and own not in (code, None):
        text = f"calibration {code} {text}"
    return Identity(own or code, text, field(0x4A, 10), field(0x56, 17), options, software)


def told_identity(answers: dict[int, bytes]) -> Identity:
    """The same from what an ECU told about itself, {what was asked for: the answer}. It does not tell its own 4-letter
    code, which is on its label: ecu_id is the calibration's."""
    img = bytearray(b"\xFF" * 0x20000)
    img[0x4000:0x4002], img[0x18004:0x18008] = b"\x80\x80", bytes(4)         # a page in use, and what is in the name
    for what, answer in answers.items():
        at, size = TOLD[what]
        img[at:at + size] = answer[-size:].ljust(size, b"\xFF")
    return identity(bytes(img))


# ---- dumps ----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Dump:
    """A dump, as a full image in the byte order that the ECU's CPU sees."""
    path: str
    data: bytes
    swapped: bool        # the FILE is byte-swapped per 16-bit word (bench programmer)
    sa3_path: str | None = None      # a newer SA3 read that `data` holds instead of the file's own

    @property
    def file(self) -> str:
        return " + ".join(os.path.basename(p) for p in (self.path, self.sa3_path) if p)

    @property
    def order(self) -> str:
        return "swapped" if self.swapped else "cpu"

    @property
    def only_calibration(self) -> bool:
        """It holds the calibration and nothing else: a read through the ECU's own software."""
        from . import layouts
        return layouts.only_calibration(self.data)

    @property
    def sha256(self) -> str:
        """Identity of the CONTENT, so the same ECU matches in either byte order."""
        return hashlib.sha256(self.data).hexdigest()


def read_file(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        raise Problem(f"could not read {os.path.basename(path) or 'the file'}: {e.strerror or e}",
                      fix="check that the file still exists, then open it again")


def read_dump(path: str | None, sa3_path: str | None = None) -> Dump:
    """Read and check a dump, with a newer SA3 read on top if one is given."""
    if not path:
        raise Problem("no dump file given")
    raw = read_file(path)
    if len(raw) == SA3_SIZE:
        raise Problem("this is a 32 KB calibration backup, not a full dump",
                      fix="open the full 1 MB dump of the same ECU first, then open this file")
    from . import layouts
    if len(raw) == FLASH_SIZE and layouts.only_calibration(raw) and _CAL_ID.search(raw, 0x10000, CAL[1]):
        raw = raw[CAL[0]:CAL[1]]             # other tools fill it up to the size of the flash
    if len(raw) == CAL_SIZE:
        if not _CAL_ID.search(raw):
            raise Problem("this does not look like the calibration of a PCM-32U", why="it does not say what it was made for",
                          fix="open a calibration that Samson read, or a full 1 MB dump")
        return _newer(path, b"\xFF" * CAL[0] + raw + b"\xFF" * (FLASH_SIZE - CAL[1]), False, sa3_path)
    if len(raw) != FLASH_SIZE:
        raise Problem(f"this file is {len(raw):,} bytes, not a full 1 MB dump",
                      why="table locations and checksums can only be verified against the whole flash",
                      fix="open a full 1 MB (1,048,576 byte) dump, or a calibration of 96 KB that Samson read")
    if raw[:4] not in (_SP_SWAPPED, _SP_CPU):
        raise _dead_line(raw) or Problem("this does not look like a complete PCM-32U dump",
                                         why="the reset stack pointer at address 0 is not the one every PCM-32U has",
                                         fix="open a full dump that starts at address 0")
    swapped = raw[:4] == _SP_SWAPPED
    return _newer(path, swap(raw) if swapped else raw, swapped, sa3_path)


def _newer(path: str, data: bytes, swapped: bool, sa3_path: str | None) -> Dump:
    if not sa3_path:
        return Dump(path, data, swapped)
    data = with_sa3(data, read_file(sa3_path))
    if not data or not sums_ok(data):
        raise Problem("this calibration backup does not fit the open dump",
                      why="together they fail the ECU's own checksum, so they are from different ECUs "
                          "or one of them is damaged",
                      fix="use a full dump and a backup that were read from the same ECU")
    return Dump(path, data, swapped, sa3_path)


def with_sa3(img: bytes, sa3: bytes) -> bytes:
    """`img` with its calibration sector replaced; empty if `sa3` is not a whole sector."""
    return bytes(img[:SA3[0]]) + sa3 + bytes(img[SA3[1]:]) if len(sa3) == SA3_SIZE else b""


# ---- the ECU's own checksum -----------------------------------------------------------------

def checksum_state(img: bytes) -> tuple[dict[str, int], tuple[int, int]] | None:
    """(sums, what table B covers) or None when the ECU's list of checksums can't be found."""
    from . import checksum as ck
    covers = _checksum_covers(img)
    return ({name: ck.table_sum(img, parts) for name, parts in covers.items()}, covers["B"][0]) if covers else None


def _checksum_covers(img: bytes) -> dict[str, list[tuple[int, int]]] | None:
    """What each of the ECU's two checksums covers: A the software, B the calibration. In a damaged read the
    list itself can be wrong, and a sum over nothing would come out right.

    A read of only the calibration does not have that list. In every full read B ends exactly where the calibration does,
    so if this software is not known, that is where the blank part begins."""
    from . import checksum as ck, layouts
    if layouts.only_calibration(img):
        known, end = layouts.of(img), len(img.rstrip(b"\xFF"))
        return {"B": [(CAL[0], known.end if known else end + end % 2)]} if end > SA3[1] else None
    try:
        a, b = (ck.parse_ranges(img, base) for base in ck.find_checksum_dir(img))
    except (ck.ChecksumError, IndexError):
        return None
    possible = a and b and all(lo < hi <= FLASH_SIZE for lo, hi in a + b)
    if possible and sum(hi - lo for lo, hi in a) > FLASH_SIZE // 4 and b[0][0] <= SA3[0] and b[0][1] >= SA3[1]:
        return {"A": a, "B": b}
    return None


def sums_ok(img: bytes) -> bool:
    state = checksum_state(img)
    return state is not None and not any(state[0].values())


def damage(img: bytes) -> Problem | None:
    """What is wrong with this read, or None if it passes the ECU's own checksum."""
    from . import layouts
    state = checksum_state(img)
    if state and not any(state[0].values()):
        return None
    if state and layouts.only_calibration(img):
        return Problem("this read fails the calibration's own checksum",
                       why="either some of it was read wrong or is missing, or it was changed without correcting the checksum",
                       fix="read the calibration again. If the new file fails in the same way, the change is in the ECU itself")
    if problem := _dead_line(img):
        return problem
    again = "check the connection and read the whole ECU again"
    _, same, _ = _repeats(img)
    if same > 8:
        return Problem("parts of this read are missing",
                       why=f"{same * 256 // 1024} KB only repeat what comes just before, which a good read never does", fix=again)
    if state is None:
        return Problem("this read can't be checked",
                       why="the ECU's own list of checksums was not found in it, so it is damaged or from an ECU that "
                           "works in another way", fix="read the whole ECU again")
    blank = sum(len(set(img[a:a + 256])) == 1 for parts in _checksum_covers(img).values() for lo, hi in parts
                for a in range(lo, hi - 255, 256))
    if blank > 40:                                               # 10 KB. Good reads have up to 5.
        return Problem("parts of this read are missing",
                       why=f"{blank * 256 // 1024} KB that the ECU's own checksum covers are blank", fix=again)
    software, calibration = state[0]["A"] == 0, state[0]["B"] == 0
    which = ("Its software and its calibration both fail" if not software and not calibration else
             "Its software fails and its calibration passes" if calibration else "Its calibration fails and its software passes")
    return Problem("this read fails the ECU's own checksum",
                   why=f"{which}. Either some of it was read wrong, or it was changed without correcting the checksum",
                   fix="read the ECU again. If the new file fails in the same way, the change is in the ECU itself")


def _dead_line(img: bytes) -> Problem | None:
    apart, same, compared = _repeats(img)
    if same <= compared / 2:
        return None
    size = f"{apart // 1024} KB" if apart >= 1024 else f"{apart} bytes"
    return Problem("half of this read is missing",
                   why=f"every second block of {size} only repeats the one before it, so one address line of the "
                       "chip had no contact while it was read", fix="check the connection and read the whole ECU again")


def _repeats(img: bytes) -> tuple[int, int, int]:
    """(distance, blocks that equal the one at that distance, blocks compared), for the distance at which most
    do. An address line without contact makes everything repeat at one power of two. Good reads have up to 3
    equal blocks of 256 bytes at any of those distances; blank ones don't count."""
    found = []
    for apart in (1 << bit for bit in range(1, 20)):
        size = min(apart, 256)
        same = compared = 0
        for a in range(0, FLASH_SIZE, max(size, 64)):
            if not a & apart:
                one, other = img[a:a + size], img[a + apart:a + apart + size]
                if one != other:
                    compared += 1
                elif one != one[:1] * size:
                    compared += 1
                    same += 1
        if apart >= 256 or same > compared / 2:
            found.append((apart, same, compared))
    return max(found, key=lambda x: x[1] / max(1, x[2]))


def cal_range(img: bytes) -> tuple[int, int] | None:
    """What the calibration's own checksum covers. Needs only the ECU's list of checksum ranges."""
    state = checksum_state(img)
    return state[1] if state else None


def cal_ok(img: bytes) -> bool:
    """Whether the calibration alone is complete, whatever the rest of `img` holds."""
    state = checksum_state(img)
    return bool(state) and state[0]["B"] == 0 and img[SA3[0]:SA3[1]].count(0xFF) < 0x7000


def spare_is_free(img: bytes) -> bool:
    """Whether the sector the flasher copies through is unused: blank, or holding what an earlier flash
    left there, which is all or the first part of a calibration much like the one in use."""
    spare, cal = img[SPARE[0]:SPARE[1]], img[SA3[0]:SA3[1]]
    used = [i for i, b in enumerate(spare) if b != 0xFF]
    return not used or used[-1] < SA3_SIZE and sum(spare[i] == cal[i] for i in used) >= 0.9 * len(used)


# ---- building a tune ------------------------------------------------------------------------

@dataclass(frozen=True)
class Tuned:
    data: bytes              # the whole image, checksum corrected
    comp: dict[int, int]     # checksum words written: address -> value
    changed: tuple[int, ...]         # every byte address that differs from the original
    changed_cells: int

    @property
    def sa3_only(self) -> bool:
        """Whether the cable can deliver all of it. A payload that left other changes behind would
        carry a checksum for bytes the ECU never received (P0601)."""
        return all(SA3[0] <= a < SA3[1] for a in self.changed)

    @property
    def sa3(self) -> bytes:
        return self.data[SA3[0]:SA3[1]]


def build(img: bytes, edits: list[dict], responsible: bool = False) -> Tuned:
    """Put edits {table, row, col, value} on a healthy image and correct its checksum. A trouble code is
    a table of one cell named after it (P0724), which holds 1 while the code is on.

    `responsible`: the user has said that they answer for switching emissions codes off. Without that it is refused."""
    from . import tabledefs
    if not edits:
        raise Problem("there are no edits to build")
    if problem := damage(img):
        raise problem                    # correcting the checksum of the result would hide it
    changes, cells = _edited(img, edits, responsible)
    if not changes:
        raise Problem("every edit equals the value already in the dump")
    return _finish(img, img, changes, tabledefs.find_comp_slot(img), cells)


@dataclass(frozen=True)
class ForEcu:
    tuned: Tuned
    kept: int                    # bytes the ECU has and the dump doesn't, which stay
    reset_cells: int             # cells nobody edited that go back to what the app shows
    reset_in: tuple[str, ...]    # and the tables and codes they are in


def for_ecu(live: bytes, dump: bytes, edits: list[dict], responsible: bool = False) -> ForEcu:
    """What to write to an ECU that holds `live`, for a tune made on `dump`: all that the app shows, as
    it shows it, and all that it doesn't show as it is in the ECU. `responsible` as in build().

    So a cell that was edited and flashed before but has been reset since goes back, and something
    another tool put in since the dump was read, such as the DJTF's crank fix, survives."""
    from . import dtc, tabledefs
    if not sums_ok(live):
        raise Problem("the calibration in the ECU fails the ECU's own checksum",
                      why="it was changed without correcting the checksum, and building on it would hide that",
                      fix="put back a calibration that is known to be good")
    tables, codes = tabledefs.resolve(dump)[0], dtc.enumerate_dtcs(dump)
    where = lambda img: ([(t.d.name, t.words) for t in tabledefs.resolve(img)[0]], [(c.pcode, c.addrs) for c in dtc.enumerate_dtcs(img)])
    if where(live) != where(dump):
        raise Problem("the ECU runs another calibration than the one in the open dump",
                      fix="read the whole ECU again and use that dump")
    changes, cells = _edited(dump, edits, responsible)
    shown = [(t.d.title, tuple(x for a in at for x in (a, a + 1))) for t in tables for at in t.words]
    shown += [(c.name, c.addrs) for c in codes]
    want = {a: dump[a] for _, at in shown for a in at} | changes
    reset = [name for name, at in shown if any(live[a] != dump[a] for a in at) and not any(a in changes for a in at)]

    # The checksum word of an earlier tune is used again, not left behind for another one to correct.
    slot = tabledefs.find_comp_slot(dump)
    base = bytearray(live)
    if slot is not None:
        base[slot:slot + 2] = b"\xFF\xFF"
        slot = tabledefs.find_comp_slot(bytes(base))
    differ = {a: b for a, b in want.items() if live[a] != b}
    tuned = _finish(live, bytes(base), differ, slot, cells) if differ else Tuned(live, {}, (), 0)
    ours = set(want) | {a + i for a in tuned.comp for i in (0, 1)}
    return ForEcu(tuned, sum(live[a] != dump[a] for a in range(*SA3) if a not in ours), len(reset),
                  tuple(dict.fromkeys(reset)))


def emissions_off(img: bytes, edits: list[dict]) -> list[str]:
    """The emissions codes that these edits switch off."""
    from . import dtc
    off = {e.get("table") for e in edits if e.get("value") == 0}
    return [c.name for c in dtc.enumerate_dtcs(img) if c.on and c.pcode in dtc.EMISSIONS and c.name in off]


def _edited(img: bytes, edits: list[dict], responsible: bool) -> tuple[dict[int, int], int]:
    """({address: new byte}, cells that change) for edits made on `img`."""
    from . import dtc, formats, tabledefs
    if (names := emissions_off(img, edits)) and not responsible:
        raise Problem(f"this tune switches emissions codes off: {', '.join(names)}",
                      why="in many places that is not allowed on public roads, so Samson does it only for somebody who has said that "
                          "they know the rules where they live and answer for it", fix="say so in Codes, then try again")
    by_name = {t.d.name: t for t in tabledefs.resolve(img)[0]}
    codes = {c.name: c for c in dtc.enumerate_dtcs(img)}
    cells: dict[tuple, tuple[int, ...]] = {}       # (table, row, col) -> addresses it is stored at
    words: dict[int, int] = {}                     # address -> new raw value
    off: dict[int, int] = {}                       # address -> new byte, for trouble codes
    for e in edits:
        if e.get("table") in codes:
            code = codes[e["table"]]
            if _switches_off(code, e.get("value")):
                off.update(dtc.set_enabled(img, [code.pcode], False))
            continue
        t = by_name.get(e.get("table"))
        if t is None:
            raise Problem(f"table {e.get('table')!r} is not verified in this dump")
        d = t.d
        try:
            row, col, value = int(e["row"]), int(e["col"]), float(e["value"])
            if not (0 <= row < d.rows and 0 <= col < d.cols):
                raise ValueError(f"the table is only {d.rows} x {d.cols}")
            slack = formats.decode(d.encoding, 1) / 2    # limits are exact; stored values are counts
            if not d.lo - slack <= value <= d.hi + slack:      # also refuses NaN
                raise ValueError(f"{value:g} is outside {d.lo:g} to {d.hi:g} {d.unit}")
        except (KeyError, TypeError, ValueError) as err:
            raise Problem(f"{d.title}, row {e.get('row')}, column {e.get('col')}: {err}")
        at = cells[d.name, row, col] = t.words[row * d.cols + col]
        words.update(dict.fromkeys(at, formats.encode(d.encoding, value)))
    for t in by_name.values():
        if t.d.falls and any(a in words for at in t.words for a in at):
            raw = [words.get(at[0], u16(img, at[0])) for at in t.words]
            for i, below in enumerate(raw[t.d.cols:]):
                if below >= raw[i]:
                    names = t.d.row_axis.labels[i // t.d.cols:]
                    raise Problem(f"{t.d.title}: {names[1]!r} must be lower than {names[0]!r}")
    words = {a: raw for a, raw in words.items() if raw != u16(img, a)}
    changes = {a + i: byte for a, raw in words.items() for i, byte in enumerate(raw.to_bytes(2, "big"))} | off
    return changes, (sum(any(a in words for a in at) for at in cells.values())
                     + sum(any(a in off for a in c.addrs) for c in codes.values()))


def _finish(before: bytes, base: bytes, changes: dict[int, int], slot: int | None, cells: int) -> Tuned:
    """`base` with `changes` and a corrected checksum, as something to write over `before`."""
    from . import checksum as ck
    if slot is None:
        raise Problem("no proven-safe place for the checksum correction in this dump",
                      why="the word the checksum goes in must be one this ECU's code provably ignores")
    buf = bytearray(base)
    for addr, byte in changes.items():
        buf[addr] = byte
    try:
        comp = ck.compute_comp(base, changes, _checksum_covers(base) or {}, comp_slots={"B": slot})
    except ck.ChecksumError as err:
        raise Problem(f"checksum correction failed: {err}")
    for addr, word in comp.items():
        buf[addr:addr + 2] = word.to_bytes(2, "big")
    tuned = bytes(buf)
    if not sums_ok(tuned):
        raise Problem("the checksum is not clean after building; nothing was written")
    return Tuned(tuned, comp, tuple(i for i in range(FLASH_SIZE) if tuned[i] != before[i]), cells)


def _switches_off(code, value) -> bool:
    from . import dtc
    lock = dtc.why_locked(code.pcode)
    if value not in (0, 1):
        raise Problem(f"{code.name} can only be on or off")
    if value == 1 and not code.on:
        raise Problem(f"{code.name} is off in this calibration and can't be switched on here",
                      fix="put back a calibration that has it on")
    if value == 0 and code.on and lock:
        raise Problem(f"{code.name} can't be switched off", why=lock)
    return value == 0 and code.on
