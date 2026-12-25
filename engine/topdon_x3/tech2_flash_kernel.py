"""Loading the flash program into the ECU, and talking to it once it runs.

Loading uses the ECU's own programming mode: Mode 34 and 36 messages put the program in RAM, and a Mode 36 of
type 80 starts it. The ECU keeps its stack at about 0xFF80D8, where the program has to run. So the program goes
to 0xFF9000 first, with a small loader behind it (flash-program/stage1.s) that copies it down to 0xFF8000 and
jumps there. That is only RAM: a restart undoes it.

The flash program answers these messages, from F0 only:

    3D 00                                        its version
    3D 01                                        which flash chip. Needed once before it erases or programs
    3D 02 <size, 3> <address, 3>                 CRC-32 of a range
    3D 05 <address, 3>                           erase a sector
    3D 07 <to, 3> <from, 3> <size, 3>            erase the calibration sector and copy the spare one into it
    35 00 <size, 2> <address, 3>                 read
    36 00 <size, 2> <address, 3> <data> <sum>    program

AM29F800BB sectors that matter here: SA3, 0x8000-0xFFFF, holds the calibration. SA17, 0xE0000-0xEFFFF, is
unused; a new calibration is copied through it, so it is called the shadow.

An erase or a copy keeps the program busy, and silent, for seconds. It is sent once and never again, because
that could start it a second time. Meanwhile a tester-present message goes out about three times a second: the
ECU hangs without them.
"""
import time

from tech2_process import j1850_crc
from native_x3_channel import X3Channel
from mode_download import build_request_download, build_transfer_data  # noqa: F401  (live.py takes them from here)

KSIZE = 9324             # length of the flash program. The loader copies exactly this much
STAGE_ADDR = 0xFF9000    # where it goes first. The ECU takes data from 0xFF8E08 to 0xFFB7FF
STAGE1_ADDR = 0xFFB500   # where the loader goes
CAL_SCRATCH = 0xFF8F20   # the RAM a Tech 2 announces with Mode 34
CHUNK = 64               # the ECU's own software takes 64 bytes in one message. It does not answer to 128


def k_mode3d(submode):
    return bytes([0x6C, 0x10, 0xF0, 0x3D, submode])


def k_req(t, j, tries=8):
    """Send a message to the flash program and return its answer, all of it. It answers some with priority 6C
    and some with 6D."""
    t._raw(t.ch.build_write_msgs(j))
    for _ in range(tries):
        rx = t._raw(t.ch.build_read_msgs(8, 200), to=350)
        if rx is None:
            continue
        for m in X3Channel.parse_read_reply(rx)["messages"]:
            if m[:3] in (bytes.fromhex("6c10f0"), bytes.fromhex("6d10f0")):
                continue  # our own
            if (m[:3] in (bytes.fromhex("6cf010"), bytes.fromhex("6df010"))
                    and len(m) >= 5 and j1850_crc(m[:-1]) == m[-1]):
                return m
        time.sleep(0.02)
    return None


