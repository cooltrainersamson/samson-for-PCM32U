"""A stricter simulated ECU, for the tests of Samson's own flash program.

pcm_tuner/sim.py is made for trying the app: its flash chip and its bus controller answer at once and never get in the
way. This one gets in the way as real ones do, according to the datasheets of the Am29F800B and the MC68332 and to
what the ECU's own software does with the same hardware. It takes the place of sim.Kernel, the running program:

  * There is time. Bytes take as long on the bus as they really do, and so do an erase and a program.
  * The flash chip shows its state instead of its content while it is busy, bit by bit as in its datasheet. Bits that
    are undefined there are random here. It can fail, be protected, or be another chip.
  * The bus controller has room for 11 bytes to send and 20 to receive, reports it with a delay, hears its own messages
    and marks them.
  * Both watchdogs restart the ECU if they are not fed for too long.
  * Power can be cut at any moment, also while the chip erases or programs.
  * Whatever a real ECU would not forgive ends the test: see Broken.

What it still can't show is in ../flash-program/BENCH_TEST.md.
"""
from __future__ import annotations

import contextlib
import os
import random
import struct
from collections import deque
from unittest import mock

import unicorn as uc
import unicorn.m68k_const as m68k

from pcm_tuner import sim

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.join(os.path.dirname(HERE), "flash-program")
PROGRAM, LOADER = os.path.join(FOLDER, "samson_flash.bin"), os.path.join(FOLDER, "stage1.bin")

US = 16.78                          # processor cycles in a microsecond
MS = 1000 * US
PER_WORD = 5                        # cycles for a word of code. Most take fewer
OUTSIDE = 24                        # more for the chip with the second watchdog: it is on a slow clock of its own
RAM, IO = 0xFF8000, 0xFFC000        # 16 KB each

WINDOW_OPEN, WINDOW_SHUT, READS_FLASH = 0x7020, 0x6020, 0x6820
UNLOCK = [(0x555, 0xAA), (0x2AA, 0x55)]


class Broken(AssertionError):
    """The program did something that a real ECU would not forgive."""


