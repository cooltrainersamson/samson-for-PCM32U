"""The CRC of the frames that carry a message to the ECU (WriteMsgs), for any length, channel and content.

It is a 32-bit CRC, linear over GF(2). What a byte adds to it depends only on its distance d from the end of
the frame's body, and Q[d + 1] = Q[d] x T. Not every byte counts: some header fields and the message do.

T, Q at one distance and the header fields that count were solved from 26,400 captured frames, and hold for
all of them, up to 4 KB long. tests/test_engine.py checks four.
"""
from crc_bits import add_up, rows

_D0 = 3
_COVERED_HDR = [16, 17, 20, 21, 22, 23, 24, 26, 27, 32, 36, 40, 41, 44, 45, 48, 64, 65]
_T = rows(bytes.fromhex(                                                         # 32 rows. The last 24 only move bits on
    "03836bf2f7703be11f979ac7cf58d98a6fc75e10de8ebd20bc1d7b41783bf682")) + [1 << i for i in range(24)]
_QA = rows(bytes.fromhex(                                                        # 8 rows, at distance _D0
    "b8aa45dd812367bff331227be66344f63db164e98b1425d7e75fa6ab3fc9a052"))
_Q = {_D0: _QA}                  # distance -> 8 rows, filled as needed


def _inverse(table):
    """The table that undoes this one, by Gauss-Jordan on [table | 1]. Each row has 64 bits here."""
    work = [row | 1 << 32 + i for i, row in enumerate(table)]
    for column in range(32):
        pivot = next(i for i in range(column, 32) if work[i] >> column & 1)
        work[column], work[pivot] = work[pivot], work[column]
        for i in range(32):
            if i != column and work[i] >> column & 1:
                work[i] ^= work[column]
    return [row >> 32 for row in work]


def _at(distance):
    """What each bit of a byte at this distance adds."""
    step, table = (1, _T) if distance > _D0 else (-1, None)
    d = distance
    while d not in _Q:
        d -= step
    while d != distance:
        table = table or _inverse(_T)
        _Q[d + step] = [add_up(table, row) for row in _Q[d]]
        d += step
    return _Q[distance]


def crc_for(body: bytes) -> int:
    """The CRC of a frame, given without its last four bytes, which are the CRC in little-endian order."""
    n, crc = len(body), 0
    for at in (*(o for o in _COVERED_HDR if o < n), *range(72, n)):
        if body[at]:
            crc ^= add_up(_at(n - 1 - at), body[at])
    return crc
