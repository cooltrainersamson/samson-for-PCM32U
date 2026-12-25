"""pcm_tuner.transport — the way to the cables: the TOPDON X3, whose driver is in ../topdon_x3, and the adapters of
serial_adapter.py. Importing it needs pyusb; nothing that works offline imports it."""
from __future__ import annotations

import ctypes.util
import os
import sys

import usb.backend.libusb1

# The driver's modules import each other by name. In a packaged engine they are at the top already.
_DRIVER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "topdon_x3")
if _DRIVER not in sys.path:
    sys.path.insert(0, _DRIVER)

from native_x3_channel import X3Channel                         # noqa: E402, F401
from seedkey import key_for_seed_algo31                         # noqa: E402, F401
from tech2_process import TESTER, Tech2, j1850_crc              # noqa: E402, F401


def _find_libusb(name: str) -> str | None:
    """libusb is what the X3 needs. The packed engine has one with it and takes no other. From source it is an installed one,
    or that of the Python package libusb-package."""
    if hasattr(sys, "_MEIPASS"):
        return next((os.path.join(sys._MEIPASS, f) for f in os.listdir(sys._MEIPASS) if f.startswith("libusb-1.0")), None)
    if found := ctypes.util.find_library(name):
        return found
    try:
        import libusb_package
    except ImportError:
        return None
    return str(libusb_package.get_library_path() or "") or None


def libusb() -> str | None:
    """Which libusb is used, or None if there is none. pyusb keeps to the first one that it gets."""
    backend = usb.backend.libusb1.get_backend(find_library=_find_libusb)
    return backend and str(backend.lib._name)


libusb()


class X3Cable(Tech2):
    """The TOPDON X3. What else Samson has to know about a cable is the same for those of serial_adapter.py."""

    name, port = "TOPDON X3", "x3"
    fast = True         # it can do the high bus speed. Without that Samson does not flash
    loads = True        # its messages are long enough to load a program into the ECU
    piece = 1024        # bytes per read. 2 KB replies wedged the link in July; never go above this
    remarks: list[str] = []             # what an adapter said besides messages. The X3 says nothing


def open_cable(port: str | None = None) -> Tech2:
    """Open the cable that is plugged in, at the normal speed: the X3, or else an adapter on a serial port. With the
    `port` of an earlier cable, only that one. Whoever calls this has to close() it.

    RuntimeError if there is none, usb.core.USBError if the X3 is there but can't be opened, and another OSError if
    there is a port that may have an adapter but it did not work."""
    import usb.core
    from . import serial_adapter
    if port in (None, X3Cable.port):
        try:
            return X3Cable()
        except (RuntimeError, usb.core.NoBackendError):             # not plugged in, or no library to look for it
            cable = None if port else serial_adapter.open_cable()
            if cable is None:
                raise
            return cable
    return serial_adapter.open_cable(port)


def read_mem(t: Tech2, addr: int) -> bytes | None:
    """Four bytes of memory, from the ECU's own software (Mode 23), or None.

    Some ECUs repeat three bytes of the address in the answer, others (2001 Rodeo, Axiom) only the last two."""
    req = bytes([0x6C, 0x10, TESTER, 0x23,
                 (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF, 0x01])
    r = t.req(req)
    if not (r and r[0] == 0x63):
        return None
    a3 = req[4:7]
    if len(r) >= 8 and r[1:4] == a3:
        return bytes(r[4:8])
    if len(r) >= 7 and r[1:3] == a3[1:]:
        return bytes(r[3:7])
    if len(r) >= 7:
        return bytes(r[3:7])
    return None