class Flash:
    """The Am29F800BB: page and table numbers are those of its datasheet, 21504 revision E8."""

    def __init__(self, kernel, *, erase_ms=1000.0, word_us=(8, 40), maker=0x01, device=0x2258, protected=(), bad_cell=None,
                 silent_cell=None, disturbs=None, bad_sector=None, never_ready=False):
        self.kernel, self.data = kernel, kernel.ecu.flash
        self.erase_ms, self.word_us, self.protected = erase_ms, word_us, protected
        self.maker, self.device = maker, device
        self.bad_cell, self.bad_sector, self.never_ready = bad_cell, bad_sector, never_ready
        self.silent_cell = silent_cell      # this byte comes out wrong, and the chip does not say so
        self.disturbs = disturbs            # (address, another one that changes when this one is programmed)
        self.dice = random.Random(1)
        self.seq: list[tuple[int, int]] = []
        self.job = None                     # (kind, address, value, done, gives up) while it is at work
        self.stuck = False                  # gave up, and waits for the reset command
        self.shows_id = False
        self.unsettled = False
        self.toggle = 0
        self.jobs = 0
        self.cut: tuple[int, float] | None = None       # cut the power in this job, after this part of it
        self.programmed: list[int] = []

    # ---- reading: Table 6, "Write Operation Status" -----------------------------------------
    def read(self, addr: int, size: int) -> int:
        if size == 4:
            return self.word(addr) << 16 | self.word(addr + 2)
        w = self.word(addr & ~1)
        return w if size == 2 else w >> 8 * (1 - (addr & 1)) & 0xFF

    def word(self, addr: int) -> int:
        noise = self.dice.getrandbits(16)
        if self.job:
            kind, at, value, done, gives_up = self.job
            if kind == "erase":
                self.kernel.now += 100 * US             # nobody has to watch every one of 100,000 looks at it
            now = self.kernel.now
            if self.cut and self.jobs == self.cut[0] and now >= self.cut[1]:
                self.cut_power()
                return noise
            if done is not None and now >= done:
                self._finish()
            else:
                self.toggle ^= 0x40
                right_place = at <= addr < at + (self._sector(at)[1] if kind == "erase" else 2)
                bit7 = (0 if kind == "erase" else ~value & 0x80) if right_place else noise & 0x80
                late = 0x20 if gives_up is not None and now >= gives_up else 0
                self.stuck = bool(late)
                return noise & 0xFF17 & ~0x80 | bit7 | self.toggle | late
        if self.shows_id:
            return {0: noise & 0xFF00 | self.maker, 1: self.device}.get(addr >> 1 & 0xFF, noise)
        now = int.from_bytes(self.data[addr:addr + 2], "big")
        if self.unsettled:                              # "DQ7 may change asynchronously with DQ0-DQ6"
            self.unsettled = False
            return noise & ~0x80 | now & 0x80
        return now

    # ---- writing: Table 5, "Command Definitions" --------------------------------------------
    def write(self, addr: int, size: int, value: int) -> None:
        if self.kernel.window != WINDOW_OPEN:
            raise Broken(f"wrote {value:04X} to the flash at {addr:06X} without the write strobe")
        if size != 2:
            raise Broken("the chip is 16 bits wide")
        command, at = value & 0xFF, addr >> 1 & 0x7FF                   # notes 4 and 5: the rest is not looked at
        if self.job and not self.stuck:
            if command == 0xF0:
                return None                                             # "the device ignores reset commands"
            raise Broken(f"wrote {value:04X} to the flash while it was busy")
        if self.seq[-1:] == [(0x555, 0xA0)] and len(self.seq) == 3:
            self.seq = []
            return self._start("program", addr, value)
        if command == 0xF0:
            self.job, self.stuck, self.shows_id, self.seq = None, False, False, []
            return None
        if self.stuck or self.shows_id:
            raise Broken("the chip has to be reset first")
        self.seq.append((at, command))
        if self.seq == [*UNLOCK, (0x555, 0x90)]:
            self.shows_id, self.seq = True, []
        elif len(self.seq) == 6 and self.seq[:5] == [*UNLOCK, (0x555, 0x80), *UNLOCK] and command == 0x30:
            self.seq = []
            self._start("erase", self._sector(addr)[0], 0xFFFF)
        elif self.seq != [*UNLOCK, (0x555, 0x80), *UNLOCK][:len(self.seq)] and self.seq != [*UNLOCK, (0x555, 0xA0)]:
            raise Broken(f"not a command of this chip: {self.seq}")
        return None

    def _sector(self, addr: int) -> tuple[int, int]:
        return next(s for s in sim.SECTORS if s[0] <= addr < s[0] + s[1])

    def _start(self, kind: str, addr: int, value: int) -> None:
        self.jobs += 1
        now, size = self.kernel.now, 2
        if kind == "erase":
            size, takes = self._sector(addr)[1], 50 * US + self.erase_ms * MS
            fails = addr == self.bad_sector
            self.kernel.ecu.erased.append(addr)
        else:
            takes = self.dice.uniform(*self.word_us) * US
            old = int.from_bytes(self.data[addr:addr + 2], "big")
            fails = old & value != value or self.bad_cell is not None and addr <= self.bad_cell < addr + 2
            self.programmed.append(addr)
        if self._sector(addr)[0] in self.protected:                 # it only pretends for a moment
            kind, takes, fails = "pretend", (100 if kind == "erase" else 2) * US, False
        self.job = kind, addr, value, None if fails or self.never_ready else now + takes, now + 3 * takes if fails else None
        if self.cut and self.jobs == self.cut[0]:
            self.cut = self.jobs, now + self.cut[1] * takes

    def _finish(self) -> None:
        kind, addr, value, *_ = self.job
        self.job, self.unsettled = None, True
        if kind == "erase":
            size = self._sector(addr)[1]
            self.data[addr:addr + size] = b"\xFF" * size
        elif kind == "program":
            self.data[addr:addr + 2] = (int.from_bytes(self.data[addr:addr + 2], "big") & value).to_bytes(2, "big")
            if self.silent_cell is not None and addr <= self.silent_cell < addr + 2:
                self.data[self.silent_cell] ^= 0x01
            if self.disturbs and self.disturbs[0] == addr:
                self.data[self.disturbs[1]] ^= 0x10

    def cut_power(self) -> None:
        """An erase or a program that is cut short leaves anything behind, but only where it was at work."""
        if self.job:
            kind, addr, value, *_ = self.job
            if kind == "erase":
                size = self._sector(addr)[1]
                old = self.data[addr:addr + size]
                self.data[addr:addr + size] = bytes(self.dice.choice((b, 0, 0xFF, self.dice.getrandbits(8))) for b in old)
            elif kind == "program":
                old = int.from_bytes(self.data[addr:addr + 2], "big")
                self.data[addr:addr + 2] = (old & (value | self.dice.getrandbits(16))).to_bytes(2, "big")
            self.job = None
        self.kernel.end("power")


