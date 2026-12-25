"""pcm_tuner.serial_adapter — OBD adapters on a serial port: the OBDLinks, and the ELM327 with its many copies.

They take the place of the TOPDON X3 underneath everything else. The code above talks to a cable in the X3's frames,
which are the calls of the J2534 standard. SerialCable carries those out with the text commands of an ELM327, which an
OBDLink understands too. Two things are different from the X3:

  * They only do the normal bus speed, 10.4 kbit/s. Samson does not flash at that speed: live.py refuses to.
  * An ELM327 sends 8 data bytes at most ("AT AL" in its data sheet). Loading a program into the ECU takes 10, so over
    such an adapter Samson can only use what the ECU's own software does: say who it is, and hand out its calibration
    four bytes at a time. That question takes 5. An OBDLink sends 2 KB and more at a time.

The port's own speed is another thing. Whatever an adapter can do there, up to 921600 for some, is between it and the
computer. It changes nothing on the bus.

The commands are those with which small programs of the author's were loaded into an ECU over an OBDLink EX in April
2026, and with which 96 KB of one were read four bytes at a time. This file itself has only met simulated adapters
(sim.SerialPort) so far. Importing it needs pyserial.
"""
from __future__ import annotations

import contextlib
import os
import re
import struct
import time
import types
from collections import deque

import serial
import serial.tools.list_ports

from .transport import TESTER, Tech2, X3Channel

#: Tried in this order. OBDLinks and most ELM327 copies with a USB plug use the first, older ones the second. Over
#: Bluetooth the speed means nothing, so the first one works.
SPEEDS = (115200, 38400, 9600, 230400, 57600)
#: Makers of the chips that such adapters have for USB: FTDI, Silicon Labs, WCH and Prolific.
CHIPS = (0x0403, 0x10C4, 0x1A86, 0x067B)
NAMES = re.compile(r"OBD|ELM ?327|ScanTool|V-?LINK|Vgate|Viecar|Veepeak|KONNWEI", re.I)
NO_ADAPTER = re.compile(r"Bluetooth-Incoming-Port|debug-console")

ELM_LONGEST = 8                     # data bytes in one message of an ELM327
TESTER_PRESENT = b"\x3F"


