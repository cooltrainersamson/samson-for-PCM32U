"""pcm_tuner.live — a session with the ECU over the cable: identify, read, flash, recover.

The steps and messages are those that wrote a car from the command line in July 2026. These things are different
on purpose:

  * The flash program remembers its last CRC by address and length, and forgets it only after an erase or
    a copy, not after a write. So the first check after programming would get the blank check's result
    back (0xD8683A58 is the CRC of 32 KB of FF). Asking for another range first fixes that.
  * The ECU is only told to restart when its calibration is known to be whole. One that boots on a
    half-written calibration goes silent and needs a bench programmer.
  * Every block read is checked for address, length and checksum. A late reply could otherwise shift
    everything after it by one block without a word.
  * If messages stop getting through, the cable is started afresh. A flash program that is still running,
    also one from a session that was cut off, is picked up again.

There are three kinds of cables. The TOPDON X3 does everything. An OBDLink only has the normal bus speed: Samson reads
over it, with its own flash program, and never flashes. An ELM327 can't even load that program, because its messages are
too short. What is left then is what the ECU's own software does by itself: it says who it is, and it hands out its
calibration, four bytes at a time (read_slowly). The same goes for any cable if there is no flash program: see
../flash-program.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import io
import os
import re
import sys
import time

from . import layouts
from .image import (CAL, FLASH_SIZE, IDENTITY_AREAS, SA3, SA3_SIZE, SPARE, TOLD, Identity, Problem, cal_ok, cal_range,
                    crc32, identity, read_file, spare_is_free, sums_ok, told_identity, u16, with_sa3)

BLOCK = 0x400                       # flash is read in blocks of this, each in one piece or more: see _read_block
FLASH_CHIP = 0x00012258             # AM29F800BB
UPPER, LOWER = 0x90000, 0x10000     # the same place, if only half of the flash were mapped
#: The flash program that wrote a car in July 2026. It may not be passed on, so hardly any copy of Samson has it.
CAR_PROGRAM = "flash-program/pcm32u_write_kernel.bin"
#: Samson's own. Every copy has it, but so far only simulated ECUs have run it.
OWN_PROGRAM = "flash-program/samson_flash.bin"
#: What starts either of them. It wrote a car too.
LOADER = "flash-program/stage1.bin"
#: No other versions than these are ever loaded.
PROVEN = {
    CAR_PROGRAM: "b5a2470b92570d25ac087e8ab9d96425686e28a071a28b3cbfb1fb53006d87c7",
    OWN_PROGRAM: "fb4210a5640ca3c22c908c5c03cc9b0d220e0b9cc335baab39c82815041f9e76",
    LOADER: "a05c469d7018cf74f804409539d2428a60f919a04a406d1d2e71ee3622af19f7",
}
#: The one that is used. Until a real ECU has run Samson's own, somebody has to turn that on: with the button in the app,
#: see allow_own_program(), or with SAMSON_OWN_PROGRAM=1, which takes it even where the other one is there.
PROGRAM = OWN_PROGRAM if os.environ.get("SAMSON_OWN_PROGRAM") == "1" else CAR_PROGRAM

_QUIET, _NORMAL, _TESTER = (bytes.fromhex(h) for h in ("6cfef02800", "6cfef020", "8cfef03f"))
_SEED, _KEY = bytes.fromhex("6c10f02701"), bytes.fromhex("6c10f02702")
_FAST, _FAST_NOW = bytes.fromhex("6cfef0a0"), bytes.fromhex("6cfef0a1")

#: What a slow read had when it was cut off: whose it is, its image, and the blocks that are in it. The next one goes on
#: from there. Kept until the app closes.
_cut_off: tuple[Identity, bytearray, set[int]] | None = None

KEEP_POWER = ("Leave the key on and the battery connected. Check both ends of the cable, then choose "
              "Finish the write")


class Cancelled(Problem):
    """The user stopped it."""

    def __init__(self):
        super().__init__("stopped")


class Interrupted(Problem):
    """The ECU's calibration is not whole. It must keep running the flash program until it is."""


class NoCable(Problem):
    """There is no cable, or none that works."""


class TurnedOff(Problem):
    """Samson can do it, as soon as somebody turns flashing on."""

    def __init__(self):
        super().__init__("reading a whole ECU and writing to one are turned off",
                         why="they take a small program that runs inside the ECU. Samson has one, but no real ECU has run it yet",
                         fix="turn flashing on, or read the calibration, tune that, and build the file to write with another tool")


def unfinished() -> Interrupted:
    return Interrupted("the write is not finished", why="the ECU's calibration may be incomplete, and it can't start "
                       "on an incomplete one. It is still running the flash program, so this can be fixed", fix=KEEP_POWER)


def _path(name: str) -> str:
    return os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), name)


def allow_own_program(yes: bool) -> None:
    """Somebody turned flashing on, or off again. If the program that has written a car is there, it stays that one."""
    global PROGRAM
    if not yes:
        PROGRAM = CAR_PROGRAM
    elif not os.path.exists(_path(CAR_PROGRAM)):
        PROGRAM = OWN_PROGRAM


