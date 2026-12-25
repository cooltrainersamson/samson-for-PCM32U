"""pcm_tuner.sim — a simulated cable with a simulated ECU behind it, for tests: a TOPDON X3, an OBDLink or an ELM327.

It replaces the USB device or the serial port and nothing above it, so the real driver, frame builders and flash
primitives run unchanged. Until a kernel is started the ECU is a small model of the factory OS,
limited to what sessions with a car recorded. Starting the uploaded code switches to an emulated
68k CPU (Unicorn) that runs it, so the real flash program, against a model of the flash chip, the
J1850 controller and the chip-select registers.

What it can't show: electrical noise, real timing, and the factory OS beyond what is modelled. The two adapters behave
as their manuals say, not as a real one was seen to.

    with sim.plugged_in(dump_bytes) as ecu: ...                     # needs pyusb, pyserial, numpy and unicorn
    with sim.plugged_in(dump_bytes, adapter="obdlink") as ecu: ...

To try the app without a car: `npm run dev:sim`, which runs ../simulated-ecu.sh.
"""
from __future__ import annotations

import contextlib
import json
import os
import struct
import sys
import time
import types
from collections import deque

import serial
import serial.tools.list_ports
import unicorn as uc
import unicorn.m68k_const as m68k
import usb.core
import usb.util

from .image import CAL, TOLD, _CAL_ID
from .transport import key_for_seed_algo31 as _key, j1850_crc

FLASH_SIZE = 0x100000
#: AM29F800BB bottom-boot sectors.
SECTORS = [(0x0000, 0x4000), (0x4000, 0x2000), (0x6000, 0x2000), (0x8000, 0x8000),
           *((a, 0x10000) for a in range(0x10000, FLASH_SIZE, 0x10000))]
DLC_CMD, DLC_TX, DLC_STATUS, DLC_RX = 0xFFF60C, 0xFFF60D, 0xFFF60E, 0xFFF60F
CSOR0 = 0xFFFA4E                    # chip select: the flash takes writes only while this is 0x7020
RAM = (0xFF8000, 0x8000)            # RAM and the registers above it
OS_WINDOW = (0xFF8E08, 0xFFB7FF)    # where the factory OS lets Mode 36 write
OS_MAX_FRAME = 64                   # and the largest block it answers (measured 2026-07-11)
OS_HANDS_OUT = (CAL, (0xFF8000, 0xFFC000))   # the memory it reads for anybody who asks