class Adapter:
    """The adapter itself. It takes a command, answers in text, and shows ">" when it is ready for the next one."""

    def __init__(self, port: str):
        self.port = port
        self.line = serial.Serial(port, SPEEDS[0], timeout=0.02, write_timeout=2, exclusive=True if os.name == "posix" else None)
        self.name = "ELM327"
        self.long_messages = False      # whether it can load a program into the ECU
        self.counts = True              # understands how many answers to wait for
        self.late = False               # was not ready in time, so it may still be at it
        self.settings: dict[str, str] = {}       # those that change from message to message
        self.here = float("-inf")       # when the ECU was last told that somebody is still here
        self.heard: deque[bytes] = deque()
        self.remarks: list[str] = []    # what else it said, for the log

    # ---- text -------------------------------------------------------------------------------
    def ask(self, command: str, timeout: float = 1.0) -> str:
        """Give a command and return the answer. TimeoutError if it does not get ready for the next one."""
        if self.late:                   # any character stops what it is doing, and is not used itself
            self.line.write(b" ")
            self._read(0.3)
            self.late = False
        self.line.read(self.line.in_waiting)
        self.line.write(command.encode("ascii") + b"\r")
        answer = self._read(timeout)
        if answer is None:
            self.late = True
            raise TimeoutError("the adapter stopped answering")
        lines = (line.strip() for line in re.split(r"[\r\n]+", answer))
        return "\n".join(line for line in lines if line and line != command)        # it may repeat the command

    def _read(self, timeout: float) -> str | None:
        """What it says until it is ready. None if there is no sign of that for so long."""
        text, now = bytearray(), time.monotonic()
        end, last = now + timeout, now + timeout + 5
        while now < min(end, last):
            more, now = self.line.read(self.line.in_waiting or 1), time.monotonic()
            if more:
                text += more
                if b">" in more:
                    return text[:text.index(b">")].decode("ascii", "replace")
                end = max(end, now + 0.5)
        return None

    def set(self, command: str) -> bool:
        return self.ask(command).endswith("OK")

    # ---- getting it ready -------------------------------------------------------------------
    def open(self) -> "Adapter":
        """Find the speed it talks at, see what it is and prepare it for this bus. OSError if it is no such adapter."""
        if not any(self._talks_at(speed) for speed in SPEEDS):
            raise OSError("nothing there answers like an OBD adapter")
        banner = self.ask("ATZ", 3.0) or self.ask("ATI")
        refused = [c for c in ("ATE0", "ATL0", "ATS0", "ATH1", "ATAL", "ATAT0", "ATM0") if not self.set(c)]
        chip, model = self.ask("STI"), ""        # only an OBDLink knows this one: "STN2230 v5.6.5"
        if chip.upper().startswith("STN"):
            model = self.ask("STDI")             # "OBDLink EX r2.1"
            self.name = re.sub(r" r[\d.]+$", "", model) if "OBDLINK" in model.upper() else f"OBDLink with {chip}"
            self.long_messages = "ATAL" not in refused
        else:
            chip, found = "", re.search(r"ELM ?327[ \w.]*", banner, re.I)
            self.name = found[0].strip() if found else "ELM327"
        self.remarks.append("adapter: " + ", ".join(filter(None, (
            model, chip, banner.replace("\n", " "), f"{self.line.baudrate} baud", refused and "does not know " + " ".join(refused)))))
        # "Try" leaves the adapter's own choice of bus alone, which "set" would change for good.
        if "ATE0" in refused or "ATH1" in refused or not (self.set("ATTP2") or self.set("ATSP2")):
            raise OSError(f"the {self.name} can't do J1850 VPW, the bus this ECU is on")
        self.set(f"ATRA{TESTER:02X}") or self.set(f"ATSR{TESTER:02X}")
        return self

    def _talks_at(self, speed: int) -> bool:
        self.line.baudrate = speed
        # Twice, because the first may only end what was begun at another speed. Never an empty line: that would make
        # it send its last message to the ECU again, whatever that was.
        for _ in range(2):
            with contextlib.suppress(TimeoutError):
                if re.search(r"ELM|OBD|STN", self.ask("ATI", 0.4), re.I):
                    return True
        return False

    def close(self) -> None:
        self.line.close()

    def millivolts(self) -> int:
        """The battery, at the OBD plug. 0 if it can't tell."""
        volts = re.match(r"(\d+(?:\.\d+)?) ?V", self.ask("ATRV"), re.I)
        return round(float(volts[1]) * 1000) if volts else 0

    # ---- messages ---------------------------------------------------------------------------
    @staticmethod
    def answers_to(message: bytes) -> int | None:
        """How many answers a message gets, or None if that depends on who is there."""
        if message[3:] == TESTER_PRESENT or message[3] == 0xA1 or message[3:5] == b"\x36\x80":
            return 0
        return 1 if message[1] == 0x10 else None

    def send(self, message: bytes) -> None:
        """Send a message, given with its three header bytes and without its check byte, and hear what comes back."""
        header, data, answers = message[:3], message[3:], self.answers_to(message)
        if len(data) > ELM_LONGEST and not self.long_messages:
            raise OSError(f"the {self.name} can't send a message that long")
        if data == TESTER_PRESENT:
            # The ECU's own software goes back to normal if it does not hear this one for 5 s, whatever else it hears
            # (0xAD824 in DJTF). But it takes this adapter five commands, so not every time it is asked to.
            if time.monotonic() - self.here < 2:
                return
            self.here = time.monotonic()
        if not self._setting("ATSH", header.hex().upper()):
            raise OSError(f"the {self.name} did not accept the header")
        self._setting("ATR", "0" if answers == 0 else "1")
        # How long to wait for an answer, times 4 ms. While a program is being loaded the ECU hangs if it hears nothing
        # for a second. Only an answer that is a block of memory takes longer than this.
        self._setting("ATST", "FF" if data[0] == 0x35 else "64")
        if answers != 0:
            self.heard.clear()          # what an earlier message brought is of no use any more
        text = self._say(data, answers)
        if text == "?" and answers and self.counts:
            self.counts = False
            text = self._say(data, answers)
        found = self.messages(text)
        self.heard.extend(found)
        if text and not found:
            # Of a message that arrived damaged only the start: these end up in reports, and the rest may be from the VIN.
            self.remarks.append(re.sub(r"((?:[0-9A-F]{2} ?){5})[0-9A-F ]+", r"\1…", text).replace("\n", ", "))

    def _setting(self, command: str, value: str) -> bool:
        if self.settings.get(command) != value:
            self.settings.pop(command, None)
            if not self.set(command + value):
                return False
            self.settings[command] = value
        return True

    def _say(self, data: bytes, answers: int | None) -> str:
        # The number of answers goes behind the message. Without it the adapter waits for more until its time is up.
        return self.ask(data.hex().upper() + (str(answers) if answers and self.counts else ""), 4.0)

    @staticmethod
    def messages(text: str) -> list[bytes]:
        """The messages in an answer, each with its check byte. NO DATA, BUS ERROR and the like are none, and neither
        is one that arrived damaged: it has <DATA ERROR behind it."""
        lines = (line.replace(" ", "") for line in text.split("\n"))
        return [bytes.fromhex(line) for line in lines if re.fullmatch(r"(?:[0-9A-F]{2}){5,}", line)]


