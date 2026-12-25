"""A connection to the ECU through the X3: send a message, get the answer.

It uses the addresses of GM's own programming tool, the Tech 2: 6C for requests, 6D for data, from F0. The ECU's
own software takes others too, but the flash program that Samson loads does not.
"""
import os, time
os.environ.setdefault("DYLD_LIBRARY_PATH", "/opt/homebrew/opt/libusb/lib")
import usb.core
from topdon_x3_driver import X3Device, X3Session
from native_x3_channel import X3Channel
import mode_download

TESTER = 0xF0


def j1850_crc(d):
    """The check byte at the end of every J1850 message."""
    c = 0xFF
    for b in d:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x1D) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c ^ 0xFF


class Tech2:
    def __init__(self, prio36=0x6D):
        mode_download.HDR_34 = bytes([0x6C, 0x10, TESTER])
        mode_download.HDR_36 = bytes([prio36, 0x10, TESTER])
        self.ch = X3Channel()
        self.dev = X3Device().open()
        self.sess = X3Session(self.dev)
        self._raw(self.ch.build_connect(10400))
        self._raw(self.ch.build_pass_filter(bytes.fromhex("6cf110")))
        print("  fw:", self.sess.query_version())

    def _raw(self, fr, to=1000):
        """One frame to the cable, and its answer or None."""
        try:
            self.dev.dev.write(0x02, fr, timeout=800)
        except usb.core.USBError:
            return None
        try:
            return bytes(self.dev.dev.read(0x81, 2048, timeout=to))
        except usb.core.USBTimeoutError:
            return None

    def tp(self):
        """Mode 3F to everyone: still here. The ECU gives up on a session that is silent for too long."""
        self._raw(self.ch.build_write_msgs(bytes.fromhex("8cfef03f")), to=150)

    def req(self, j1850, to=1000, tries=8, count=6):
        """Send a message and return the first answer whose check byte is right, without its header. `count`: for how many
        messages the cable waits, or else until the time is up. Our own, which it hands back, is one of them."""
        self._raw(self.ch.build_write_msgs(j1850))
        for _ in range(tries):
            rx = self._raw(self.ch.build_read_msgs(count, to), to=to + 500)
            if rx is None:
                continue
            rep = X3Channel.parse_read_reply(rx)
            for m in rep["messages"]:
                if m[:3] in (bytes.fromhex("6c10f0"), bytes.fromhex("6c10f1")):
                    continue          # our own, which the cable hands back
                if m[:3] in (bytes.fromhex("6cf010"), bytes.fromhex("6cf110")) and len(m) >= 5:
                    if j1850_crc(m[:-1]) == m[-1]:
                        return m[3:]
            time.sleep(0.02)
        return None

    def close(self):
        try:
            self.dev.close()
        except Exception:
            pass
