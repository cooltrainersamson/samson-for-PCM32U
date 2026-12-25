"""pcm_tuner.dtc — the ECU's own list of trouble codes, and switching some of them off.

A manual calibration differs from an automatic one in this list, not in the software. Every code has a block of
four bytes in the calibration. The two highest bits of the first byte say whether it is on; the software looks at
them before it sets the code (0x67694 in DNYY). In the app a code is an edit of a tune like any other, see
image.build().

A code that is off leaves no trace: the same routine then does not even note that the fault is there. That matters,
because the ECU does not only light a lamp by these notes ($8108 on, two bytes per code). By those of P0101 to P0103, for
example, it changes from the airflow sensor to its airflow model (0x34CD0). So the codes of sensors stay on. What was
traced in DNYY, by which routines read the note of a code, directly or through a flag like $A746, "the EGR has a fault":

    rear oxygen sensors, catalysts      the correction of the mixture by the rear sensors (0x56BE0), the test itself
    fuel vapor, fuel level             the control and the tests of that system (0x458F0 to 0x469A4)
    EGR                                 the control of its valve: it stays shut while there is a fault (0x63600, 0x64E62)
    purge valve P0444, P0445            nothing
    airflow, manifold pressure, coolant and intake air, vehicle speed, front oxygen sensors, injectors, coils:
                                        fuel, spark, idle, limiters and transmission
"""
from __future__ import annotations

import re
from dataclasses import dataclass


def enable_bits(first_byte: int) -> int:
    """0 = off."""
    return (first_byte >> 6) & 3


@dataclass(frozen=True)
class Code:
    """One trouble code. A few are in the ECU's list twice; `addrs` has every entry's first byte."""
    pcode: int
    addrs: tuple[int, ...]
    first: tuple[int, ...]

    @property
    def name(self) -> str:
        return f"P{self.pcode:04X}"

    @property
    def on(self) -> bool:
        return any(enable_bits(b) for b in self.first)


#: The check every code goes through before it can be set, up to `and.l #3,d0`:
#: movea.l #table,a0 / ext.l d4 / lea (a0,d4.l*4),a2 / movea.l (a2),a4 / move.b (a4),d0 / lsr.l #6,d0
_CHECK = re.compile(rb"\x20\x7c(....)\x48\xc4\x45\xf0\x4c\x00\x28\x52\x10\x14\xec\x88\xc0\xbc\x00\x00\x00\x03", re.S)


def enumerate_dtcs(image: bytes) -> list[Code]:
    """Every code this ECU knows, in P-code order; empty if its list can't be verified.

    The code above names the table. It is accepted only if every entry points into the calibration and
    the word right after the table holds the number of entries, as in every build so far. A read of only the calibration
    has neither, but there the blocks follow each other, and layouts.py knows where."""
    from . import layouts
    if known := layouts.of(image):
        return _read_codes(image, *known.codes)
    tables = {int.from_bytes(m[1], "big") for m in _CHECK.finditer(image, 0x20000, 0xE0000) if m.start() % 2 == 0}
    if len(tables) != 1:
        return []
    at, entries = tables.pop(), []
    while 0x8000 <= (block := int.from_bytes(image[at:at + 4], "big")) < 0x20000 and block % 2 == 0:
        entries.append((int.from_bytes(image[block + 2:block + 4], "big"), block))
        at += 4
    if not entries or int.from_bytes(image[at + 2:at + 4], "big") != len(entries):
        return []
    addrs: dict[int, list[int]] = {}
    for pcode, block in entries:
        addrs.setdefault(pcode, []).append(block)
    if len(addrs) < 0.8 * len(entries):
        return []            # part of a damaged read is missing: the table is there, what it points at is not
    return [Code(p, tuple(a), tuple(image[x] for x in a)) for p, a in sorted(addrs.items())]


def _read_codes(image: bytes, first: int, count: int) -> list[Code]:
    blocks = [(first + 4 * i, int.from_bytes(image[first + 4 * i + 2:first + 4 * i + 4], "big")) for i in range(count)]
    addrs: dict[int, list[int]] = {}
    for at, pcode in blocks:
        addrs.setdefault(pcode, []).append(at)
    return [Code(p, tuple(a), tuple(image[x] for x in a)) for p, a in sorted(addrs.items())]


