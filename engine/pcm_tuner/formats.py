"""pcm_tuner.formats — how the numbers in the calibration tables are stored: a 16-bit word per value.

The scales are the ones the ECU's own code and its OBD-II answers use; tabledefs.py says which table has which.
"""
from __future__ import annotations


def _clamp_u16(raw: float) -> int:
    return max(0, min(0xFFFF, int(round(raw))))


def _scale(per_unit: float):
    return (lambda r: r / per_unit, lambda e: _clamp_u16(e * per_unit))


#: name -> (word to value, value to the nearest word)
ENCODINGS = {
    **{f"u16_{n}": _scale(n) for n in (8, 64, 128, 256, 2048, 8192, 65536)},
    "q15_frac": _scale(32768),                    # a factor
    "throttle": _scale(327.68),                   # percent; 32768 is fully open
    "s16_128": (lambda r: (r - 0x10000 if r & 0x8000 else r) / 128.0,           # degrees, signed
                lambda e: max(-0x8000, min(0x7FFF, round(e * 128.0))) & 0xFFFF),
}


def decode(encoding: str, raw: int) -> float:
    return ENCODINGS[encoding][0](raw)


def encode(encoding: str, value: float) -> int:
    return ENCODINGS[encoding][1](value)
