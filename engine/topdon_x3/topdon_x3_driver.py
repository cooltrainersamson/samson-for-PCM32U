"""USB driver for the TOPDON RLink X3: open it, send a frame, get the answer.

The frames were worked out from USB captures:

    55 55 AA AA | total length | tag | sec | inner length | tag | channel | status | cmd | payload | CRC

Everything after the first four bytes is a 32-bit little-endian word. The inner length is the total less 20,
and sec = tag + 0xAAAA5569 + inner length. Commands to the cable itself, which are the ones here, have the
channel FFFFFFFF:

    status 0, cmd 0x00, "J2534-1:ArtiDiag VCI"      who are you? "AD900:SAE J2534"
    status 0, cmd 0x0B                              firmware version
    status 1, cmd 0x03                              battery in millivolts (J2534 READ_VBATT)

Those without a payload are 40 bytes long. Their CRC was solved from 110 captured ones, and is only known for
tags like theirs. native_x3_channel.py makes the frames that go to the ECU.
"""
from __future__ import annotations

import os
import struct
from pathlib import Path
from typing import Optional

os.environ.setdefault("DYLD_LIBRARY_PATH", "/opt/homebrew/opt/libusb/lib")
import numpy as np
import usb.core
import usb.util

VID, PID = 0xA8A8, 0x2534
EP_OUT, EP_IN = 0x02, 0x81

PREAMBLE = b"\x55\x55\xAA\xAA"
SEC_CONST = 0xAAAA5569
FLAGS_CONSTANT = 0xFFFFFFFF

_HERE = Path(__file__).parent
_F_PATH = _HERE / "crc_F_len40.npy"
_CONST_PATH = _HERE / "crc_const_len40.txt"

_F_LEN40: Optional[np.ndarray] = None
_CRC_CONST_LEN40: Optional[int] = None


def _load_crc_artifacts() -> tuple[np.ndarray, int]:
    global _F_LEN40, _CRC_CONST_LEN40
    if _F_LEN40 is None:
        _F_LEN40 = np.load(_F_PATH)
        _CRC_CONST_LEN40 = int(_CONST_PATH.read_text().strip(), 16)
    return _F_LEN40, _CRC_CONST_LEN40  # type: ignore


def crc_for_len40_body(body: bytes) -> int:
    """The CRC of a 40-byte frame, given without it."""
    F, K = _load_crc_artifacts()
    if len(body) != 36:
        raise ValueError(f"len40-frame body must be 36 bytes, got {len(body)}")
    bits = np.unpackbits(np.frombuffer(body, dtype=np.uint8), bitorder="little")
    out_bits = (bits @ F) % 2
    pred = 0
    for k in range(32):
        if out_bits[k]:
            pred |= 1 << k
    return pred ^ K


def build_frame(tag: int, status: int, cmd: int) -> bytes:
    """A command to the cable itself, without a payload."""
    inner_len = 20
    total_len = 40
    sec = (tag + SEC_CONST + inner_len) & 0xFFFFFFFF
    body = (PREAMBLE
            + struct.pack("<I", total_len)
            + struct.pack("<I", tag)
            + struct.pack("<I", sec)
            + struct.pack("<I", inner_len)
            + struct.pack("<I", tag)
            + struct.pack("<I", FLAGS_CONSTANT)
            + struct.pack("<I", status)
            + struct.pack("<I", cmd))
    return body + struct.pack("<I", crc_for_len40_body(body))


def parse_response(data: bytes) -> dict | None:
    if len(data) < 40 or data[:4] != PREAMBLE:
        return None
    total = struct.unpack_from("<I", data, 4)[0]
    status = struct.unpack_from("<I", data, 28)[0]
    cmd = struct.unpack_from("<I", data, 32)[0]
    payload = data[36:total-4]
    return dict(status=status, cmd=cmd, payload=payload)


class X3Device:
    """The USB device: open it, send frames, receive answers."""

    def __init__(self):
        self.dev = None

    def open(self):
        self.dev = usb.core.find(idVendor=VID, idProduct=PID)
        if self.dev is None:
            raise RuntimeError(f"TOPDON X3 not found (VID:PID = {VID:04X}:{PID:04X})")
        # A session that ended badly leaves it stuck: every write times out until it is reset. After the
        # reset it is a new device to the computer, which takes a moment to appear.
        try: self.dev.reset()
        except usb.core.USBError: pass
        import time as _time
        for _ in range(30):
            self.dev = usb.core.find(idVendor=VID, idProduct=PID)
            if self.dev is not None:
                break
            _time.sleep(0.1)
        if self.dev is None:
            raise RuntimeError("X3 did not re-enumerate after reset")
        try:
            self.dev.set_configuration(1)
        except usb.core.USBError:
            pass
        usb.util.claim_interface(self.dev, 0)
        for ep in (EP_OUT, EP_IN):
            try: self.dev.clear_halt(ep)
            except usb.core.USBError: pass
        return self

    def close(self):
        if self.dev:
            try: usb.util.release_interface(self.dev, 0)
            except Exception: pass
            try: usb.util.dispose_resources(self.dev)
            except Exception: pass
            self.dev = None

    def transact(self, tx_frame: bytes, *, timeout_ms: int = 2000,
                 recv_buf: int = 1024) -> bytes:
        """Send a frame, read back the answer."""
        self.dev.write(EP_OUT, tx_frame, timeout=timeout_ms)
        return bytes(self.dev.read(EP_IN, recv_buf, timeout=timeout_ms))