class Ecu:
    """The ECU. `flash` is its chip; `log` is every J1850 message it received, in order."""

    def __init__(self, flash: bytes, *, seed: int = 0x018B, key: int | None = None, key_on: bool = True, id_answers: bool = False,
                 hands_out: bool = True):
        """`key`: if it is not the one that belongs to the `seed`. `id_answers`: whether its ID pages can be read by address,
        which no ECU did so far. `hands_out`: whether it reads any memory for others at all. All known ones do."""
        assert len(flash) == FLASH_SIZE
        self.flash = bytearray(flash)
        self.seed, self.key, self.key_on = seed, _key(seed) if key is None else key, key_on
        self.id_answers, self.hands_out = id_answers, hands_out
        self.log: list[bytes] = []
        self.erased: list[int] = []         # sector bases, in order
        self.bricked = False                # booted with a calibration it can't start on
        self.not_ready_for_4x = False       # answers Mode A0 with "not ready"
        self.fail_programs_at: int | None = None     # a flash cell that won't program
        self.lose_power_after_erase_of: int | None = None
        self.outbox: deque[bytes] = deque()
        self._boot()

    # ---- power and boot -----------------------------------------------------------------
    def _boot(self) -> None:
        self.kernel = None
        self.baud, self.unlocked, self.wrong_keys, self.locked_out = 10400, False, 0, False
        self.ram = bytearray(RAM[1])
        self.outbox.clear()
        sa3 = self.flash[0x8000:0x10000]
        # Boot copies SA3 into the bus controller's setup, so a blank or half-written SA3 leaves
        # the ECU silent for good.
        self.bricked = sa3.count(0xFF) > 0x7000

    def power_cycle(self) -> None:
        """Battery disconnected and reconnected: RAM is lost, whatever was running is gone."""
        self._boot()

    # ---- bus ------------------------------------------------------------------------------
    def receive(self, msg: bytes, baud: int) -> None:
        if baud != self.baud or not self.key_on or self.bricked:
            return
        self.log.append(bytes(msg))
        if self.kernel:
            self.kernel.receive(msg)
        else:
            self._os(msg)

    def run(self, ms: int) -> None:
        """Let the ECU work for about this long."""
        if self.kernel:
            self.kernel.run(passes=max(1, ms // 25))

    def _reply(self, tester: int, body: bytes) -> None:
        self.outbox.append(bytes([0x6C, tester, 0x10]) + body)

    # ---- factory OS: only what the live logs show ------------------------------------------
    def _os(self, m: bytes) -> None:
        if len(m) < 4 or m[1] not in (0x10, 0xFE) or m[2] not in (0xF0, 0xF1):
            return
        t, mode, a = m[2], m[3], m[4:]
        if mode == 0x28:
            self._reply(t, b"\x68\x00")
        elif mode == 0x27 and a[:1] in (b"\x01", b"\x02"):
            # 34: open, 35: wrong key, 36: one too many of them, 37: not for the next ten seconds
            if self.unlocked:
                say = bytes(2) if a[0] == 1 else b"\x34"
            elif self.locked_out:
                say = b"\x37"
            elif a[0] == 1:
                say = self.seed.to_bytes(2, "big")
            elif int.from_bytes(a[1:3], "big") == self.key:
                self.unlocked, self.wrong_keys, say = True, 0, b"\x34"
            else:
                self.wrong_keys += 1
                self.locked_out = self.wrong_keys >= 2
                say = b"\x36" if self.locked_out else b"\x35"
            self._reply(t, b"\x67" + a[:1] + say)
        elif mode == 0x23:
            # Locked or not. test_ecu_code.py has the ECU's own code answer the same.
            addr = int.from_bytes(a[:3], "big")
            page = self.id_answers and 0x4000 <= addr < 0x8000
            no = b"\x7F\x23" + a[:5]
            if not self.hands_out:
                self._reply(t, no + b"\x11")
            elif len(a) != 4 or a[3] != 1:
                self._reply(t, no + b"\x12")
            elif page or any(lo <= addr and addr + 4 <= hi for lo, hi in OS_HANDS_OUT):
                where, at = (self.ram, addr - RAM[0]) if addr >= RAM[0] else (self.flash, addr)
                self._reply(t, b"\x63" + a[1:3] + where[at:at + 4])
            else:
                self._reply(t, no + b"\x31")
        elif mode == 0x3C and len(a) == 1:
            told = self._told(a[0])
            self._reply(t, b"\x7C" + a + told if told else b"\x7F\x3C" + a + b"\x12")
        elif mode == 0xA0:
            ready = self.unlocked and not self.not_ready_for_4x
            self._reply(t, b"\xE0\xAA" if ready else b"\x7F\xA0\x22")
            self._granted_4x = ready
        elif mode == 0xA1 and getattr(self, "_granted_4x", False):
            self.baud = 41600
        elif mode == 0x34 and self.unlocked:
            self._reply(t, b"\x74\x00\x44")
        elif mode == 0x36 and self.unlocked:
            self._os_download(t, a)
        elif mode == 0x20:
            self._reply(t, b"\x60")
            self.baud, self.unlocked = 10400, False

    def _told(self, what: int) -> bytes:
        """Mode 3C. That the ECU's own code answers just this is what tests/test_ecu_code.py shows."""
        at, size = TOLD.get(what, (0, 0))
        page = 0x4000 if self.flash[0x4000:0x4002] == b"\x80\x80" else 0x6000
        name = _CAL_ID.search(self.flash, 0x10000, 0x20000)
        at += page - 0x4000 if at < 0x8000 else name.start() - 0x18000 if name else 0
        return bytes(what == 1) + bytes(self.flash[at:at + size])       # a zero before the first part of the VIN

    def _os_download(self, t: int, a: bytes) -> None:
        tt, n, addr = a[0], int.from_bytes(a[1:3], "big"), int.from_bytes(a[3:6], "big")
        data, ck = a[6:6 + n], int.from_bytes(a[6 + n:8 + n], "big")
        if n > OS_MAX_FRAME or len(data) != n:
            return                                                  # no answer at all, as measured
        if sum(a[:6 + n]) & 0xFFFF != ck:
            self._reply(t, b"\x7F\x36" + a[:6] + b"\x77")
            return
        if not (OS_WINDOW[0] <= addr and addr + n - 1 <= OS_WINDOW[1]):
            self._reply(t, b"\x7F\x36" + a[:6] + b"\x42")
            return
        self.ram[addr - RAM[0]:addr - RAM[0] + n] = data
        if tt == 0x80:
            self.kernel = Kernel(self, addr)        # it jumps there before it would have answered
        else:
            self._reply(t, b"\x76\x00\x73")


class Kernel:
    """The uploaded code, running on an emulated 68k."""

    def __init__(self, ecu: Ecu, entry: int):
        self.ecu = ecu
        self.rx: deque[int] = deque()       # one incoming message, then its completion code
        self.tx = bytearray()
        self.tx_cmd = 0
        self.seq: list[tuple[int, int]] = []    # flash command cycles so far
        self.id_mode = False
        self.passes = 0
        self.budget = 0
        self.resetting = False
        m = self.m = uc.Uc(uc.UC_ARCH_M68K, uc.UC_MODE_BIG_ENDIAN)
        m.ctl_set_cpu_model(m68k.UC_CPU_M68K_M68020)
        # The flash is read-only to the CPU, so every write to it lands in _flash_write instead.
        m.mem_map(0, FLASH_SIZE, uc.UC_PROT_READ)
        m.mem_write(0, bytes(ecu.flash))
        m.mem_map(*RAM)
        m.mem_write(RAM[0], bytes(ecu.ram))
        m.mem_map(0xFFFFE000, 0x2000)                               # HARDWARE_IO
        m.hook_add(uc.UC_HOOK_MEM_WRITE_PROT, self._flash_write)
        m.hook_add(uc.UC_HOOK_MEM_READ, self._dlc_read, None, DLC_STATUS, DLC_RX)
        m.hook_add(uc.UC_HOOK_MEM_WRITE, self._dlc_write, None, DLC_CMD, DLC_TX)
        m.reg_write(m68k.UC_M68K_REG_SR, 0x2700)
        m.reg_write(m68k.UC_M68K_REG_A7, 0xFF80D8)                  # the OS's own stack
        self.pc = entry
        self.run(passes=4)

    # ---- running ----------------------------------------------------------------------------
    def receive(self, msg: bytes) -> None:
        self.rx.extend(msg)
        self.rx.append(-1)
        self.run(passes=1)

    def run(self, passes: int) -> None:
        """Run until the kernel has nothing left to read and has polled the bus `passes` times."""
        if self.ecu.kernel is not self and self.ecu.kernel is not None:
            return
        self.passes, self.budget = 0, passes
        self.m.emu_start(self.pc, 0xFFFFFFFF)
        self.pc = self.m.reg_read(m68k.UC_M68K_REG_PC)
        if self.resetting:                  # Mode 20: it stopped feeding the watchdog, which resets it
            replies = list(self.ecu.outbox)
            self.ecu._boot()
            self.ecu.outbox.extend(replies)

    def _stop(self) -> None:
        self.m.emu_stop()

    # ---- J1850 controller -------------------------------------------------------------------
    def _dlc_read(self, m, _access, addr, _size, _value, _):
        if addr == DLC_STATUS:
            if not self.rx:
                self.passes += self.tx_cmd not in (0x14, 0x0C)      # it also polls while transmitting
                if self.passes > self.budget:
                    self._stop()
                state = 0x00
            else:
                state = 0xE0 if self.rx[0] < 0 else 0x20            # completion code / data byte
            m.mem_write(DLC_STATUS, bytes([state]))
        elif addr == DLC_RX:
            m.mem_write(DLC_RX, bytes([max(0, self.rx.popleft()) if self.rx else 0]))

    def _dlc_write(self, _m, _access, addr, _size, value, _):
        value &= 0xFF
        if addr == DLC_CMD:
            self.tx_cmd = value
            if value == 0x14:
                self.tx = bytearray()
        elif addr == DLC_TX and self.tx_cmd != 0x03:                # 0x03 = flush, its byte is not sent
            self.tx.append(value)
            if self.tx_cmd == 0x0C:                                 # that was the last byte
                self.ecu.outbox.append(bytes(self.tx))
                if self.tx[3:4] == b"\x60":
                    self.resetting = True
                    self._stop()

    # ---- AM29F800BB -------------------------------------------------------------------------
    def _flash_write(self, m, _access, addr, size, value, _):
        value &= 0xFFFF
        if size != 2 or bytes(m.mem_read(CSOR0, 2)) != b"\x70\x20":
            return True                                             # write enable is off: nothing happens
        if self.seq[-1:] == [(0xAAA, 0xA0A0)]:
            self._program(m, addr, value)
            self.seq = []
            return True
        if value in (0xF0F0, 0xFFFF):
            self._id(m, False)
            self.seq = []
            return True
        self.seq.append((addr, value))
        unlock = [(0xAAA, 0xAAAA), (0x554, 0x5555)]
        if self.seq == [*unlock, (0xAAA, 0x9090)]:
            self._id(m, True)
            self.seq = []
        elif len(self.seq) == 6 and self.seq[:5] == [*unlock, (0xAAA, 0x8080), *unlock] and value == 0x3030:
            self._erase(m, addr)
            self.seq = []
        elif self.seq != ([*unlock, (0xAAA, 0x8080), *unlock])[:len(self.seq)] and \
                self.seq != [*unlock, (0xAAA, 0xA0A0)]:
            self.seq = []                                           # not a command this chip knows
        return True

    def _id(self, m, on: bool) -> None:
        self.id_mode = on
        m.mem_write(0, b"\x00\x01\x22\x58" if on else bytes(self.ecu.flash[:4]))

    def _program(self, m, addr: int, value: int) -> None:
        if self.ecu.fail_programs_at is not None and addr <= self.ecu.fail_programs_at < addr + 2:
            return
        now = int.from_bytes(self.ecu.flash[addr:addr + 2], "big") & value      # can only clear bits
        self.ecu.flash[addr:addr + 2] = now.to_bytes(2, "big")
        m.mem_write(addr, now.to_bytes(2, "big"))

    def _erase(self, m, addr: int) -> None:
        base, size = next(s for s in SECTORS if s[0] <= addr < s[0] + s[1])
        self.ecu.erased.append(base)
        self.ecu.flash[base:base + size] = b"\xFF" * size
        m.mem_write(base, b"\xFF" * size)
        if self.ecu.lose_power_after_erase_of == base:
            self.ecu.power_cycle()
            self._stop()


class Cable:
    """The USB side of an X3 as pyusb sees it: every frame written gets one answer to read."""

    VID, PID = 0xA8A8, 0x2534

    def __init__(self, ecu: Ecu, *, millivolts: int = 12600):
        self.ecu, self.millivolts = ecu, millivolts
        self.baud = 10400
        self.mask = self.pattern = None
        self.answers: deque[bytes] = deque()
        self.unplugged = False
        self.on_reply = None                # test hook: (msg) -> msg, or None to lose it
        self.on_send = None                 # test hook: (msg) -> None, may unplug or raise
        self.stuck = False                  # passes nothing on until it is reset

    # ---- what pyusb calls --------------------------------------------------------------------
    def reset(self):
        self.stuck = False
        self.answers.clear()
        self.ecu.outbox.clear()             # what was said while nobody listened is gone
        self._plugged()

    def set_configuration(self, *_):
        self._plugged()

    def clear_halt(self, _ep):
        self._plugged()

    def write(self, _ep, frame, timeout=None):
        self._plugged()
        self._frame(bytes(frame))
        return len(frame)

    def read(self, _ep, size, timeout=None):
        self._plugged()
        if not self.answers or self.stuck:
            raise usb.core.USBTimeoutError("Operation timed out")
        rx = self.answers.popleft()
        if len(rx) > size:
            raise usb.core.USBError("Overflow")
        return rx

    def _plugged(self):
        if self.unplugged:
            raise usb.core.USBError("No such device (it may have been disconnected)", errno=19)

    # ---- X3 frames ---------------------------------------------------------------------------
    def _frame(self, f: bytes) -> None:
        u32 = lambda o: struct.unpack_from("<I", f, o)[0]
        assert f[:4] == b"\x55\x55\xAA\xAA" and u32(4) == len(f), "malformed X3 frame"
        status, cmd = u32(28), u32(32)
        if cmd == 0x05:
            n = u32(64)
            msg = f[72:72 + n]
            assert len(msg) == n and len(f) == 80 + 4 * ((n - 1) // 4), "bad WriteMsgs length"
            if self.on_send:
                self.on_send(msg)
                self._plugged()
            self.ecu.receive(msg, self.baud)
            self._answer(f)
        elif cmd == 0x04:
            self._read_msgs(f, u32(36), u32(40))
        elif cmd == 0x08:
            self.mask, self.pattern = f[68:71], f[108:111]
            self._answer(f)
        elif cmd == 0x02:                   # connect (status 0) or the DATA_RATE ioctl (status 1)
            self.baud = u32(44)
            self._answer(f)
        elif (status, cmd) == (1, 0x03):    # J2534 READ_VBATT
            self._answer(f, struct.pack("<I", self.millivolts))
        elif (status, cmd) == (0, 0x0B):
            self._answer(f, b"Rlink X3 SIMULATED".ljust(80, b"\0"))
        else:
            self._answer(f, b"AD900:SAE J2534\0" if cmd == 0 else b"")

    def _answer(self, req: bytes, payload: bytes = b"", status: int = 0) -> None:
        body = req[:4] + struct.pack("<I", 40 + len(payload)) + req[8:28] + struct.pack("<I", status) + req[32:36]
        self.answers.append(body + payload + bytes(4))

    def _read_msgs(self, req: bytes, count: int, timeout_ms: int) -> None:
        if not self.ecu.outbox:
            self.ecu.run(timeout_ms)
        records = []
        while self.ecu.outbox and len(records) < count:
            msg = self.ecu.outbox.popleft()
            if self.mask and any((h & k) != p for h, k, p in zip(msg, self.mask, self.pattern)):
                continue
            msg += bytes([j1850_crc(msg)])
            if self.on_reply:
                msg = self.on_reply(msg)
                if msg is None:
                    continue
            data = msg + bytes(-len(msg) % 4)
            records.append(struct.pack("<7I", 28 + len(data), 1, 0, 0, 0, len(msg), 0) + data)
        self._answer(req, struct.pack("<I", len(records)) + b"".join(records), 0x09 if records else 0x10)


class SerialPort:
    """An OBD adapter as pyserial sees it: the commands Samson uses, as the ELM327's data sheet and the OBDLink's
    manual describe them. It only has the normal bus speed."""

    KINDS = {"elm327": ("ELM327 v1.5", None, None), "obdlink": ("ELM327 v1.4b", "STN2230 v5.6.5", "OBDLink EX r2.1")}

    def __init__(self, ecu: Ecu, kind: str, *, port: str = "/dev/cu.usbserial-000000000001", speed: int = 115200, millivolts: int = 12600):
        self.ecu, self.kind, self.speed, self.millivolts = ecu, kind, speed, millivolts
        self.banner, self.chip, self.model = self.KINDS[kind]
        self.info = types.SimpleNamespace(device=port, vid=0x0403, product=(self.model or "FT232R USB UART").split(" r")[0],
                                          manufacturer=None, description="")
        self.baudrate = 0
        self.is_open = self.unplugged = False
        self.unknown: tuple[str, ...] = ()  # commands that this copy does not know
        self.longest_answer = 1 << 16       # it drops a message from the ECU that is longer
        self.asleep = False                 # does what it is told, but does not get ready until something else arrives
        self.on_reply = self.on_send = None         # as in Cable
        self.commands: list[str] = []       # everything it was told, in order
        self._power_on()

    def _power_on(self) -> None:
        self.typed, self.output, self.last = "", bytearray(), ""
        self.echo = self.linefeeds = self.spaces = self.responses = True
        self.headers = self.long = False
        self.timeout_ms, self.bus, self.header, self.receiver = 200, 0, bytes.fromhex("686AF1"), None

    # ---- what pyserial's Serial offers -------------------------------------------------------
    def opened(self, port: str, baudrate: int, **_options) -> "SerialPort":
        self._plugged()
        if port != self.info.device:
            raise serial.SerialException(2, f"could not open port {port}: [Errno 2] No such file or directory: '{port}'")
        self.is_open, self.baudrate = True, baudrate
        return self

    @property
    def in_waiting(self) -> int:
        self._plugged()
        return len(self.output)

    def read(self, size: int = 1) -> bytes:
        self._plugged()
        data = bytes(self.output[:size])
        del self.output[:size]
        return data

    def write(self, data: bytes) -> int:
        self._plugged()
        for c in data.decode("ascii") if self.baudrate == self.speed else "?" * len(data):      # garbage at a wrong speed
            if self.asleep:                 # any character wakes it, and is lost
                self.asleep = False
                self.output += b"STOPPED\r\r>"
                continue
            if self.echo and self.baudrate == self.speed:
                self.output += c.encode()
            if c != "\r":
                self.typed += c
                continue
            line, self.typed = self.typed.replace(" ", "").upper() or self.last, ""
            self.last = line
            self.commands.append(line)
            answer = self._command(line)
            if not self.asleep:
                end = "\r\n" if self.linefeeds else "\r"
                self.output += (answer.replace("\n", end) + (end if answer else "") + end + ">").encode()
        return len(data)

    def close(self) -> None:
        self.is_open = False

    def _plugged(self) -> None:
        if self.unplugged:
            raise serial.SerialException("device reports readiness to read but returned no data (device disconnected?)")

    # ---- commands ---------------------------------------------------------------------------
    def _command(self, line: str) -> str:
        if any(line.startswith(c) for c in self.unknown):
            return "?"
        if self.chip and line in ("STI", "STDI"):
            return self.chip if line == "STI" else self.model
        if not line.startswith("AT"):
            return self._request(line)
        name, value = line[2:4], line[4:]
        if line in ("ATZ", "ATI"):
            if line == "ATZ":
                self._power_on()
            return self.banner
        if line == "ATRV":
            return f"{self.millivolts / 1000:.1f}V"
        if line[2:] in ("E0", "E1", "L0", "L1", "S0", "S1", "H0", "H1", "R0", "R1"):
            setattr(self, {"E": "echo", "L": "linefeeds", "S": "spaces", "H": "headers", "R": "responses"}[line[2]], line[3] == "1")
        elif line in ("ATAL", "ATNL"):
            self.long = line == "ATAL"
        elif name in ("SP", "TP") and len(value) == 1:
            self.bus = int(value, 16)
        elif name == "SH" and len(value) == 6:
            self.header = bytes.fromhex(value)
        elif name == "ST" and len(value) == 2:
            self.timeout_ms = 4 * int(value, 16) or 200
        elif name in ("RA", "SR") and len(value) == 2:
            self.receiver = int(value, 16)
        elif line not in ("ATAT0", "ATAT1", "ATAT2", "ATM0", "ATM1", "ATAR"):
            return "?"
        return "OK"

    def _request(self, text: str) -> str:
        """Hex digits are a message for the ECU. An odd one at the end is how many answers to wait for."""
        try:
            count = int(text[-1], 16) if len(text) % 2 else 0
            data = bytes.fromhex(text[:len(text) // 2 * 2])
        except (ValueError, IndexError):
            return "?"
        if not data or not self.chip and len(data) > (8 if self.long else 7):       # an OBDLink sends any length
            return "?"
        if self.bus != 2:
            return "UNABLE TO CONNECT"
        if self.on_send:
            self.on_send(self.header + data)
            self._plugged()
        self.ecu.outbox.clear()             # it was not listening
        self.ecu.receive(self.header + data, 10400)
        if self.asleep or not self.responses:
            return ""
        lines: list[str] = []
        if not self.ecu.outbox:
            self.ecu.run(self.timeout_ms)
        while self.ecu.outbox and (not count or len(lines) < count):
            msg = self.ecu.outbox.popleft()
            if msg[1] != (self.header[2] if self.receiver is None else self.receiver) or len(msg) > self.longest_answer:
                continue
            msg += bytes([j1850_crc(msg)])
            if self.on_reply:
                msg = self.on_reply(msg)
                if msg is None:
                    continue
            damaged = j1850_crc(msg[:-1]) != msg[-1]
            shown = msg if self.headers else msg[3:-1]
            if not self.long and len(msg) > 11:
                shown = shown[:11]          # no more than an OBD-II message may have
            text = shown.hex(" ").upper() + " "
            lines.append((text if self.spaces else text.replace(" ", "")) + "<DATA ERROR" * damaged)
        return "\n".join(lines) or "NO DATA"


@contextlib.contextmanager
def plugged_in(flash: bytes, *, fast: bool = True, adapter: str | None = None, **ecu_options):
    """The simulated cable takes the place of any real one while this is active. `ecu.cable` is it: an X3, or the
    `adapter` that SerialPort.KINDS names.

    fast: the waits the real bus needs take no time."""
    ecu = Ecu(flash, **ecu_options)
    ecu.cable = SerialPort(ecu, adapter) if adapter else Cable(ecu)
    x3 = lambda: ecu.cable if isinstance(ecu.cable, Cable) and not ecu.cable.unplugged else None
    on_a_port = lambda: ecu.cable if isinstance(ecu.cable, SerialPort) else None

    def open_port(port, baudrate, **options):
        if not on_a_port():
            raise serial.SerialException(2, f"could not open port {port}: [Errno 2] No such file or directory: '{port}'")
        return ecu.cable.opened(port, baudrate, **options)
    saved = [(usb.core, "find", usb.core.find), (usb.util, "claim_interface", usb.util.claim_interface),
             (usb.util, "release_interface", usb.util.release_interface),
             (usb.util, "dispose_resources", usb.util.dispose_resources), (time, "sleep", time.sleep),
             (serial, "Serial", serial.Serial), (serial.tools.list_ports, "comports", serial.tools.list_ports.comports)]
    usb.core.find = lambda **ids: x3()
    usb.util.claim_interface = usb.util.release_interface = lambda *_: None
    usb.util.dispose_resources = lambda *_: None
    # Always, so that no test ever finds a real adapter on this computer.
    serial.Serial = open_port
    serial.tools.list_ports.comports = lambda *_: [ecu.cable.info] if on_a_port() and not ecu.cable.unplugged else []
    if fast:
        time.sleep = lambda _s: None
    try:
        yield ecu
    finally:
        for owner, name, original in saved:
            setattr(owner, name, original)


def main() -> int:
    """The app's engine with this ECU on its cable. <folder>/flash.bin is the chip; it is written back
    at the end, with ecu.json next to it. Files that appear in the folder while it runs flip a switch:
    unplugged, key_off, engine_running, bad_cell (holds a hex address), slow (holds milliseconds), and adapter
    (holds the name of the one that is there instead of an X3)."""
    from . import bridge
    folder = sys.argv[1]
    at = lambda name: os.path.join(folder, name)
    with open(at("flash.bin"), "rb") as f:
        flash = f.read()
    pause = time.sleep
    with plugged_in(flash) as ecu:
        def switches():
            adapter = open(at("adapter")).read().strip() if os.path.exists(at("adapter")) else None
            if adapter != getattr(ecu.cable, "kind", None):
                ecu.cable = SerialPort(ecu, adapter) if adapter else Cable(ecu)
                watch(ecu.cable)
            ecu.cable.unplugged = os.path.exists(at("unplugged"))
            ecu.key_on = not os.path.exists(at("key_off"))
            ecu.not_ready_for_4x = os.path.exists(at("engine_running"))
            ecu.fail_programs_at = int(open(at("bad_cell")).read(), 16) if os.path.exists(at("bad_cell")) else None
            if os.path.exists(at("slow")):
                pause(float(open(at("slow")).read()) / 1000)

        def watch(cable):
            plugged = cable._plugged
            cable._plugged = lambda: (switches(), plugged())
        watch(ecu.cable)
        find, notice = usb.core.find, "this is a simulated ECU, not your vehicle"

        def plug(**ids):
            switches()
            if not any(e.get("message") == notice for e in bridge.EM.run or ()):
                bridge.EM.warning(notice)                  # on the screen, and in the report
            return find(**ids)
        usb.core.find = plug
        code = bridge.main()
        with open(at("flash.bin"), "wb") as f:
            f.write(ecu.flash)
        with open(at("ecu.json"), "w") as f:
            json.dump({"own_software": ecu.kernel is None, "bricked": ecu.bricked, "erased": ecu.erased,
                       "restarts": ecu.log.count(bytes.fromhex("6cfef020"))}, f)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
