"""The CRC of the cable's setup frames (connect, speed, filter, read), as a change from a captured frame.

There are too few captures of these to solve their CRC as in x3_crc.py. But it is linear too, so a frame that
differs from a captured one in a few bytes near its end has a CRC that differs by what those bytes add:

    crc(target) = crc(base) XOR, for every byte that changed, Q[distance] x (old XOR new)

x3_crc_tables.json holds what each byte adds in message frames of one length. Q is used only where at least two of
those lengths agree.
"""
from crc_bits import add_up, captured

GOOD_LENS = [100, 96, 92, 88, 84, 80]


def _Qd_from(F, L, d):
    """What a byte at distance d adds in frames of length L (8 rows), or None if that is not known."""
    k = (L - 5) - d          # which byte of the body that is; the body has L - 4
    if k < 0 or (k + 1) * 8 > len(F):
        return None
    block = tuple(F[k * 8:(k + 1) * 8])
    return block if any(block) else None


def build_Q_table(max_d=24):
    """{distance: 8 rows}: for each distance the value that most lengths have, if at least two do. The
    shorter lengths can be wrong at the larger distances, where their messages did not reach."""
    _, tables = captured()
    Q = {}
    for d in range(max_d + 1):
        by_val = {}   # value -> [(length, value)]
        for L in GOOD_LENS:                       # longest first
            q = _Qd_from(tables[L], L, d)
            if q is not None:
                by_val.setdefault(q, []).append((L, q))
        if not by_val:
            continue
        best = max(by_val.values(), key=lambda lst: (len(lst), lst[0][0]))
        if len(best) >= 2:
            Q[d] = best[0][1]
    return Q


_Q = None
def Q_table():
    global _Q
    if _Q is None:
        _Q = build_Q_table()
    return _Q


def crc_from_base(base_frame: bytes, target_body: bytes):
    """(CRC of target_body, True), or (None, False) if a byte changed at a distance that is not known.
    target_body has no CRC and is as long as base_frame without its own."""
    base_body = base_frame[:-4]
    base_crc = int.from_bytes(base_frame[-4:], "little")
    assert len(base_body) == len(target_body), "length mismatch"
    n = len(base_body)
    Q = Q_table()
    crc = base_crc
    for k in range(n):
        if base_body[k] == target_body[k]:
            continue
        d = n - 1 - k
        if d not in Q:
            return None, False
        crc ^= add_up(Q[d], base_body[k] ^ target_body[k])
    return crc, True