class X3Session:
    """Commands to the cable itself."""

    # Tags from the captures. The CRC of a 40-byte frame is only known for tags like these.
    CAPTURED_TAG_POOL = [
        0x0015A905, 0x005EE153, 0x00CEDE39, 0x00EBE501, 0x00F611EB, 0x01105FE2,
        0x01333812, 0x013946F3, 0x018A4098, 0x01A688D9, 0x01AF7718, 0x01EF6FE4,
        0x02273F30, 0x025802AA, 0x028E8F9C, 0x02CFA731, 0x02E01436, 0x02E43B06,
        0x02FC2FDF, 0x030285DF, 0x0313594E, 0x03157DB8, 0x03299383, 0x032BABAC,
        0x033377A5, 0x035BEDA8, 0x0375D0D4, 0x038470FD, 0x038AEAC7, 0x03C6EDB5,
        0x03D0DF78, 0x03D19314, 0x03D598A4, 0x03D6202F, 0x03D786AA, 0x03DC5929,
        0x03DE9C59, 0x03E876D1, 0x03F23587, 0x04566B2E, 0x0464D08C, 0x046FEDA7,
        0x04CE0410, 0x04DA32B9, 0x04DA6215, 0x0522D599, 0x0587F868, 0x05CB4A84,
        0x05D31E35, 0x05FA67FC, 0x061EF04E, 0x0648705B, 0x064A7D1F, 0x0679F28A,
        0x069B0B5A, 0x069F5BAF, 0x06B3B751, 0x06C1BD5E, 0x073DB2F5, 0x074A8605,
        0x076EF811, 0x07DB9093, 0x07DF474D, 0x0847EB76, 0x08539389, 0x086979C8,
        0x08B204A3, 0x08C0EE0C, 0x090C605C, 0x094B21CA, 0x0A95B500, 0x0B0B1DD3,
        0x0B151E56, 0x0C4ABEAF, 0x0C5E040C, 0x0CC26E01, 0x0CDC663A, 0x0CF25F82,
        0x0CF4FD30, 0x0CF5FF24, 0x0CF61984, 0x0CF670E0, 0x0CF82B28, 0x0CFA57F7,
        0x0CFA8D70, 0x0CFCF302, 0x0D4244AD, 0x0D485C59, 0x0E0129B7, 0x0E11E8A7,
        0x0E36D915, 0x0E5AF3D0, 0x0E94B02E, 0x0E9D8932, 0x0ECAB99C, 0x0ED8BF5A,
        0x0F1463F7, 0x0F353F91, 0x0FF94C1E,
    ]

    # "J2534-1:ArtiDiag VCI", as captured. Without it the cable ignores 40-byte frames if the session before
    # sent it a command it did not know.
    IDENTITY_FRAME = bytes.fromhex(
        "5555aaaa40000000cd1a2a0a6270d4b42c000000cd1a2a0a"
        "ffffffff00000000000000004a323533342d313a417274"
        "69446961672056434900000000435ea2a6"
    )

    def __init__(self, dev: X3Device, *, auto_init: bool = True):
        self.dev = dev
        self._tag_pool_idx = 0
        if auto_init:
            self.session_init()

    def session_init(self) -> str:
        """Needed at the start of every session. Returns what the cable calls itself."""
        rx = self.dev.transact(self.IDENTITY_FRAME)
        parsed = parse_response(rx)
        if not parsed:
            raise RuntimeError(f"identity response malformed: {rx.hex()}")
        return parsed["payload"].decode("ascii", "ignore").rstrip("\x00")

    def _next_tag(self) -> int:
        tag = self.CAPTURED_TAG_POOL[self._tag_pool_idx % len(self.CAPTURED_TAG_POOL)]
        self._tag_pool_idx += 1
        return tag

    def query_version(self) -> str:
        """Its firmware, such as "Rlink X3 VciV4.1 May 15 2026 V1.04"."""
        tag = self._next_tag()
        tx = build_frame(tag, status=0, cmd=0x0B)
        rx = self.dev.transact(tx)
        parsed = parse_response(rx)
        if not parsed:
            raise RuntimeError(f"bad response: {rx.hex()}")
        for end in range(len(parsed["payload"])):
            if parsed["payload"][end] == 0:
                break
        else:
            end = len(parsed["payload"])
        return parsed["payload"][:end].decode("ascii", "replace")

    def keepalive_ping(self) -> bytes:
        """The battery voltage at the OBD plug: millivolts, as a 32-bit little-endian word."""
        tag = self._next_tag()
        tx = build_frame(tag, status=1, cmd=3)
        rx = self.dev.transact(tx)
        parsed = parse_response(rx)
        return parsed["payload"] if parsed else b""