def airtime(b: int) -> float:
    """How long a byte takes at high speed, in microseconds: eight pulses of 16 or 32. Which are long depends on the bit
    and on its place, because the pulses are high and low in turn."""
    return 128 + 16 * bin(b ^ 0x55).count("1")


class Controller:
    """The J1850 controller and the bus. No datasheet of it could be found, so this is what the ECU's own software
    takes for granted: see ../flash-program/README.md."""

    SENDS = 11
    START, END, PAUSE = 50, 70, 75      # microseconds: the pulse a message starts with, its end, and the gap after it
    LAG = 1.5                           # microseconds until the status shows what was just written

    def __init__(self, kernel, *, fast=True, echo=True, leaves_high_speed=False, keeps=20, says_when_given_up=False):
        self.kernel, self.echo, self.leaves_high_speed, self.keeps = kernel, echo, leaves_high_speed, keeps
        self.fast, self.us = fast, US if fast else 4 * US       # the tester's speed, and how long everything takes with it
        self.says_when_given_up = says_when_given_up            # an end also for a message that was given up
        self.blocked = False                # something holds the bus: nothing gets out any more
        self.config = 0x0885 if fast else 0x0085
        self.command = 0
        self.out: deque[tuple[int, int, float]] = deque()       # (command, byte, when it was written)
        self.open = False                   # a message was started and not finished
        self.rx: deque[tuple[str, int]] = deque()
        self.coming: deque[tuple[float, bytes, int]] = deque()  # (when, message, how it ends)
        self.active = None                  # (when, what happens then)
        self.sending = False
        self.free = 0.0                     # when the bus was last quiet
        self.overruns = self.heard = 0
        self.unended = False                # the last thing that was read was not the end of a message
        self.gave_up = 0

    # ---- registers ------------------------------------------------------------------------
    def status(self) -> int:
        self.advance()
        now, n = self.kernel.now, len(self.rx)
        if not n:
            received = 0
        elif self.rx[0][0] == "end":
            received = 7 if n == 1 else 5 + n % 2
        else:
            received = 4 if n == 1 else 3 if n > 11 else 2 if any(k == "end" for k, _ in self.rx) else 1
        level = sum(at <= now - self.LAG * US for _, _, at in self.out)
        room = 0 if not level else 3 if level >= self.SENDS else 2 if level > 8 else 1
        return received << 5 | (not self.active) << 4 | room

    def receive(self) -> int:
        self.advance()
        if not self.rx:
            return 0xFF
        kind, value = self.rx.popleft()
        self.unended = kind == "data"
        return value

    def write(self, addr: int, size: int, value: int) -> None:
        self.advance()
        if size == 2 and addr == sim.DLC_CMD:
            self.command, value = value >> 8, value & 0xFF
        elif size != 1:
            raise Broken("the bus controller has no registers of that size")
        elif addr == sim.DLC_CMD:
            self.command = value
            return
        general, send, received = self.command >> 5, self.command >> 2 & 7, self.command & 3
        if general == 7:
            self.out.clear()
            self.open = False
            self.gave_up += 1
            if self.sending:
                self.active, self.sending, self.free = None, False, self.kernel.now
                if self.says_when_given_up:
                    self._keep("end", 0x90)
        elif general or received:
            raise Broken(f"command {self.command:02X} was not expected")
        if send:
            if send not in (1, 3, 5):
                raise Broken(f"command {self.command:02X} is unknown")
            if (send == 5) == self.open:
                raise Broken("a message in the middle of another" if self.open else "a byte that belongs to no message")
            if len(self.out) >= self.SENDS:
                raise Broken("more to send than the controller has room for")
            self.open = send != 3
            self.out.append((send, value, self.kernel.now))

    # ---- the bus --------------------------------------------------------------------------
    def _keep(self, kind: str, value: int) -> None:
        if len(self.rx) >= self.keeps:
            self.overruns += 1
            if kind == "end":
                self.rx[-1] = ("end", value | 0xC0)
            return
        self.rx.append((kind, value))

    def next_event(self) -> float | None:
        """When something happens next if the program does nothing."""
        if self.active:
            return self.active[0]
        if self.blocked:
            return None
        starts = [at for at in (self.coming[0][0] if self.coming else None, self.out[0][2] if self.out else None) if at is not None]
        return max(min(starts), self.free + self.PAUSE * self.us) if starts else None

    def advance(self) -> None:
        while (at := self.next_event()) is not None and at <= self.kernel.now:
            if self.active:
                self.active[1](at)
            elif self.out and (not self.coming or self.out[0][2] <= self.coming[0][0]):
                self.sent, self.sending = bytearray(), True
                self.active = at + self.START * self.us, self._send_next
            else:
                _, message, ending = self.coming.popleft()
                if bool(self.config & 0x0800) != self.fast:             # at another speed this is just noise
                    message, ending = b"", 0x80
                self.arriving = deque(message), ending
                self.active = at + self.START * self.us, self._arrive_next

    def _arrive_next(self, at: float) -> None:
        message, ending = self.arriving
        if message:
            b = message.popleft()
            self.active = at + airtime(b) * self.us, lambda t: (self._keep("data", b), self._arrive_next(t))
        else:
            def end(t):
                self.active, self.free = None, t
                self.heard += 1
                self._keep("end", ending)
                if ending & 0x83 == 0x83 and self.leaves_high_speed:
                    self.config &= ~0x0800
            self.active = at + (airtime(0) + self.END) * self.us, end

    def _send_next(self, at: float) -> None:
        if not self.out or self.out[0][2] > at:
            raise Broken(f"the next byte came too late, after {len(self.sent)}")
        kind, b, _ = self.out.popleft()
        self.sent.append(b)

        def done(t):
            if self.echo:
                self._keep("data", b)
            if kind != 3:
                self._send_next(t)
                return
            self.active = t + (airtime(0) + self.END) * self.us, finished

        def finished(t):
            self.active, self.sending, self.free = None, False, t
            if self.echo:
                self._keep("end", 0x30)
            self.kernel.answered(bytes(self.sent))
        self.active = at + airtime(b) * self.us, done