def _proven(name: str) -> bytes:
    path = _path(name)
    if not os.path.exists(path):
        raise TurnedOff() if name == CAR_PROGRAM else Problem(f"a part of Samson is missing: {os.path.basename(name)}",
                                                              fix="install Samson again; nothing was sent to the ECU")
    data = read_file(path)
    if hashlib.sha256(data).hexdigest() != PROVEN[name]:
        raise Problem(f"{os.path.basename(name)} is not the version that was proven "
                      + ("in the simulator" if name == OWN_PROGRAM else "on the car"),
                      fix="restore the original file; nothing was sent to the ECU")
    return data


def reading_problem(cable) -> Problem | None:
    """Why this copy of Samson can't read a whole ECU over this cable, or None. That takes the flash program. The
    calibration alone can be read over any of them."""
    if not cable.loads:
        return Problem(f"the {cable.name} can't read a whole ECU",
                       why="for that, Samson loads a small program into it, which takes longer messages than an ELM327 can send",
                       fix="read its calibration instead: that has everything a tune changes. For the whole ECU, use a TOPDON X3"
                           + (" or an OBDLink SX, EX, LX or MX+" if PROGRAM == OWN_PROGRAM else ""))
    if missing := flash_program_problem():
        return missing
    if not cable.fast and PROGRAM != OWN_PROGRAM:
        return Problem(f"this copy of Samson can't read a whole ECU over the {cable.name}",
                       why="the adapter only has the normal bus speed, and the flash program in this copy has only ever run at high speed",
                       fix="read its calibration instead: that has everything a tune changes. For the whole ECU, use a TOPDON X3, or "
                           "Samson's own flash program, which is still on trial. engine/flash-program on Samson's GitHub page says "
                           "how to use it")
    return None


def writing_problem(cable) -> Problem | None:
    """The same for flashing. Samson only does that at the high bus speed."""
    if not cable.fast:
        return Problem(f"Samson does not flash over the {cable.name}",
                       why="flashing needs the high bus speed, and this adapter only has the normal one",
                       fix="use a TOPDON X3. If an earlier write was cut off, leave the key on and the battery connected until then")
    return reading_problem(cable)