class SerialCable(Tech2):
    """Such an adapter, for code that expects the X3."""

    fast = False                        # no high bus speed
    piece = 512                         # bytes per read: 0.4 s on the bus. The adapter waits for an answer for 1 s

    def __init__(self, adapter: Adapter):
        import mode_download            # one of the driver's modules
        mode_download.HDR_34 = bytes([0x6C, 0x10, TESTER])
        mode_download.HDR_36 = bytes([0x6D, 0x10, TESTER])
        self.adapter, self.port, self.name = adapter, adapter.port, adapter.name
        self.loads, self.remarks = adapter.long_messages, adapter.remarks
        self.ch = X3Channel()
        self.dev = types.SimpleNamespace(dev=adapter)
        self.sess = types.SimpleNamespace(keepalive_ping=lambda: adapter.millivolts().to_bytes(4, "little"))

    def close(self) -> None:
        self.dev.dev = None
        with contextlib.suppress(OSError):
            self.adapter.close()

    def _raw(self, frame: bytes, to: int = 1000) -> bytes | None:
        """Do what a frame for the X3 asks, and answer as it would. None if the adapter does not do it."""
        def word(at: int) -> int:
            return struct.unpack_from("<I", frame, at)[0]
        if self.dev.dev is None:
            return None
        try:
            if word(32) == 0x05:                            # send a message
                self.adapter.send(frame[72:72 + word(64)])
            elif word(32) == 0x04:                          # receive up to so many
                heard = self.adapter.heard
                if not heard:
                    time.sleep(0.01)                        # nothing comes unasked, so there is nothing to wait for
                    return _reply(frame, status=0x10)
                found = [heard.popleft() for _ in range(min(word(36), len(heard)))]
                records = (struct.pack("<7I", 28 + (len(m) + 3 & ~3), 1, 0, 0, 0, len(m), 0) + m + bytes(-len(m) % 4) for m in found)
                return _reply(frame, struct.pack("<I", len(found)) + b"".join(records), 0x09)
            elif word(32) == 0x02 and word(44) != 10400:    # another bus speed
                return None
            return _reply(frame)
        except OSError:                                     # pyserial's errors and a timeout are of this kind
            return None


def _reply(frame: bytes, payload: bytes = b"", status: int = 0) -> bytes:
    """What the X3 answers to a frame. Its last four bytes are a CRC that nobody checks."""
    return frame[:4] + struct.pack("<I", 40 + len(payload)) + frame[8:28] + struct.pack("<I", status) + frame[32:36] + payload + bytes(4)


# ---- finding one --------------------------------------------------------------------------------------------

def ports() -> list[dict]:
    """The serial ports of this computer, for the user to choose from, those with a chip that such adapters have first.
    `likely`: Samson may try it without asking.

    That is only a port with the name of an OBD adapter. Many other things have the same chips, and just opening its port
    can restart one: a 3D printer in the middle of a print, for example."""
    found = [p for p in serial.tools.list_ports.comports() if not NO_ADAPTER.search(p.device)]
    return [{"port": p.device, "name": p.product or p.description or "",
             "likely": bool(NAMES.search(f"{p.device} {p.product} {p.manufacturer} {p.description}"))}
            for p in sorted(found, key=lambda p: p.vid not in CHIPS)]


def open_cable(port: str | None = None) -> SerialCable | None:
    """The adapter on this port, or the first likely one that answers. None if there is no port to try. OSError, with
    the reason, if there is but it did not work."""
    trouble: OSError | None = None
    for name in [port] if port else [p["port"] for p in ports() if p["likely"]]:
        adapter = None
        try:
            adapter = Adapter(name)
            return SerialCable(adapter.open())
        except OSError as e:
            trouble = e
            if adapter:
                adapter.close()
    if trouble:
        raise trouble
    return None