def k_read35(t, addr, length=4):
    """Read flash or RAM. Returns (data or None, the whole answer: 6D F0 10 36 01 <size> <address> <data> <sum>)."""
    req = bytes([0x6C, 0x10, 0xF0, 0x35, 0x00, (length >> 8) & 0xFF, length & 0xFF,
                 (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF])
    r = k_req(t, req)
    if r and len(r) >= 10 + length and r[3] == 0x36 and r[4] == 0x01:
        return r[10:10 + length], r
    return None, r


# ---- programming -------------------------------------------------------------------------------------------

#: Where flash may be programmed: the calibration (SA3 and SA4) and the unused sectors SA16 to SA18.
WRITE_BAND_LO = 0x008000
WRITE_BAND_HI = 0x020000
SHADOW_BAND_LO = 0x0D0000
SHADOW_BAND_HI = 0x100000
WRITE_BANDS = ((WRITE_BAND_LO, WRITE_BAND_HI), (SHADOW_BAND_LO, SHADOW_BAND_HI))
SHADOW_BASE = 0x0E0000

#: The most data one message may bring. Measured on a car: 4, 16 and 64 bytes work, 96 and more wedge the cable.
KERNEL_WRITE_CEILING = 64


class WriteWhitelistError(Exception):
    """Refused, before anything was sent: that is not a place where flash may be programmed."""


def stream_section(t, cal_base, data, *, chunk=64, resume=False, tries=8):
    """Program `data` from `cal_base` on. True if every piece was confirmed.

    The flash program compares every word with what it should be before it confirms, so nothing is read back
    here; verify_section() checks the whole afterwards. That needs a blank sector, because programming can only
    turn ones into zeros. With `resume`, every piece is read first: it is skipped if it is already right, and
    refused if it would need a one."""
    assert cal_base % 2 == 0 and len(data) % 2 == 0, "AMD word-program needs even addr + even length"
    lo, hi = cal_base, cal_base + len(data)
    if not any(bl <= lo and hi <= bh for bl, bh in WRITE_BANDS):
        raise WriteWhitelistError(
            f"refusing to program 0x{lo:06X}-0x{hi:06X}: only the calibration and the spare sectors may be written")
    if chunk > KERNEL_WRITE_CEILING:
        chunk = KERNEL_WRITE_CEILING
    if chunk % 2:
        chunk -= 1
    for off in range(0, len(data), chunk):
        ca, cd = cal_base + off, data[off:off + chunk]
        if resume:
            pre, _ = k_read35(t, ca, len(cd))
            if pre is None or len(pre) != len(cd):
                print(f"    0x{ca:06X} could not be read first, stopping."); return False
            if any((p & c) != c for p, c in zip(pre, cd)):
                print(f"    0x{ca:06X} would need an erase: {pre.hex(' ')} -> {cd.hex(' ')}")
                return False
            if pre == cd:
                continue
        for attempt in range(tries):
            t.tp()
            r = k_req(t, build_transfer_data(ca, cd, tt=0x00, safe=False))
            if r and len(r) >= 4 and r[3] == 0x76:
                break
            ack = ('7F/' + r[-2:-1].hex()) if (r and len(r) >= 5 and r[3] == 0x7F) else (r.hex() if r else 'none')
            print(f"      0x{ca:06X} +{len(cd)}B try {attempt+1}: answer {ack}, again", flush=True)
            time.sleep(0.15)
        else:
            print(f"    0x{ca:06X} failed after {tries} tries, stopping.")
            return False
    return True


# ---- checking ----------------------------------------------------------------------------------------------

def crc32_mpeg2(data: bytes) -> int:
    """The flash program's CRC: polynomial 0x04C11DB7, nothing reflected, no final XOR. Unlike the real
    CRC-32/MPEG-2 it starts from 0."""
    crc = 0x00000000
    for b in data:
        crc ^= (b << 24)
        crc &= 0xFFFFFFFF
        for _ in range(8):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
    return crc


def verify_section(t, cal_base, cal_len, expected_crc, *, tries=48, sleep_s=0.1):
    """Whether the ECU's own CRC of this range is the expected one.

    It works on it in the background, 1 KB at a time. Until it is done it answers 7D FF; asking again does not
    start it over. The final answer repeats the range, which guards against that of an earlier question."""
    req = bytes([0x6C, 0x10, 0xF0, 0x3D, 0x02,
                 (cal_len >> 16) & 0xFF, (cal_len >> 8) & 0xFF, cal_len & 0xFF,
                 (cal_base >> 16) & 0xFF, (cal_base >> 8) & 0xFF, cal_base & 0xFF])
    for _ in range(tries):
        r = k_req(t, req)
        if r is None:
            time.sleep(sleep_s)
            continue
        if len(r) >= 6 and r[3] == 0x7D and r[4] == 0xFF:
            time.sleep(sleep_s)
            continue
        if len(r) >= 15 and r[3] == 0x7D and r[4] == 0x02:
            echo_len = (r[5] << 16) | (r[6] << 8) | r[7]
            echo_addr = (r[8] << 16) | (r[9] << 8) | r[10]
            if echo_len != cal_len or echo_addr != cal_base:
                print(f"    CRC answer for another range (0x{echo_addr:06X} +0x{echo_len:X}, not "
                      f"0x{cal_base:06X} +0x{cal_len:X}), asking again.")
                time.sleep(sleep_s)
                continue
            crc = (r[11] << 24) | (r[12] << 16) | (r[13] << 8) | r[14]
            if crc == expected_crc:
                return True
            print(f"    CRC of 0x{cal_base:06X} +0x{cal_len:X} is 0x{crc:08X}, not 0x{expected_crc:08X}.")
            return False
        time.sleep(sleep_s)
    print(f"    no CRC of 0x{cal_base:06X} +0x{cal_len:X} after {tries} tries.")
    return False


def blank_check(t, base, size, *, chunk=4, reread=4):
    """Whether this range is all FF, by its CRC. The chance that another content has the same one is 1 in 4
    billion, and programming would then fail."""
    blank_crc = crc32_mpeg2(b"\xFF" * size)
    tries = max(48, (size // 512) + 32)
    return verify_section(t, base, size, blank_crc, tries=tries)


# ---- the spare sector, and the copy to the calibration -----------------------------------------------------

#: Where the final copy may go, and how large those sectors are: SA3 and SA4. Never the boot sector.
ERASE_WHITELIST = (0x008000, 0x010000)
_ERASE_SECTOR_SIZE = {0x008000: 0x008000, 0x010000: 0x010000}


class InternalCopyError(Exception):
    """Refused, before anything was sent: that is not a sector which may be erased or copied to."""


def erase_shadow(t, *, base=SHADOW_BASE, check_size=0x008000, tries=90, confirm_blank=True):
    """Erase the spare sector. True if the ECU says so and the part that will be used is blank."""
    if base != SHADOW_BASE:
        raise InternalCopyError(f"refusing to erase 0x{base:06X}: only the spare sector 0x{SHADOW_BASE:06X} may be")

    req = bytes([0x6C, 0x10, 0xF0, 0x3D, 0x05,
                 (base >> 16) & 0xFF, (base >> 8) & 0xFF, base & 0xFF])
    t._raw(t.ch.build_write_msgs(req))       # once, never again

    LB = (bytes.fromhex("6c10f0"), bytes.fromhex("6d10f0"))
    HDR = (bytes.fromhex("6cf010"), bytes.fromhex("6df010"))
    acked = False
    for _ in range(tries):
        t.tp()
        rx = t._raw(t.ch.build_read_msgs(8, 100), to=250)
        if rx is None:
            continue
        for m in X3Channel.parse_read_reply(rx)["messages"]:
            if len(m) < 5 or m[:3] in LB:
                continue
            if m[:3] not in HDR or j1850_crc(m[:-1]) != m[-1]:
                continue
            if m[3] == 0x7F:
                print(f"    erasing 0x{base:06X} was refused by the flash program: {m.hex(' ')}")
                return False
            if m[3] == 0x7D and m[4] == 0x05 and len(m) >= 6:
                if m[5] == 0x00:
                    acked = True
                    break
                print(f"    erasing 0x{base:06X} failed in the chip, status 0x{m[5]:02X}: {m.hex(' ')}")
                return False
        if acked:
            break
    if not acked:
        print(f"    erasing 0x{base:06X}: no answer after {tries} tries.")
        return False

    if confirm_blank and not blank_check(t, base, check_size):
        print(f"    erasing 0x{base:06X}: confirmed, but {check_size} bytes of it are not blank.")
        return False
    return True


def internal_copy(t, dst, src, count, *, tries=90):
    """The one step that touches the calibration the ECU runs on: it erases `dst` and copies `src` there by
    itself. That takes about a second and needs no cable, so losing the cable meanwhile does no harm. Losing
    power does.

    Returns (done, status). If it failed the copy in the spare sector is still there, so it can be done again."""
    if dst not in ERASE_WHITELIST:
        raise InternalCopyError(f"refusing to copy to 0x{dst:06X}: only the calibration sectors may be written")
    if count != _ERASE_SECTOR_SIZE[dst]:
        raise InternalCopyError(f"refusing to copy 0x{count:X} bytes to 0x{dst:06X}: it has to be the whole sector, "
                                f"0x{_ERASE_SECTOR_SIZE[dst]:X}")
    if not (SHADOW_BAND_LO <= src and src + count <= SHADOW_BAND_HI):
        raise InternalCopyError(f"refusing to copy from 0x{src:06X}: that is not a spare sector")
    if not (dst + count <= src or src + count <= dst):
        raise InternalCopyError(f"refusing to copy 0x{src:06X} over itself")

    req = bytes([0x6C, 0x10, 0xF0, 0x3D, 0x07,
                 (dst >> 16) & 0xFF, (dst >> 8) & 0xFF, dst & 0xFF,
                 (src >> 16) & 0xFF, (src >> 8) & 0xFF, src & 0xFF,
                 (count >> 16) & 0xFF, (count >> 8) & 0xFF, count & 0xFF])
    t._raw(t.ch.build_write_msgs(req))       # once, never again

    LB = (bytes.fromhex("6c10f0"), bytes.fromhex("6d10f0"))
    HDR = (bytes.fromhex("6cf010"), bytes.fromhex("6df010"))
    for _ in range(tries):
        t.tp()
        rx = t._raw(t.ch.build_read_msgs(8, 100), to=250)
        if rx is None:
            continue
        for m in X3Channel.parse_read_reply(rx)["messages"]:
            if len(m) < 5 or m[:3] in LB:
                continue
            if m[:3] not in HDR or j1850_crc(m[:-1]) != m[-1]:
                continue
            if m[3] == 0x7F:
                print(f"    copying to 0x{dst:06X} was refused by the flash program: {m.hex(' ')}")
                return False, None
            if m[3] == 0x7D and m[4] == 0x07 and len(m) >= 6:
                status = m[5]
                if status == 0x00:
                    return True, 0x00
                print(f"    copying to 0x{dst:06X} failed in the chip, status 0x{status:02X}: {m.hex(' ')}")
                return False, status
    print(f"    copying to 0x{dst:06X}: no answer after {tries} tries.")
    return False, None


# ---- before the flash program runs, and after --------------------------------------------------------------

def raw_reply(t, j, tries=10):
    """Send j and return every message with a right check byte that is not our own."""
    LB = (bytes.fromhex("6c10f0"), bytes.fromhex("6c10f1"), bytes.fromhex("6d10f0"), bytes.fromhex("8cfef0"))
    t.tp(); t._raw(t.ch.build_write_msgs(j)); out = []
    for _ in range(tries):
        t.tp()
        rx = t._raw(t.ch.build_read_msgs(6, 80), to=150)
        if rx is None:
            continue
        for m in X3Channel.parse_read_reply(rx)["messages"]:
            if m[:3] in LB or len(m) < 4:
                continue
            if j1850_crc(m[:-1]) == m[-1] and m not in out:
                out.append(m)
        time.sleep(0.02)
    return out


def wrote_ok(frames):
    return any(len(m) >= 5 and m[3] == 0x76 for m in frames)


def read_identity(t, tries=1, to=300):
    """Ask the ECU's own software for its VIN and calibration by address (Mode 23). Whether it answers at all is
    what counts: many keep the VIN to themselves. Prints what it gets, for the caller to keep out of the log."""
    def rd(addr, n):
        out, a = b"", addr
        while len(out) < n:
            t.tp()                               # without it, a slow answer makes the ECU refuse high speed later
            r = t.req(bytes([0x6C, 0x10, 0xF0, 0x23,
                             (a >> 16) & 0xFF, (a >> 8) & 0xFF, a & 0xFF, 0x01]),
                      to=to, tries=tries)
            if r and r[0] == 0x63 and len(r) >= 8:
                out += r[-5:-1]; a += 4          # some echo two address bytes, some three. The data is last
            else:
                return out or None
        return out[:n]
    answered = False
    for addr, n, lbl in ((0x004056, 17, "VIN    @0x004056"), (0x018228, 32, "cal-ID @0x018228")):
        d = rd(addr, n)
        if d:
            answered = True
            asc = "".join(chr(b) if 32 <= b < 127 else "." for b in d)
            print(f"  {lbl}: {asc!r}  ({d.hex(' ')})")
        else:
            print(f"  {lbl}: no answer")
    return answered


def revert_1x(t):
    """Hand the ECU back to its own software (Mode 20), at the current speed and at the normal one."""
    try:
        t._raw(t.ch.build_write_msgs(bytes.fromhex("6cfef020")), to=200); time.sleep(0.1)
        t._raw(t.ch.build_data_rate_switch(10400)); time.sleep(0.1)
        t._raw(t.ch.build_connect(10400)); time.sleep(0.1)
        t._raw(t.ch.build_write_msgs(bytes.fromhex("6cfef020")), to=200)
        time.sleep(1.0)
    except Exception:
        pass


def put_chunk(t, addr, data, timeout_s=6.0, resend_s=0.8):
    """Put a piece in the ECU's RAM. True once it is confirmed. Sent again if that takes too long, but the
    tester-present messages never stop: a gap of a second or more hangs the ECU, and only disconnecting the
    battery helps then."""
    fr = build_transfer_data(addr, data)
    t._raw(t.ch.build_write_msgs(fr))
    t0 = time.time(); last = t0
    while time.time() - t0 < timeout_s:
        t.tp()
        rx = t._raw(t.ch.build_read_msgs(8, 80), to=150)
        if rx:
            for m in X3Channel.parse_read_reply(rx)["messages"]:
                if (m[:3] in (bytes.fromhex("6cf010"), bytes.fromhex("6cf110"))
                        and len(m) >= 5 and m[3] == 0x76 and j1850_crc(m[:-1]) == m[-1]):
                    return True
        if time.time() - last >= resend_s:
            t._raw(t.ch.build_write_msgs(fr)); last = time.time()
    return False