#: On in Isuzu's automatic calibrations (DNYY, DJTF), off in its manual one (DSPX).
MANUAL_SWAP = (0x0218, 0x0705, 0x0706, 0x0711, 0x0712, 0x0713, 0x0719, 0x0722, 0x0723, 0x0724, 0x0730, 0x0742,
               0x0748, 0x0751, 0x0752, 0x0753, 0x0756, 0x0757, 0x0758, 0x1850, 0x1860, 0x1870)
_COMFORT = (0x0565, 0x0566, 0x0567, 0x0568, 0x0571, 0x1574)       # cruise switches, traction control message
#: What watches the emission controls. No other part of the ECU goes by these codes, see above. The law may forbid to
#: switch them off, so the user has to answer for it: image.build(). The names are those the app knows (tune.ts).
#:
#: All but the last group and the purge valve are on in Isuzu's calibrations for the US and off in the two for other
#: markets: DNBN, a Trooper, and DLYW, a Rodeo, which call themselves DOM instead of US.
CONTROLS = {
    "rear_o2": (0x0137, 0x0138, 0x0140, 0x0141, 0x0157, 0x0158, 0x0160, 0x0161),
    "catalyst": (0x0420, 0x0430),
    "evap": (0x0440, 0x0442, 0x0446, 0x0447, 0x0448, 0x0452, 0x0453, 0x0456, 0x1441,      # fuel vapor, its leak test,
             0x0461, 0x0462, 0x0463, 0x0464,                                              # the fuel level, which that needs,
             0x0444, 0x0445),                                                             # and the purge valve
    "egr": (0x0401, 0x0402, 0x0404, 0x0405, 0x0406, 0x1404),
}
EMISSIONS = {pcode: name for name, codes in CONTROLS.items() for pcode in codes}
_SELF_CHECK = (0x0601, 0x0602, 0x0604, 0x0606)
_THROTTLE = (0x1120, 0x1125, 0x1220, 0x1221, 0x1271, 0x1272, 0x1273, 0x1275, 0x1280, 0x1285, 0x1290, 0x1295,
             0x1299, 0x1514, 0x1515, 0x1516, 0x1523)
_IMMOBILIZER = (0x1626, 0x1631, 0x1648, 0x1649)
#: The ECU runs the engine in another way while one of these faults is there.
_RELIED_ON = (0x0101, 0x0102, 0x0103, 0x0106, 0x0107, 0x0108, 0x0112, 0x0113, 0x0116, 0x0117, 0x0118, 0x0125,
              0x0131, 0x0132, 0x0133, 0x0134, 0x0135, 0x0151, 0x0152, 0x0153, 0x0154, 0x0155, 0x1133, 0x1134, 0x1153, 0x1154,
              0x0201, 0x0202, 0x0203, 0x0204, 0x0205, 0x0206, 0x0351, 0x0352, 0x0353, 0x0354, 0x0355, 0x0356, 0x0502)


def why_locked(pcode: int) -> str | None:
    """Why this code can't be switched off with Samson, or None if it can."""
    if pcode in MANUAL_SWAP or pcode in _COMFORT or pcode in EMISSIONS:
        return None
    if pcode in _SELF_CHECK:
        return "the ECU's check on itself"
    if pcode in _THROTTLE:
        return "protects against a faulty throttle or pedal sensor"
    if pcode in _IMMOBILIZER:
        return "belongs to the immobilizer"
    if pcode in _RELIED_ON:
        return "the ECU relies on it to keep the engine running safely when that part fails"
    return "warns of trouble with the engine itself"


def set_enabled(image: bytes, pcodes, enabled: bool) -> dict[int, int]:
    """{address: new byte} to switch codes off the way the factory does: the whole first byte to zero.

    Switching on is not offered: the byte also says how the code behaves, and a calibration that has
    it off no longer holds that. Put back a calibration that has it on instead."""
    if enabled:
        raise ValueError("a code can't be switched on; restore a calibration that has it on")
    known = {c.pcode: c for c in enumerate_dtcs(image)}
    return {a: 0x00 for p in pcodes for a in known[p].addrs}