class Kernel:
    """The uploaded code on an emulated processor, with a clock."""

    def __init__(self, ecu, entry: int, *, patience_ms=26.0, aligned=False, **options):
        self.ecu, self.now, self.until = ecu, 0.0, 0.0
        self.window, self.window_since = WINDOW_SHUT, 0.0
        self.patience = patience_ms * MS
        self.fed = {"first": 0.0, "second": 0.0}
        self.hungriest = 0.0                # the longest that a watchdog had to wait
        self.over = None                    # why it no longer runs
        self.problem = None
        self.cop = 0
        self.half_fed = False
        self.idle = 0                       # how often in a row it looked for a message and there was nothing
        self.waits = 0.0                    # when it did so for the first time. A test may set it back to 0
        chip = {k: options.pop(k) for k in list(options) if k not in ("fast", "echo", "leaves_high_speed", "keeps", "says_when_given_up")}
        self.flash, self.dlc = Flash(self, **chip), Controller(self, **options)

        m = self.m = uc.Uc(uc.UC_ARCH_M68K, uc.UC_MODE_BIG_ENDIAN)
        m.ctl_set_cpu_model(m68k.UC_CPU_M68K_M68020)
        m.mem_map(RAM, 0x4000)
        m.mem_write(RAM, bytes(ecu.ram[:0x4000]))
        m.mmio_map(0, sim.FLASH_SIZE, self._reads(lambda a, n, _: self.flash.read(a, n)), None, self._writes(self.flash.write), None)
        # 24 address lines: the registers are there twice for the processor
        m.mmio_map(IO, 0x4000, self._reads(self._io_read), True, self._writes(self._io_write), None)
        m.mmio_map(0xFF000000 | IO, 0x4000, self._reads(self._io_read), False, self._writes(self._io_write), None)
        m.hook_add(uc.UC_HOOK_BLOCK, self._block)
        if aligned:
            m.hook_add(uc.UC_HOOK_MEM_READ | uc.UC_HOOK_MEM_WRITE, self._aligned, None, RAM, RAM + 0x3FFF)
        m.reg_write(m68k.UC_M68K_REG_SR, 0x2700)
        m.reg_write(m68k.UC_M68K_REG_A7, 0xFF80D8)
        self.pc = entry
        self._run(100 * MS)                                 # the app waits 0.4 seconds after starting it

    # ---- what sim.Ecu calls -----------------------------------------------------------------
    def receive(self, msg: bytes, ending: int = 0) -> None:
        """A message on the bus. `ending`: what the controller says about it, 0 for a good one."""
        self.dlc.coming.append((self.now, bytes(msg), ending))
        self._run((sum(map(airtime, msg)) + airtime(0) + 300) * self.dlc.us)

    def run(self, passes: int) -> None:
        """What sim.py counts as a pass is 25 ms. Like a cable, this returns as soon as there is an answer."""
        self._run(passes * 25 * MS, early=True)

    # ---- running ----------------------------------------------------------------------------
    def _run(self, cycles: float, early: bool = False) -> None:
        if self.over:
            return
        self.until, self.early = self.now + cycles, early
        while self.now < self.until and not self.over:
            try:
                self.m.emu_start(self.pc, 0xFFFFFFFF)
            except uc.UcError as e:
                self._trouble(e)
            self.pc = self.m.reg_read(m68k.UC_M68K_REG_PC)
            if self.problem:
                raise self.problem
        self.dlc.advance()

    def _trouble(self, error: uc.UcError) -> None:
        """The processor takes an exception, or comes back from one. The emulator leaves both to us."""
        m, sp, at = self.m, self.m.reg_read(m68k.UC_M68K_REG_A7), self.m.reg_read(m68k.UC_M68K_REG_PC)
        if RAM <= at < IO and bytes(m.mem_read(at, 2)) == b"\x4E\x73":                 # rte
            status, back, _ = struct.unpack(">HIH", m.mem_read(sp, 8))
            m.reg_write(m68k.UC_M68K_REG_A7, sp + 8)
            m.reg_write(m68k.UC_M68K_REG_SR, status)
            m.reg_write(m68k.UC_M68K_REG_PC, back)
        elif not self.problem and self.vectors() == 0:
            # It has no exception table of its own yet. The ECU's own software stops the processor then, for good.
            self.end("watchdog")
        else:
            self.problem = self.problem or Broken(f"the processor stopped at {at:06X}: {error}")

    def end(self, why: str) -> None:
        """The ECU restarts, or its power is gone."""
        self.over = why
        self.m.emu_stop()
        replies = list(self.ecu.outbox)
        self.ecu._boot()
        self.ecu.outbox.extend(replies)

    def answered(self, message: bytes) -> None:
        self.ecu.outbox.append(message)
        if self.early:
            self.until = self.now

    def _stop_with(self, problem: Broken) -> int:
        """Unicorn does not hand on what is raised in a callback, so _run() raises it."""
        self.problem = self.problem or problem
        self.m.emu_stop()
        return 0

    def _reads(self, handler):
        def guarded(_m, offset, size, user):
            try:
                return handler(offset, size, user)
            except Broken as e:
                return self._stop_with(e)
        return guarded

    def _writes(self, handler):
        def guarded(_m, offset, size, value, _user):
            try:
                handler(offset, size, value)
            except Broken as e:
                self._stop_with(e)
        return guarded

    def _block(self, _m, _addr, size, _) -> None:
        self.now += (size >> 1) * PER_WORD
        if self.window == WINDOW_OPEN and self.now - self.window_since > 50 * US:
            self._stop_with(Broken("the flash still takes writes, long after the command"))
        if self.now >= self.until:
            self.m.emu_stop()
        elif self.now - min(self.fed.values()) > self.patience and not self.over:
            self.end("watchdog")

    def _aligned(self, _m, _access, addr, size, _value, _) -> None:
        if size > 1 and addr & 1:                           # a 68020, which this is, would not mind
            self._stop_with(Broken(f"{size} bytes at the odd address {addr:06X}"))

    # ---- registers --------------------------------------------------------------------------
    def _io_read(self, offset: int, size: int, waiting: bool) -> int:
        addr = IO + offset
        if addr == 0xFFC006 and size == 1:
            self.now += OUTSIDE
            return self.cop
        if addr == sim.DLC_STATUS and size == 1:
            self._skip(waiting)
            return self.dlc.status()
        if addr == sim.DLC_RX and size == 1:
            return self.dlc.receive()
        if addr == 0xFFF600 and size == 2:
            return self.dlc.config
        raise Broken(f"read {size} bytes at {addr:06X}, which is nothing it should need")

    def _skip(self, waiting: bool) -> None:
        """Nothing will happen for a while, and the program is only looking for it. Go there at once. But if a message has
        no end, the program has to have the time to notice that."""
        self.dlc.advance()
        self.idle = self.idle + 1 if waiting and not self.dlc.rx else 0
        if waiting and not self.waits:
            self.waits = self.now
        if self.dlc.rx or not (waiting or len(self.dlc.out) >= self.dlc.SENDS and not self.dlc.blocked):
            return
        then = self.dlc.next_event() or float("inf")
        if waiting and self.dlc.unended and self.idle < 450 and then > self.now + 4 * MS:
            return
        then = min(self.until, then)
        if then > self.now:
            self.now = then
            self.fed = dict.fromkeys(self.fed, then)
            self.dlc.advance()
        if self.now >= self.until:
            self.m.emu_stop()

    def _io_write(self, offset: int, size: int, value: int) -> None:
        addr = IO + offset
        if addr == 0xFFC006 and size == 1:                  # up, and down again
            self.now += OUTSIDE
            if self.cop & 0x80 and not value & 0x80:
                self._feed("second")
            self.cop = value
        elif (addr, size) in ((0xFFFA26, 2), (0xFFFA27, 1)):        # 4.2.10 of the MC68332 manual: 55, then AA
            if value & 0xFF == 0xAA and self.half_fed:
                self._feed("first")
            self.half_fed = value & 0xFF == 0x55
        elif addr == 0xFFFA4E and size == 2 and value in (WINDOW_OPEN, WINDOW_SHUT):
            self.window, self.window_since = value, self.now
        elif addr == 0xFFFA4A and size == 2 and value == READS_FLASH:
            pass
        elif addr in (sim.DLC_CMD, sim.DLC_TX):
            self.dlc.write(addr, size, value)
        elif addr == 0xFFF600 and size == 2 and value & ~0x0800 == 0x0085:
            self.dlc.config = value
        else:
            raise Broken(f"wrote {value:X} to {addr:06X}, which is nothing it should touch")

    def _feed(self, which: str) -> None:
        self.hungriest = max(self.hungriest, self.now - self.fed[which])
        self.fed[which] = self.now

    # ---- for tests ----------------------------------------------------------------------------
    def exception(self, vector: int) -> None:
        """The processor takes this exception now, wherever the program is."""
        m, sp = self.m, self.m.reg_read(m68k.UC_M68K_REG_A7) - 8
        m.mem_write(sp, struct.pack(">HIH", m.reg_read(m68k.UC_M68K_REG_SR), self.pc, vector * 4))
        m.reg_write(m68k.UC_M68K_REG_A7, sp)
        self.pc = int.from_bytes(m.mem_read(self.vectors() + vector * 4, 4), "big")

    def vectors(self) -> int:
        """Where the program put its exception table: movec %vbr,%d0, on a copy of the processor's state."""
        before, spare = self.m.context_save(), RAM + 0x3FF0
        self.m.mem_write(spare, bytes.fromhex("4e7a08014e71"))
        now, until, self.until = self.now, self.until, float("inf")
        self.m.emu_start(spare, spare + 4)
        found = self.m.reg_read(m68k.UC_M68K_REG_D0)
        self.m.context_restore(before)
        self.now, self.until = now, until
        return found


