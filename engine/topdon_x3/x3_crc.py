"""The CRC of the frames that carry a message to the ECU (WriteMsgs), for any length, channel and content.

It is a 32-bit CRC, linear over GF(2). What a byte adds to it depends only on its distance d from the end of
the frame's body, and Q[d + 1] = Q[d] x T. Not every byte counts: some header fields and the message do.

T, Q at one distance and the header fields that count were solved from 26,400 captured frames, and hold for
all of them, up to 4 KB long. tests/test_driver.py checks four.
"""
import numpy as np

_D0 = 3
_COVERED_HDR = [16, 17, 20, 21, 22, 23, 24, 26, 27, 32, 36, 40, 41, 44, 45, 48, 64, 65]
_T_HEX  = ("03836bf2f7703be11f979ac7cf58d98a6fc75e10de8ebd20bc1d7b41783bf682"
           "010000000200000004000000080000001000000020000000400000008000000000"
           "010000000200000004000000080000001000000020000000400000008000000000"
           "0100000002000000040000000800000010000000200000004000000080000000")  # 32 x 32 bits
_C0_HEX = "00000000"                                                             # 32 bits
_QA_HEX = "b8aa45dd812367bff331227be66344f63db164e98b1425d7e75fa6ab3fc9a052"     # 8 x 32 bits, at distance _D0


def _unpack(hexstr, shape):
    n = int(np.prod(shape))
    bits = np.unpackbits(np.frombuffer(bytes.fromhex(hexstr), np.uint8), bitorder="little")
    return bits[:n].reshape(shape).astype(np.uint8)


_T  = _unpack(_T_HEX, (32, 32))
_C0 = _unpack(_C0_HEX, (32,))
_QA = _unpack(_QA_HEX, (8, 32))
_TINV = None
_QF = {_D0: _QA.copy()}          # distance -> 8 x 32 bits, filled as needed
_MAXD = _D0
_MIND = _D0


def _ensure(d):
    """Make sure _QF covers distance d."""
    global _MAXD, _MIND, _TINV
    while d > _MAXD:
        _QF[_MAXD + 1] = (_QF[_MAXD] @ _T) % 2
        _MAXD += 1
    if d < _MIND:
        if _TINV is None:
            # the inverse of T over GF(2), by Gauss-Jordan on [T | I]
            M = np.hstack([_T.copy(), np.eye(32, dtype=np.uint8)]).astype(np.uint8)
            r = 0
            for c in range(32):
                s = next((i for i in range(r, 32) if M[i, c]), None)
                M[[r, s]] = M[[s, r]]
                rows = (M[:, c] == 1); rows[r] = False; M[rows] ^= M[r]; r += 1
            _TINV = M[:, 32:]
        while d < _MIND:
            _QF[_MIND - 1] = (_QF[_MIND] @ _TINV) % 2
            _MIND -= 1


def _bits8(byte):
    return np.unpackbits(np.array([byte], np.uint8), bitorder="little").astype(np.uint8)


def crc_for(body: bytes) -> int:
    """The CRC of a frame, given without its last four bytes, which are the CRC in little-endian order."""
    n = len(body)
    _ensure(n - 1); _ensure(0)
    acc = _C0.copy()
    offs = [o for o in _COVERED_HDR if o < n] + list(range(72, n))
    for o in offs:
        b = body[o]
        if b:
            acc ^= (_bits8(b) @ _QF[n - 1 - o]) % 2
    return int.from_bytes(np.packbits(acc % 2, bitorder="little").tobytes(), "little")