class Session:
    """One connection. `say` takes phase/progress/narrate/wire/warning events (bridge.Emitter)."""

    reads_battery = True        # until a cable turns out not to answer that

    def __init__(self, say, cancelled=lambda: False, needs: str = "read", port: str | None = None, unfinished: bool = False):
        """`needs`: what it is for: "identity", "calibration", "read", "write", or to "finish" a write. The first two take
        nothing but the ECU's own software, and the last one nothing but the flash program that this ECU is still running.
        `port`: which cable, if not any. `unfinished`: a write was cut off before, and without power this ECU is lost."""
        self.say, self.cancelled = say, cancelled
        self.needs, self.port, self.unfinished = needs, port, unfinished
        self.t = None
        self.piece = BLOCK                   # bytes that get through in one answer
        self.at_high_speed = False
        self.told = False                    # `identity` is what the ECU's own software told, not what is in its flash
        self.hush = False                    # leave requests for memory and their answers out of the log
        self.heard = float("-inf")           # when read_slowly() last told the ECU that somebody is here
        self.battery: float | None = None    # volts at the OBD plug, if the cable can tell
        self.identity: Identity | None = None
        self.resumed = False                 # the kernel was still running from an earlier session
        self.staged: bytes | None = None     # verified in the spare sector
        self.whole = False                   # proof that its calibration is complete, so it may restart
        self.img = bytearray(b"\xFF" * FLASH_SIZE)
        self._have: set[int] = set()         # blocks of `img` that were read from the ECU

    def __enter__(self) -> "Session":
        self.open()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    # ---- connecting -------------------------------------------------------------------------
    def open(self) -> None:
        try:
            self._connect()
        except BaseException:
            self.close()
            raise

    def _connect(self) -> None:
        say = self.say
        say.phase("connect", "running", "Opening the cable")
        just_ask, finish = self.needs in ("identity", "calibration"), self.needs == "finish"
        if not just_ask and not finish and (missing := flash_program_problem()):
            raise missing
        self._open_cable()
        cant = writing_problem(self.t) if finish or self.needs == "write" else reading_problem(self.t)
        if cant and not just_ask and not (finish and self.t.fast):
            raise cant                       # before the ECU is asked anything
        if not cant and PROGRAM == OWN_PROGRAM and self.needs != "calibration":
            say.narrate("connect", "This uses Samson's own flash program, which is still on trial.")
        say.phase("connect", "running", "Asking the ECU to go quiet")
        if not self._goes_quiet():
            # No answer from its own software. It may still be running the kernel.
            if self._kernel_is_running():
                self.resumed = True
                say.narrate("connect", "The ECU is still in programming mode from an earlier session.")
            else:
                self.t.close()               # changing speed twice confuses the cable; start it afresh
                self._open_cable()
                if not self._goes_quiet():
                    raise self._silent()
        say.phase("connect", "ok", "Connected" + (f", battery {self.battery:.1f} V" if self.battery else ""))
        if (cant or self.needs == "calibration") and not self.resumed:
            self._ask_who_it_is()
            return
        if not self.resumed:
            self._unlock()
            if self.t.fast:
                self._go_fast()
            self._load(_proven(PROGRAM), _proven(LOADER))
        self._check_kernel()
        say.phase("identify", "running", "Reading the ECU's identity")
        for lo, hi in IDENTITY_AREAS:
            self.read(lo, hi)
        self.identity = identity(bytes(self.img))
        if self.resumed:
            self._assess()
        say.phase("identify", "ok", self.identity.name)

    def _silent(self) -> Problem:
        """The ECU does not answer. If it may have half a calibration, nobody must be told to take its power away."""
        says = "the ECU does not answer"
        if self.unfinished and self.t.fast:
            return Problem(says, why="a cable end may be loose. If the ECU was without power since the write was cut off, it can't start "
                                     "any more, and its chip has to be written on the bench", fix=KEEP_POWER)
        if self.unfinished:
            return Problem(says, why=f"it waits at the high bus speed for a write to be finished, and the {self.t.name} can't hear it there",
                           fix="leave the key on and the battery connected. Plug in the TOPDON X3, then choose Finish the write")
        why = "the key may be off, a cable end may be loose, or it may be stuck in an earlier session"
        if not self.t.loads:
            why += ". Some copies of the ELM327 also say they can do this bus, J1850 VPW, and can't"
        return Problem(says, why=why, fix="turn the key on with the engine off and check both ends of the cable. If it still does not "
                       "answer, and no write was cut off, disconnect the battery and any charger for a minute, reconnect them, turn "
                       "the key on and try again" + ("" if self.t.fast else ". After a write that was cut off, leave the battery "
                                                     "connected: only a TOPDON X3 can finish it"))

    def _ask_who_it_is(self) -> None:
        """From the ECU's own software (Mode 3C). It takes nothing but short messages, and nothing is loaded."""
        self.say.phase("identify", "running", "Asking the ECU who it is")
        told = {}
        for what, (_, size) in TOLD.items():
            self._check_cancel()
            question = bytes([0x6C, 0x10, 0xF0, 0x3C, what])
            r = self.t.req(question) or self.t.req(question)
            if r and r[:2] == bytes([0x7C, what]) and len(r) > 2 + size:         # its last byte is the check byte
                told[what] = r[2:-1]
        if not told and self.needs == "identity":
            raise Problem("the ECU did not say who it is", why="it may not be a PCM-32U with Isuzu software",
                          fix="turn the key off and on, then try again")
        self.identity, self.told = told_identity(told), True
        self.say.phase("identify", "ok" if told else "warn", self.identity.name if told else "The ECU did not say who it is")

    def _open_cable(self) -> None:
        try:
            import usb.core
            from . import transport
            import tech2_flash_kernel
        except ImportError as e:
            raise Problem(f"the cable driver is not installed: {e}",
                          fix="start the app with a Python that has pyusb and pyserial "
                              "(PCM_TUNER_PYTHON), or use the packaged app")
        self.K = tech2_flash_kernel
        try:
            self.t = t = transport.open_cable(self.port)
        except usb.core.USBError as e:
            raise NoCable("the cable could not be opened", why=str(e),
                          fix="allow it to everybody on this computer: README.md in Samson's source code has the line for it"
                          if _linux_forbids(e) else "close any other program that uses it, unplug it, wait a minute and plug "
                              "it back in")
        except usb.core.NoBackendError:
            raise NoCable("the USB library is missing", fix="install libusb: brew install libusb on a Mac, or python -m pip install "
                          "libusb-package on any system")
        except NotImplementedError:          # what pyusb makes of "this driver does not let me", on Windows
            raise NoCable("this computer does not let Samson use the TOPDON X3", why="Windows has another driver for it than "
                          "Samson can work with. So far Samson has only been used with an X3 on a Mac",
                          fix="use a Mac, or an OBDLink or ELM327 adapter to read the calibration")
        except RuntimeError as e:
            raise NoCable("no cable found", why=str(e) if self.port else "there is no TOPDON X3, and nothing on a serial port "
                          "that is surely an OBD adapter", fix="plug the cable into this computer. If it is an OBD adapter and "
                          "already plugged in, test the cable in Connect and choose its port there")
        except OSError as e:                 # a serial port's name often has the adapter's serial number in it
            raise NoCable("the OBD adapter does not work", why=re.sub(r"\d{6,}", "…", str(e)),
                          fix="add yourself to the group that may use it: sudo usermod -a -G dialout $USER (on Arch Linux the "
                          "group is uucp). Then restart the computer" if _linux_forbids(e) else
                          "close any other program that uses it, unplug it, plug it back in and try again")
        self.port, self.piece = t.port, min(self.piece, t.piece)        # from here on it has to be this one
        raw = t._raw

        def log_remarks():
            while t.remarks:
                self.say.wire("info", t.remarks.pop(0))

        def hushed(m):
            return self.hush and m[3:4] in (b"\x23", b"\x63")

        def logged(frame, to=1000):
            """Everything on the wire goes through here, so this is where it is written down."""
            if t.dev.dev is None:
                return None                 # closed after it could not be opened again
            sent = frame[72:72 + int.from_bytes(frame[64:68], "little")] if frame[32] == 0x05 else b""
            if sent and sent != _TESTER and not hushed(sent):
                self.say.wire("tx", _shown(sent))
            try:
                rx = raw(frame, to)
            except usb.core.USBError:
                return None                 # unplugged, or a broken reply: the caller sees no answer
            log_remarks()
            if rx and frame[32] == 0x04:
                for m in t.ch.parse_read_reply(rx)["messages"]:
                    if not hushed(m):
                        self.say.wire("rx", _shown(m))
            return rx

        t._raw = logged
        log_remarks()
        self._read_battery()

    def _read_battery(self) -> None:
        if not Session.reads_battery:
            return
        try:
            mv = int.from_bytes(self.t.sess.keepalive_ping()[:4], "little")     # J2534 READ_VBATT
            self.battery = mv / 1000 if 6000 <= mv <= 18000 else None
        except Exception:
            # Its answer may still come and be taken for the next one. Start the cable afresh, without this.
            Session.reads_battery = False
            self.t.close()
            self._open_cable()

    def _reconnect(self) -> bool:
        """Messages stopped getting through. Start the cable afresh and look for the running kernel."""
        self.t.close()
        try:
            self._open_cable()
        except Problem:
            return False
        return self._kernel_is_running(self.at_high_speed)

    def _goes_quiet(self) -> bool:
        """Mode 28: stop normal bus traffic. Only the factory software answers it, so an answer also
        proves that the ECU started up on the calibration it has."""
        r = self.t.req(_QUIET, tries=3)
        self.whole = bool(r and r[0] == 0x68)
        return self.whole

    def _kernel_is_running(self, fast: bool | None = None) -> bool:
        """`fast`: at which speed. If that is not known, both are tried."""
        # Only ask. A "return to normal" here would restart an ECU that may be half-written.
        if not fast and self._alive():       # loaded over an adapter that has no other speed
            self.at_high_speed = False
            return True
        if fast is not False and self.t.fast:
            self.t._raw(self.t.ch.build_data_rate_switch(41600))
            time.sleep(0.2)
            if any(self._alive() for _ in range(3)):
                self.at_high_speed = True
                return True
        return False

    def _alive(self) -> bool:
        r = self.t.req(self.K.k_mode3d(0x00), to=300, tries=4)
        return bool(r and r[:2] == b"\x7D\x00")

    def _unlock(self) -> None:
        t, say = self.t, self.say
        say.phase("unlock", "running", "Unlocking")
        t.tp()
        not_now = Problem("the ECU is refusing security requests for now", why="it does that after wrong keys",
                          fix="leave the key on, wait a minute and try again")
        s = t.req(_SEED)
        if s and len(s) == 4 and s[:3] == b"\x67\x01\x37":         # instead of the two bytes of a seed. The last is the check byte
            raise not_now
        if not (s and s[0] == 0x67 and len(s) == 5):
            raise Problem("the ECU did not answer the security request", fix="turn the key off and on, then try again")
        import seedkey                       # one of the driver's modules
        u = t.req(_KEY + seedkey.key_for_seed_algo31(u16(s, 2)).to_bytes(2, "big"))
        verdict = u[2] if u and u[:2] == b"\x67\x02" else None      # 34: accepted, 35: wrong, 36: wrong again, 37: not now
        if verdict == 0x37:
            raise not_now
        if verdict != 0x34:
            wrong = verdict in (0x35, 0x36)
            raise Problem("the ECU did not accept the key", why="it has another one than an ECU gets from its maker. Somebody may have "
                          "changed it, to keep others from flashing it" if wrong else "it may not be a PCM-32U with Isuzu software",
                          fix="read its calibration instead. That needs no key, and has everything a tune changes" if wrong else
                              "wait at least ten seconds before trying again, so it does not lock out")
        t.tp()
        with contextlib.redirect_stdout(io.StringIO()):      # it prints the VIN, if it can read it
            self.K.read_identity(t)          # also proves it is a PCM-32U that answers, before going on
        t.tp()
        say.phase("unlock", "ok", "Unlocked")

    def _go_fast(self) -> None:
        t = self.t
        t.tp()
        a0 = t.req(_FAST)
        if not (a0 and a0[0] == 0xE0):       # the only go-ahead there is for the speed change
            raise Problem("the ECU is not ready for high speed", why="it refuses while the engine is running",
                          fix="engine off, key off for ten seconds, key on, then try again")
        t.tp()
        t._raw(t.ch.build_write_msgs(_FAST_NOW), to=200)
        t._raw(t.ch.build_data_rate_switch(41600))
        time.sleep(0.6)
        t.tp()
        self.at_high_speed = True

    def _load(self, kernel: bytes, stub: bytes) -> None:
        """Put the flash program in the ECU's RAM and start it. Nothing in flash changes."""
        t, K = self.t, self.K
        assert len(kernel) <= K.KSIZE and K.STAGE_ADDR + K.KSIZE <= K.STAGE1_ADDR     # the loader copies KSIZE bytes
        self.say.phase("init", "running", "Loading the flash program into RAM")
        K.raw_reply(t, K.build_request_download(K.CAL_SCRATCH, 0x1000))
        time.sleep(0.2)
        refused = Problem("the ECU would not take the flash program", fix="key off for ten seconds, key on, then try again")
        if not K.wrote_ok(K.raw_reply(t, K.build_transfer_data(K.STAGE_ADDR, b"\x00\x00"))):
            raise refused
        for base, data in ((K.STAGE_ADDR, kernel), (K.STAGE1_ADDR, stub)):
            for off in range(0, len(data), K.CHUNK):
                self._check_cancel()
                if not K.put_chunk(t, base + off, data[off:off + K.CHUNK]):
                    raise refused
                self.say.progress("init", (base != K.STAGE_ADDR) * len(kernel) + off + K.CHUNK, len(kernel) + len(stub))
        t._raw(t.ch.build_write_msgs(K.build_transfer_data(K.STAGE1_ADDR, stub[:K.CHUNK], tt=0x80, safe=False)), to=200)
        time.sleep(0.4)

    def _check_kernel(self) -> None:
        t, K = self.t, self.K
        self.chip, runs = None, t.req(K.k_mode3d(0x00)) is not None
        if runs and t.fast:
            # The kernel will not erase or program before it was asked for the chip. Over a cable that must not flash
            # it never is, so then the ECU itself would refuse as well.
            fid = t.req(K.k_mode3d(0x01))
            self.chip = int.from_bytes(fid[2:6], "big") if fid and fid[:2] == b"\x7D\x01" and len(fid) >= 6 else None
            runs = self.chip is not None
        if not runs and self.resumed:
            raise Problem("the ECU stopped answering", why="it is still running the flash program of an earlier session"
                          + (", so its calibration may be incomplete" if self.at_high_speed else ""),
                          fix=KEEP_POWER if self.at_high_speed else "leave the key on, check both ends of the cable and try again")
        if not runs:
            raise Problem("the flash program did not start", why="nothing in flash was changed",
                          fix="disconnect the battery and any charger for a minute, reconnect them, turn the "
                              "key on and try again")
        if t.fast:
            K.k_req(t, K.build_transfer_data(SA3[0], b"\xBF\xFF", tt=0x44, safe=False))     # write test, writes nothing
        self.say.phase("init", "ok", "The flash program is running")

    def probe(self) -> tuple:
        """Which cable this is, and how it reaches this ECU. Loads nothing and changes nothing."""
        self.say.phase("connect", "running", "Opening the cable")
        try:
            self._open_cable()
            cable = self.t
            self.say.phase("connect", "running", "Asking the ECU to answer")
            normal = self._goes_quiet()
            fast = False
            if normal and cable.fast:
                self._unlock()
                self.say.phase("connect", "running", "Trying high speed")
                self._go_fast()
                from .transport import read_mem
                fast = read_mem(cable, 0xFF9046) is not None
            elif not normal and self._kernel_is_running():
                normal, fast = True, self.at_high_speed
                self.say.narrate("connect", "The ECU is still in programming mode from an earlier session.")
        finally:
            self.close()
        tier = "VPW_4X" if fast else "VPW_1X" if normal else "NONE"
        self.say.phase("connect", "ok" if fast or normal and not cable.fast else "warn", {
            "VPW_4X": "The cable, the ECU and high speed all work",
            "VPW_1X": "The ECU answers, but not at high speed" if cable.fast else "The adapter and the ECU work, at the normal bus speed",
            "NONE": "The cable works, but the ECU does not answer"}[tier])
        return cable, {"tier": tier, "battery": self.battery}

    # ---- reading ----------------------------------------------------------------------------
    def read(self, lo: int, hi: int, phase: str | None = None) -> bytes:
        """Flash [lo, hi). Blocks already read in this session are not read again."""
        todo = [a for a in range(lo // BLOCK * BLOCK, hi, BLOCK) if a not in self._have]
        began = time.time()
        for done, a in enumerate(todo, 1):
            self._check_cancel()
            self.img[a:a + BLOCK] = self._read_block(a)
            self._have.add(a)
            if phase:
                left = (time.time() - began) / done * (len(todo) - done)
                self.say.progress(phase, done, len(todo), f"{done:,} of {len(todo):,} KB" + (
                    f", about {left / 60:.0f} min left" if left >= 90 else f", about {left:.0f} s left" if left >= 5 else ""))
        return bytes(self.img[lo:hi])

    def _read_block(self, addr: int) -> bytes:
        """In pieces, if the cable's answers can't be that long."""
        data = b""
        while len(data) < BLOCK:
            data += self._read_piece(addr + len(data))
        return data

    def _read_piece(self, addr: int) -> bytes:
        for attempt in range(8):
            if attempt == 4 and not self._reconnect():
                break
            n = self.piece
            header = bytes([0x36, 0x01]) + n.to_bytes(2, "big") + addr.to_bytes(3, "big")
            data, r = self.K.k_read35(self.t, addr, n)
            if data is not None and r[3:10] == header and sum(r[4:10 + n]) & 0xFFFF == u16(r, 10 + n):
                return data
            if attempt % 2 and not self.t.fast and n > 64:
                self.piece = n // 2          # nobody knows how long an answer each of these adapters passes on
            # Nothing, damaged, or the answer to an earlier question: clear the line and ask again.
            self._clear_the_line()
            self.t.tp()
        raise Problem("the ECU stopped answering", why=f"no good reply for the block at 0x{addr:06X}",
                      fix="check both ends of the cable and that the key is still on, then try again")

    def _clear_the_line(self) -> None:
        for _ in range(8):
            rx = self.t._raw(self.t.ch.build_read_msgs(8, 100), to=250)
            if not rx or not self.t.ch.parse_read_reply(rx)["messages"]:
                break

    def read_all(self) -> bytes:
        self.say.phase("dump", "running", "Reading the whole ECU")
        img = self.read(0, FLASH_SIZE, "dump")
        self.say.phase("dump", "ok", "Read all 1,024 KB")
        return img

    def read_slowly(self) -> bytes:
        """The calibration, as an image in which everything else is blank. The ECU's own software hands it out (Mode 23):
        it needs no key for that, nothing is loaded into it, and the messages are short, so any cable can do this. But it
        takes a question for every four bytes, about 17,000. Other flash it does not hand out: see tests/test_ecu_code.py.

        Behind the calibration the flash is blank. If Samson knows this software, it knows where that begins. If not, it is
        where a whole KB is blank and the checksum of what is before that comes out right."""
        global _cut_off
        say, known = self.say, layouts.named(self.identity)
        if not self.told:                    # a flash program is still running, and that is quicker
            say.phase("dump", "running", "Reading the calibration")
            self.read(*CAL, "dump")
            say.phase("dump", "ok", "Read the calibration")
            return self._only_calibration()
        if known is None:
            say.narrate("dump", "Samson has not seen this software version in a full read yet. It can read this calibration and "
                        "check it, but not show the tables in it.")
        if _cut_off and _cut_off[0] == self.identity and self.identity.serial:
            self.img, self._have = _cut_off[1:]
            say.narrate("dump", f"The last read was cut off after {len(self._have)} KB. This one goes on from there.")
        _cut_off = self.identity, self.img, self._have
        say.phase("dump", "running", "Reading the calibration")
        end = known.end if known else 0x19000                # where it is over in most of them
        before, began = len(self._have), time.time()
        for a in range(*CAL, BLOCK):
            if a not in self._have:
                size = max(end, a + 1) - CAL[0] + BLOCK - 1 >> 10
                self.img[a:a + BLOCK] = self._ask_for_block(a, size, before, began)
                self._have.add(a)
            blank = self.img[a:a + BLOCK].count(0xFF) == BLOCK
            if a + BLOCK >= known.end if known else a >= SA3[1] and blank and sums_ok(self._only_calibration()):
                break
        _cut_off = None
        say.phase("dump", "ok", "Read the calibration")
        return self._only_calibration()

    def _only_calibration(self) -> bytes:
        return b"\xFF" * CAL[0] + bytes(self.img[CAL[0]:CAL[1]]) + b"\xFF" * (FLASH_SIZE - CAL[1])

    def _ask_for_block(self, addr: int, size: int, before: int, began: float) -> bytes:
        """`size` KB will be read in all, `before` were there when that `began`."""
        data = b""
        for at in range(addr, addr + BLOCK, 4):
            self._check_cancel()
            if time.monotonic() - self.heard > 2:            # without this, the ECU goes back to normal after five seconds
                self.t.tp()
                self.heard = time.monotonic()
            data += self._ask_for(at)
            if at % 64 == 60:
                done = len(self._have) + len(data) / BLOCK
                left = (time.time() - began) / (done - before) * (size - done)
                self.say.progress("dump", int(done * BLOCK), size * BLOCK, f"{done:.0f} of {size} KB" + (
                    f", about {left / 60:.0f} min left" if left >= 90 else f", about {left:.0f} s left" if left >= 5 else ""))
                if not self.hush:
                    self.say.wire("info", "and so on. The rest of these is not written down")
                    self.hush = True
        return data

    def _ask_for(self, addr: int) -> bytes:
        """Four bytes of memory. The answer repeats the address, in some ECUs all of it and in others the last two bytes."""
        question = b"\x6C\x10\xF0\x23" + addr.to_bytes(3, "big") + b"\x01"
        no = None
        for attempt in range(8):
            if attempt == 4 and not self._answers_after_a_fresh_start():
                break
            r = self.t.req(question, to=180, tries=4, count=2)
            if r and r[0] == 0x63 and len(r) in (8, 9) and question[4:7].endswith(r[1:-5]):
                return r[-5:-1]
            refused = r and r[:2] == b"\x7F\x23"
            if refused and no == r[-2]:
                raise Problem("this ECU does not hand out its calibration", why=f"its own software refuses, with code {no:02X}. The "
                              "ECUs that Samson knows all do it", fix="please save the report and send it, so that Samson can learn "
                              "about this one. With flashing turned on, Samson may still be able to read it over a TOPDON X3 or an OBDLink")
            no = r[-2] if refused else None
            self.say.wire("info", f"no good answer for 0x{addr:06X}, asking again")
            self._clear_the_line()
        raise Problem("the ECU stopped answering", why=f"no good reply for 0x{addr:06X}. What was read so far is kept",
                      fix="check both ends of the cable and that the key is still on, then read the calibration again. As long as "
                          "Samson is open, it goes on where it stopped")

    def _answers_after_a_fresh_start(self) -> bool:
        """Messages stopped getting through while the ECU runs its own software."""
        self.t.close()
        try:
            self._open_cable()
        except Problem:
            return False
        answers = self._goes_quiet()
        self.whole = True                    # it ran on its calibration before, and nothing has touched that
        return answers

    def read_calibration(self, phase: str = "backup") -> tuple[int, int]:
        """Read everything the calibration checksum covers into `img`; returns that range."""
        for area in ((0x24000, 0x24800), (0x20000, 0x30000)):       # its list of checksum ranges
            self.read(*area)
            covered = cal_range(bytes(self.img))
            if covered:
                break
        else:
            raise Problem("this ECU's software is not one Samson knows", why="its list of checksum ranges was not found")
        lo, hi = min(covered[0], SA3[0]), max(covered[1], SA3[1])
        self.read(lo, hi, phase)
        return lo, hi

    # ---- writing ----------------------------------------------------------------------------
    def _may_write(self) -> None:
        """Samson only flashes at the high bus speed. An ECU that can't restart until a write is finished is the one
        exception: with a cable that has high speed, it is finished at whichever speed the ECU still answers."""
        if not self.t.fast:
            raise writing_problem(self.t)
        if self.whole and not self.at_high_speed:
            raise Problem("the ECU is still at the normal bus speed", why="its flash program was started that way, and Samson only "
                          "flashes at high speed. Nothing was changed", fix="Samson has now restarted the ECU, so just try again")

    def stage(self, sa3: bytes, dump: bytes | None) -> None:
        """Put a calibration in the spare sector and have the ECU verify it. The live one stays as it is.
        `dump` is a full image of this ECU, to know that the spare sector really is spare. Only finishing
        a write that already went through that sector can do without."""
        t, K, say = self.t, self.K, self.say
        self._may_write()
        assert len(sa3) == SA3_SIZE and SPARE[0] == K.SHADOW_BASE
        if self.chip != FLASH_CHIP:
            raise Problem(f"unexpected flash chip 0x{self.chip:08X}", why="only the AM29F800BB is supported")
        assert dump or not self.whole
        if dump and not spare_is_free(dump):
            raise Problem("this ECU's spare flash sector is in use", why="the new calibration has to be copied "
                          "through it. Nothing was changed")
        # If only half of the flash were mapped, erasing the spare sector would erase the ECU's code.
        same_code = not dump or self.read(UPPER, UPPER + BLOCK) == dump[UPPER:UPPER + BLOCK]
        if not same_code or not self._whole_flash_is_mapped():
            raise Problem("the ECU's flash does not read back like the dump", why="nothing was changed",
                          fix="read the ECU again and use the new dump")
        self.staged = None
        for _ in range(2):
            say.phase("stage", "running", "Clearing the spare sector")
            if not K.erase_shadow(t):
                continue
            say.phase("stage", "running", "Copying the calibration to the spare sector")
            for off in range(0, SA3_SIZE, BLOCK):
                self._check_cancel()
                if not K.stream_section(t, K.SHADOW_BASE + off, sa3[off:off + BLOCK]):
                    break
                say.progress("stage", off + BLOCK, SA3_SIZE)
            else:
                say.phase("stage", "running", "The ECU is checking the copy")
                if self._verified(K.SHADOW_BASE, sa3):
                    self.staged = sa3
                    say.phase("stage", "ok", f"Copy verified, CRC 0x{crc32(sa3):08X}")
                    return
        raise Problem("the copy in the spare sector did not verify", why="the live calibration was not touched",
                      fix="check both ends of the cable and try again")

    def commit(self) -> None:
        """Have the ECU copy the spare sector over the live calibration. The one step that can't be undone
        half-way, so from here until it verifies the ECU must not restart. Never cancelled."""
        K, say = self.K, self.say
        if self.staged is None:
            raise Problem("nothing is ready to write")
        say.phase("commit", "running", "Checking the copy once more")
        if not self._verified(K.SHADOW_BASE, self.staged):
            if not self.whole:
                raise unfinished()
            self.staged = None
            raise Problem("the copy in the spare sector no longer verifies", why="nothing was written",
                          fix="start the flash again")
        self._may_write()                    # here, because that may have had to start the cable afresh
        self.whole = False
        self._have -= set(range(*SA3, BLOCK))
        for attempt in range(1, 4):
            say.phase("commit", "running", "Writing the calibration. Don't touch the key or the cable")
            K.internal_copy(self.t, SA3[0], K.SHADOW_BASE, SA3_SIZE)
            say.phase("commit", "running", "The ECU is checking the calibration")
            if self._verified(SA3[0], self.staged):
                self.whole = True
                say.phase("commit", "ok", f"Calibration verified in the ECU, CRC 0x{crc32(self.staged):08X}")
                return
            if not self._alive():
                break                        # the ECU finishes the copy by itself, but nobody can tell
            if attempt < 3:
                say.warning("the calibration did not verify, copying it again", phase="commit")
        raise unfinished()

    def _verified(self, base: int, data: bytes) -> bool:
        """_on_chip, with a second try, and a fresh start of the cable if messages don't get through."""
        if not self._alive() and not self._reconnect():
            return False
        return self._on_chip(base, data) or self._on_chip(base, data)

    def _on_chip(self, base: int, data: bytes) -> bool:
        """Whether the ECU's own CRC of this sector is right. Another range first: see the module notes."""
        verify, t, other = self.K.verify_section, self.t, self.read(UPPER, UPPER + 4)
        return verify(t, UPPER, len(other), crc32(other)) and verify(t, base, len(data), crc32(data))

    def _whole_flash_is_mapped(self) -> bool:
        upper = self.read(UPPER, UPPER + BLOCK)
        return upper != self.read(LOWER, LOWER + BLOCK) and upper.count(0xFF) < BLOCK // 2

    def _assess(self) -> None:
        """The kernel was still running, so a write may have been cut off. Find out before anything
        restarts the ECU, and take over the staged copy if that is what it needs."""
        self.say.narrate("identify", "Checking its calibration before anything else.")
        self.read_calibration("identify")
        self.whole = cal_ok(bytes(self.img))
        if not self.whole and self._whole_flash_is_mapped():
            spare = self.read(SPARE[0], SPARE[0] + SA3_SIZE, "identify")
            self.staged = spare if cal_ok(with_sa3(bytes(self.img), spare)) else None

    # ---- leaving ----------------------------------------------------------------------------
    def close(self) -> None:
        """Hand the ECU back to its own software. Without proof that it can start, leave it as it is."""
        t, self.t = self.t, None
        if t is None:
            return
        if self.whole:
            self.K.revert_1x(t)
        t.close()

    def _check_cancel(self) -> None:
        if self.cancelled():
            raise Cancelled()


def _linux_forbids(e: OSError) -> bool:
    """Linux only lets an administrator use most cables, until it is told otherwise."""
    return sys.platform == "linux" and e.errno == errno.EACCES


def driver_problem() -> str | None:
    """What is missing to talk to a cable, or None. Loads and uses all of it, but opens no device."""
    try:
        from . import serial_adapter, transport  # noqa: F401
        import tech2_flash_kernel                # noqa: F401
        import topdon_x3_driver
        ch = transport.X3Channel()
        ch.build_connect(10400), ch.build_pass_filter(b"\x6C\xF1\x10"), ch.build_write_msgs(_QUIET), ch.build_read_msgs()
        topdon_x3_driver.build_frame(topdon_x3_driver.X3Session.CAPTURED_TAG_POOL[0], 1, 3)
        return None if transport.libusb() else "libusb is missing"
    except (ImportError, OSError, ValueError) as e:
        return str(e)


def flash_program_problem() -> Problem | None:
    """Why Samson can't load a flash program now, or None if it can."""
    try:
        for name in (PROGRAM, LOADER):
            _proven(name)
    except Problem as p:
        return p
    return None


def serial_ports() -> list[dict]:
    """The serial ports of this computer, for the user to say which one is the adapter. See serial_adapter.ports()."""
    try:
        from . import serial_adapter
    except ImportError:
        return []
    return serial_adapter.ports()


def restarted(say, port: str | None = None) -> bool:
    """After a session: whether the ECU came back up on its own software."""
    s = Session(say, port=port)
    try:
        s._open_cable()
        ok = any(s._goes_quiet() for _ in range(3))
        s.t._raw(s.t.ch.build_write_msgs(_NORMAL), to=200)
        return ok
    except Problem:
        return False
    finally:
        if s.t is not None:
            s.t.close()


def _shown(m: bytes) -> str:
    """A message for the log. Logs get shared, so the codes that unlock this ECU stay out of it, and so do its VIN
    and serial number: what is in its ID pages at 0x4000-0x7FFF, and what it answers to 3C 01 to 3C 07."""
    page = m[5:6] if len(m) == 12 else m[4:5]            # some ECUs echo two address bytes, some three
    if (m[3:5] in (b"\x27\x02", b"\x67\x01") or m[3:4] == b"\x63" and b"\x40" <= page < b"\x80"
            or m[3:4] == b"\x7C" and m[4:5] < b"\x08"):
        return f"{m[:5].hex(' ')} (left out)"
    return m.hex(" ") if len(m) <= 32 else f"{m[:16].hex(' ')} … {len(m)} bytes"
