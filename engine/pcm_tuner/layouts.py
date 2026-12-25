"""pcm_tuner.layouts — where a calibration keeps everything, for a read that has nothing else.

Over an ELM327, or without a flash program, only the calibration can be read (live.Session.read_slowly). The code
that tabledefs.py finds the tables by is not in such a read. But a calibration only works with the software it was
made for, whose code has these addresses built in, and it says which software that is. So the addresses are known if
Samson has seen that software in a full read.

They were taken from full reads, by the code. tests/test_tuner_engine.py does that again for each of them and
compares. Offline only.
"""
from __future__ import annotations

from dataclasses import dataclass

from .image import CAL, FLASH_SIZE, identity

_BLANK = b"\xFF" * (FLASH_SIZE - CAL[1])


@dataclass(frozen=True)
class Layout:
    places: dict[str, int]       # what the names with an @ in tabledefs.CODE stand for
    codes: tuple[int, int]       # the trouble codes: the first of their blocks of four bytes, and how many there are
    end: int                     # where what the calibration's own checksum covers ends. It starts with the calibration
    spare: tuple[int, int]       # the map that lends a word to the checksum, and its switch: tabledefs.find_comp_slot()


_PLACES = """
    MAF_LOW        82D0 82D0 82D0
    MAF_MID        8318 8318 8318
    MAF_HIGH       8426 8426 8426
    TRANSMISSION   85AC 85AE 85AE
    MAP_MODEL      8838 8840 8848
    MAF_TRIM       91E0 91E8 91F0
    AIR_IAT        95A6 95AE 95B6
    AIR_MODEL      95D0 95D8 95E0
    GEAR           9B0A 9B12 9B1A
    LOAD           9B2E 9B36 9B3E
    PARK           9B52 9B5A 9B62
    FLOW           A32E A33E A346
    AFR_OPEN       A400 A410 A418
    AFR_OPEN_ECT   A5E0 A5F0 A5F8
    NOWAIT         A6B0 A6C0 A6C8
    PE_DELAY       A6B2 A6C2 A6CA
    PE_SKIP        A6C2 A6D2 A6DA
    PE_THROTTLE    A6EA A6FA A702
    PE_AFR         A718 A728 A730
    PE_ECT         A84E A85E A866
    CUT            AA42 AA52 AA5A
    RESTORE        AA44 AA54 AA5C
    VCUT           AA46 AA56 AA5E
    VRESTORE       AA48 AA58 AA60
    PRESTORE       AA4E AA5E AA66
    PCUT           AA50 AA60 AA68
    REAR_FROM      B2B6 B2C6 B2CE
    INJ_SHORT      B500 B510 B518
    INJ_VOLTS      B67E B68E B696
    SPARK_IDLE     BE28 BE38 BE40
    SPARK_IDLE_ECT BE50 BE60 BE68
    SPARK_MAIN     BF48 BF58 BF60
    SPARK_IAT      C318 C328 C330
    SPARK_ECT      C3E8 C3F8 C400
"""


def _column(n: int) -> dict[str, int]:
    return {name: int(at[n], 16) for name, *at in map(str.split, _PLACES.split("\n")[1:-1])}


_2001 = Layout(_column(0), (0xF8F0, 230), 0x18988, (0x9340, 0x9876))
_2002 = Layout(_column(1), (0xF940, 231), 0x18A48, (0x9348, 0x987E))
_2003 = Layout(_column(2), (0xF948, 232), 0x18A80, (0x9350, 0x9886))

#: By the software version that a calibration names. One of 2003 only has a number, 90506365, and goes by that.
KNOWN = {"SWI1A02D01": _2001, "90506365": _2001, "SWI15V05D4": _2002, "SWI2JV00F0": _2002, "SWI15V09F0": _2003}


def only_calibration(img: bytes) -> bool:
    """Whether there is nothing in `img` behind the calibration: no software."""
    return img[CAL[1]:] == _BLANK


def of(img: bytes) -> Layout | None:
    """The layout of a read that has only the calibration, if Samson knows it. None for a full read: what is in
    that one is found by its code."""
    return named(identity(img)) if only_calibration(img) else None


def named(who) -> Layout | None:
    """The same for an ECU that has said who it is."""
    return KNOWN.get(who.software) or KNOWN.get((who.cal_text or "").split(" ")[-1])
