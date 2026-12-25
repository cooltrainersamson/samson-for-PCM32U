"""The X3's frames for talking to the ECU over J1850 VPW: connect, set the speed, filter, write, read.

They carry the calls of the J2534 standard. The header is described in topdon_x3_driver.py; here the channel
is 0x0DBC0001. A frame is a captured one with some fields filled in, because its CRC is only known near what
was captured: x3_templates.json holds one for each length of message, and the filter.

A message to the ECU (WriteMsgs, cmd 5) has this payload, in 32-bit little-endian words:

    count = 1 | timeout | size | protocol | rx status | tx flags | timestamp | data size | extra | data

with the data padded to four bytes, so a frame is 80 + 4 * ((data size - 1) // 4) bytes long.
"""
from __future__ import annotations

import json
import os
import struct

from x3_crc import crc_for

HERE = os.path.dirname(os.path.abspath(__file__))


def usb_len_for_datasize(D: int) -> int:
    return 80 + 4 * ((D - 1) // 4)


def load_templates() -> dict:
    """{(cmd, frame length): a captured frame, its data set to zero}."""
    with open(os.path.join(HERE, "x3_templates.json")) as f:
        return {tuple(map(int, key.split("/"))): bytes.fromhex(frame) for key, frame in json.load(f).items()}


def _finalize(body_wo_crc: bytes) -> bytes:
    return body_wo_crc + struct.pack("<I", crc_for(body_wo_crc))


class X3Channel:
    """Makes the frames, and takes the answers apart."""

    def __init__(self):
        self.tmpl = load_templates()
        self.channel_id = 0x0DBC0001

    def _template(self, cmd, total_len):
        t = self.tmpl.get((cmd, total_len))
        if t is not None:
            return bytearray(t)
        raise ValueError(f"no template for cmd=0x{cmd:02X} len={total_len}")

    def build_write_msgs(self, j1850: bytes) -> bytes:
        """Send this message to the ECU: with its three header bytes, without its check byte."""
        D = len(j1850)
        total_len = usb_len_for_datasize(D)
        fr = self._template(0x05, total_len)
        struct.pack_into("<I", fr, 24, self.channel_id)
        struct.pack_into("<I", fr, 64, D)
        data_off = 72
        for i in range(data_off, len(fr) - 4):
            fr[i] = 0
        fr[data_off:data_off + D] = j1850
        struct.pack_into("<I", fr, 44, total_len - 48)
        return _finalize(bytes(fr[:-4]))

    # Two captured frames. Only the speed at offset 44 is changed in them, and with it the CRC.
    #   connect:         status 0, protocol 1, flags 0, 10400 baud
    #   set the speed:   status 1, one parameter, DATA_RATE (1), its value
    _CONNECT_BASE = bytes.fromhex(
        "5555aaaa34000000ced3f10657299cb120000000ced3f1060100bc0d"
        "00000000020000000100000000000000a028000013098877")
    _IOCTL_BASE = bytes.fromhex(
        "5555aaaa3400000064fe5c01ed5307ac2000000064fe5c010100bc0d"
        "01000000020000000100000001000000b14d00000fb66473")

    def _shift_baud(self, base: bytes, baud: int) -> bytes:
        from shift_crc import crc_from_base
        tgt = bytearray(base)
        struct.pack_into("<I", tgt, 44, baud)
        crc, ok = crc_from_base(base, bytes(tgt[:-4]))
        if not ok:
            raise RuntimeError("shift-CRC: baud change hit an undetermined distance")
        return bytes(tgt[:-4]) + crc.to_bytes(4, "little")

    def build_connect(self, baud: int = 10400) -> bytes:
        """Open the channel at the normal speed."""
        return self._shift_baud(self._CONNECT_BASE, baud)

    def build_data_rate_switch(self, baud: int = 41600) -> bytes:
        """Change the speed of the open channel: 10400, or 41600 for high speed."""
        return self._shift_baud(self._IOCTL_BASE, baud)

    _FILTER_MASK_OFF = 68
    _FILTER_PAT_OFF = 108

    def build_pass_filter(self, want_header: bytes) -> bytes:
        """Let messages with this header through.

        The mask has to stay the captured one, EA D8 8D, because its CRC is not known for others. It lets our
        own messages (6C 10 F1) through as well as the ECU's (6C F1 10), so the caller has to tell them apart."""
        from shift_crc import crc_from_base
        assert len(want_header) == 3
        base = self.tmpl[(0x08, 124)]
        mask = base[self._FILTER_MASK_OFF:self._FILTER_MASK_OFF + 3]
        pattern = bytes(want_header[i] & mask[i] for i in range(3))
        fr = bytearray(base)
        fr[self._FILTER_PAT_OFF:self._FILTER_PAT_OFF + 3] = pattern
        crc, ok = crc_from_base(base, bytes(fr[:-4]))
        if not ok:
            raise RuntimeError("filter pattern change hit an undetermined distance")
        return bytes(fr[:-4]) + crc.to_bytes(4, "little")

    # A captured request for messages, on another channel: one message, wait up to 500 ms.
    _READ_BASE = bytes.fromhex(
        "5555aaaa3000000005cecd0d8a2378b81c00000005cecd0d"
        "01005e0200000000040000000100000 0f4010000f5bdf84e".replace(" ", ""))

    def build_read_msgs(self, count: int = 1, timeout_ms: int = 500) -> bytes:
        """Ask for up to `count` received messages, waiting up to `timeout_ms` for them."""
        from shift_crc import crc_from_base
        base = self._READ_BASE
        fr = bytearray(base)
        struct.pack_into("<I", fr, 24, self.channel_id)
        struct.pack_into("<I", fr, 36, count)
        struct.pack_into("<I", fr, 40, timeout_ms)
        crc, ok = crc_from_base(base, bytes(fr[:-4]))
        if not ok:
            raise RuntimeError("shift-CRC: read-msgs edit hit an undetermined distance")
        return bytes(fr[:-4]) + crc.to_bytes(4, "little")

    @staticmethod
    def parse_read_reply(rx: bytes):
        """The messages in the answer to build_read_msgs(), each with its J1850 check byte at the end.

        Status 16 means there are none. Otherwise the payload is their number, then for each one its length,
        followed by the same fields as in a message that is sent, with the data size 20 bytes on and the data
        28 bytes on."""
        if len(rx) < 40:
            return {"status": None, "count": 0, "messages": [], "raw": []}
        status = int.from_bytes(rx[28:32], "little")
        body = rx[36:-4]
        if status == 16 or len(body) < 4:
            return {"status": status, "count": 0, "messages": [], "raw": []}
        count = int.from_bytes(body[0:4], "little")
        msgs, raw = [], []
        off = 4
        for _ in range(count):
            if off + 28 > len(body):
                break
            rxstatus = int.from_bytes(body[off + 8:off + 12], "little")
            datasize = int.from_bytes(body[off + 20:off + 24], "little")
            if datasize == 0 or off + 28 + datasize > len(body):
                break
            data = body[off + 28:off + 28 + datasize]
            msgs.append(data)
            raw.append({"data": data, "rxstatus": rxstatus})
            off += 4 + 24 + ((datasize + 3) & ~3)
        return {"status": status, "count": count, "messages": msgs, "raw": raw}