def read(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


@contextlib.contextmanager
def plugged_in(flash: bytes, **options):
    """sim.plugged_in(), but the uploaded program runs on this ECU."""
    with mock.patch.object(sim, "Kernel", lambda ecu, entry: Kernel(ecu, entry, **options)), sim.plugged_in(flash) as ecu:
        yield ecu


class Bench:
    """An ECU that runs the program already, and somebody who sends it messages."""

    def __init__(self, flash: bytes, program: bytes | None = None, kernel=Kernel, **options):
        self.ecu = ecu = sim.Ecu(flash)
        self.before = bytes(flash)
        for at, code in ((0xFF9000, program or read(PROGRAM)), (0xFFB500, read(LOADER))):
            ecu.ram[at - RAM:at - RAM + len(code)] = code
        ecu.baud = 41600 if options.get("fast", True) else 10400
        self.kernel = kernel(ecu, 0xFFB500, **options)
        if not getattr(self.kernel, "over", None):
            ecu.kernel = self.kernel
        ecu.bricked = False                 # it runs the program already, so its calibration does not matter

    def send(self, message, ms: int = 400) -> list[bytes]:
        """Send a message, wait that long at most for something to come back, and return all of it."""
        message = bytes.fromhex(message) if isinstance(message, str) else bytes(message)
        self.ecu.outbox.clear()
        self.ecu.receive(message, self.ecu.baud)
        if not self.ecu.outbox:
            self.ecu.run(ms)
        got = list(self.ecu.outbox)
        self.ecu.outbox.clear()
        return got

    def ask(self, message, ms: int = 400) -> str:
        """The one answer to a message, in hex and without its header."""
        got = self.send(message, ms)
        if len(got) != 1:
            raise AssertionError(f"{len(got)} answers: {[m.hex(' ') for m in got]}")
        assert got[0][1:3] == b"\xF0\x10" and got[0][0] in (0x6C, 0x6D), got[0].hex(" ")
        return got[0][3:].hex(" ")

    @property
    def flash(self) -> bytes:
        return bytes(self.ecu.flash)


def block(addr: int, data: bytes, kind: int = 0, *, size: int | None = None, off: int = 0) -> bytes:
    """A Mode 36 message. `size` and `off` make it a wrong one."""
    body = bytes([kind]) + (len(data) if size is None else size).to_bytes(2, "big") + addr.to_bytes(3, "big") + data
    return b"\x6D\x10\xF0\x36" + body + (sum(body) + off & 0xFFFF).to_bytes(2, "big")
