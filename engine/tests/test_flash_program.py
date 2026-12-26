"""Tests of Samson's own flash program, ../flash-program/samson_flash.s: message by message, on the ECU of strict_ecu.py.

They need no dump of a real ECU and no other flash program, because the ECU is a made-up one. How the program copes with
the hardware, and whole sessions, are in test_flash_program_hardware.py; sessions with real dumps are in
test_live_own_program.py.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import random
import re
import subprocess
import sys
import unittest
from unittest import mock

from pcm_tuner import live
from pcm_tuner.image import crc32
from tests import made_up_ecu

READY = all(importlib.util.find_spec(m) for m in ("usb", "serial", "unicorn"))
if READY:
    from tests import strict_ecu
    from tests.strict_ecu import MS, US, Bench, block

ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDER = os.path.join(ENGINE, "flash-program")
SOURCE = os.path.join(FOLDER, "samson_flash.s")

CAL, SPARE, SIZE = 0x8000, 0xE0000, 0x8000
ECU = made_up_ecu.build()
OLD = ECU[CAL:CAL + SIZE]
NEW = bytes(b ^ 0x5A if i % 97 == 0 else b for i, b in enumerate(OLD))
STAGED = ECU[:SPARE] + NEW + ECU[SPARE + SIZE:]             # with the new calibration in the spare sector

WHO, CHIP, RESTART = "6c10f03d00", "6c10f03d01", "6cfef020"
ERASE_SPARE, ERASE_CAL, COPY = "6c10f03d050e0000", "6c10f03d05008000", "6c10f03d070080000e0000008000"
CHIP_ANSWER, STARTED = "7d 01 00 01 22 58", "7d 00 53 01 00 00 00"


def crc_of(addr: int, size: int) -> bytes:
    return bytes.fromhex("6c10f03d02") + size.to_bytes(3, "big") + addr.to_bytes(3, "big")


def read_from(addr: int, size: int, kind: int = 0) -> bytes:
    return bytes.fromhex("6c10f035") + bytes([kind]) + size.to_bytes(2, "big") + addr.to_bytes(3, "big")


def erase_at(addr: int) -> bytes:
    return bytes.fromhex("6c10f03d05") + addr.to_bytes(3, "big")


def constants(part: str) -> dict[str, int]:
    """The .equ lines of a part of the source, up to the next heading."""
    with open(SOURCE) as f:
        text = f.read().split("| ---- " + part)[1].split("\n| ----")[0].split("\n| ====")[0]
    return {name: int(value, 0) for name, value in re.findall(r"\.equ\s+(\w+),\s+(\w+)", text)}


def builder():
    """../flash-program/build.py"""
    spec = importlib.util.spec_from_file_location("flash_program_build", os.path.join(FOLDER, "build.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILD = builder()
try:
    ASSEMBLER = BUILD.tool("as")
except BUILD.CantBuild:
    ASSEMBLER = None


class OwnProgram:
    """Goes in front of a test case. Samson then uses its own flash program, also as a process of its own."""

    def setUp(self):
        for patch in (mock.patch.object(live, "PROGRAM", live.OWN_PROGRAM), mock.patch.dict(os.environ, SAMSON_OWN_PROGRAM="1")):
            patch.start()
            self.addCleanup(patch.stop)
        super().setUp()


class FlashingIsOff:
    """Goes in front of a test case. This copy of Samson only has its own flash program, as the ones that people download, and
    nobody has turned that on."""

    def setUp(self):
        for name in ("CAR_PROGRAM", "PROGRAM"):
            patch = mock.patch.object(live, name, "flash-program/not-there.bin")
            patch.start()
            self.addCleanup(patch.stop)
        super().setUp()


class TheFile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(FOLDER, "samson_flash.bin"), "rb") as f:
            cls.program = f.read()

    @unittest.skipUnless(ASSEMBLER, "needs GNU binutils for the 68000 family")
    def test_it_is_what_the_source_gives(self):
        self.assertEqual(BUILD.build(), self.program)

    def test_it_fits(self):
        self.assertEqual(crc32(self.program[:-4]).to_bytes(4, "big"), self.program[-4:], "it ends with its own CRC")
        self.assertLess(0x00FF8000 + len(self.program), constants("RAM")["VECTORS"])
        with open(os.path.join(FOLDER, "stage1.s")) as f:
            copied = int(re.search(r"\.equ\s+KSIZE, (\d+)", f.read())[1])
        self.assertLessEqual(len(self.program), copied, "the loader would not copy all of it")

    def ask_live(self, **env) -> list[str]:
        code = "from pcm_tuner import live; p = live.flash_program_problem(); print(live.PROGRAM); print(live.PROVEN[live.PROGRAM]); print(p and p.message)"
        env = {k: v for k, v in os.environ.items() if k != "SAMSON_OWN_PROGRAM"} | env
        return subprocess.run([sys.executable, "-c", code], cwd=ENGINE, env=env, text=True, stdout=subprocess.PIPE, check=True).stdout.split("\n")

    def test_the_engine_starts_with_it_on_request_and_only_then(self):
        name, digest, problem, _ = self.ask_live(SAMSON_OWN_PROGRAM="1")
        self.assertEqual((name, digest, problem), ("flash-program/samson_flash.bin", hashlib.sha256(self.program).hexdigest(), "None"))
        for env in ({}, {"SAMSON_OWN_PROGRAM": ""}, {"SAMSON_OWN_PROGRAM": "0"}):
            self.assertEqual(self.ask_live(**env)[0], "flash-program/pcm32u_write_kernel.bin")

    def test_turning_flashing_on_takes_the_one_that_wrote_a_car_if_it_is_there(self):
        def after(there: str, now: str, yes: bool) -> str:
            with mock.patch.object(live, "CAR_PROGRAM", there), mock.patch.object(live, "PROGRAM", now):
                live.allow_own_program(yes)
                return live.PROGRAM
        gone, there = "flash-program/not-there.bin", live.LOADER        # any file that every copy has
        self.assertEqual(after(gone, gone, True), live.OWN_PROGRAM)
        self.assertEqual(after(gone, live.OWN_PROGRAM, False), gone)
        self.assertEqual(after(there, there, True), there)
        self.assertEqual(after(there, live.OWN_PROGRAM, True), live.OWN_PROGRAM, "SAMSON_OWN_PROGRAM=1 asked for it, so it stays")
        self.assertEqual(after(there, live.OWN_PROGRAM, False), there)


@unittest.skipUnless(READY, "needs pyusb, pyserial and unicorn")
class OnTheECU(unittest.TestCase):
    def fresh(self, flash: bytes = ECU, **options) -> Bench:
        """An ECU in which the program was just started."""
        return Bench(flash, **options)

    def ready(self, flash: bytes = ECU, **options) -> Bench:
        """The flash chip is known, so it may erase and program."""
        b = self.fresh(flash, **options)
        self.assertEqual(b.ask(CHIP), CHIP_ANSWER)
        return b

    def staged(self, flash: bytes = STAGED, **options) -> Bench:
        """Everything is done that has to be before the copy."""
        b = self.ready(flash, **options)
        self.assertEqual(b.ask(crc_of(SPARE, SIZE))[-11:], crc32(flash[SPARE:SPARE + SIZE]).to_bytes(4, "big").hex(" "))
        return b

    def assertUntouched(self, b: Bench, msg=None):
        self.assertEqual((b.ecu.erased, b.kernel.flash.programmed), ([], []), msg)
        self.assertEqual(b.flash, b.before, msg)

    def assertOnlyChanged(self, b: Bench, *ranges):
        """Whatever happened, the rest of the flash is as it was. The boot sector above all."""
        at = 0
        for lo, hi in [*sorted(ranges), (len(ECU), len(ECU))]:
            self.assertEqual(b.flash[at:lo], b.before[at:lo], f"0x{at:06X}-0x{lo:06X} changed")
            at = hi


class Answers(OnTheECU):
    def test_who_it_is(self):
        self.assertEqual(self.fresh().ask(WHO), STARTED)

    def test_the_chip(self):
        b = self.fresh()
        self.assertEqual(b.ask(CHIP), CHIP_ANSWER)
        self.assertEqual(b.ask(read_from(0, 4))[21:32], ECU[:4].hex(" "), "it can be read again")

    def test_reading(self):
        b, dice = self.fresh(), random.Random(3)
        places = [(0, 1024), (0xFFC00, 1024), (0xFFFFF, 1), (0x7FFF, 3), (0x8001, 1023)]
        places += [(dice.randrange(0xFFC00), dice.randrange(1, 1025)) for _ in range(15)]
        for addr, size in places:
            with self.subTest(f"{size} bytes from {addr:06X}"):
                [answer] = b.send(read_from(addr, size))
                body = b"\x01" + size.to_bytes(2, "big") + addr.to_bytes(3, "big") + ECU[addr:addr + size]
                self.assertEqual(answer, b"\x6D\xF0\x10\x36" + body + (sum(body) & 0xFFFF).to_bytes(2, "big"))
        self.assertEqual(b.ask(read_from(0xFF8000, 16))[21:-6], strict_ecu.read(strict_ecu.PROGRAM)[:16].hex(" "), "RAM")

    def test_the_crc(self):
        b, dice = self.fresh(), random.Random(4)
        for addr, size in [(0, 1), (CAL, SIZE), (0xFFFFF, 1), *((dice.randrange(0xC0000), dice.randrange(1, 0x10000)) for _ in range(6))]:
            want = crc_of(addr, size)[4:] + crc32(ECU[addr:addr + size]).to_bytes(4, "big")
            self.assertEqual(b.ask(crc_of(addr, size)), "7d " + want.hex(" "))

    def test_the_crc_of_a_long_range_takes_several_questions(self):
        b = self.fresh()
        size = 0x28001                                      # two and a half times what it does at once
        self.assertEqual([b.ask(crc_of(0x1000, size)) for _ in range(2)], ["7d ff"] * 2)
        self.assertEqual(b.ask(crc_of(0x1000, size))[-11:], crc32(ECU[0x1000:0x1000 + size]).to_bytes(4, "big").hex(" "))

    def test_a_crc_is_never_of_what_was_there_before(self):
        b = self.ready()
        blank = b.ask(crc_of(SPARE, 64))
        self.assertEqual(b.ask(block(SPARE, OLD[:64])), "76 00 73")
        self.assertNotEqual(b.ask(crc_of(SPARE, 64)), blank)
        b.ask(crc_of(0xD8000, 0x18000))                     # half done, and then the sector changes
        self.assertEqual(b.ask(block(SPARE + 64, OLD[64:128])), "76 00 73")
        self.assertEqual([b.ask(crc_of(0xD8000, 0x18000))[:5] for _ in range(2)], ["7d ff", "7d 02"])

    def test_erasing(self):
        full = ECU[:SPARE] + OLD + OLD + ECU[0xF0000:]
        for message, lo, hi in ((ERASE_SPARE, SPARE, 0xF0000), (ERASE_CAL, CAL, 0x10000)):
            with self.subTest(message):
                b = self.ready(full)
                self.assertEqual(b.ask(message, 3000), "7d 05 00")
                self.assertEqual(b.flash[lo:hi], b"\xFF" * (hi - lo))
                self.assertOnlyChanged(b, (lo, hi))

    def test_programming(self):
        b = self.ready()
        for off, size in ((0, 64), (64, 2), (0x7FC0, 64), (0xFFFE, 2)):
            data = random.Random(off).randbytes(size)
            self.assertEqual(b.ask(block(SPARE + off, data)), "76 00 73")
            self.assertEqual(b.flash[SPARE + off:SPARE + off + size], data)
        self.assertOnlyChanged(b, (SPARE, 0xF0000))

    def test_programming_the_calibration_itself(self):
        b = self.ready(ECU[:CAL] + b"\xFF" * SIZE + ECU[0x10000:])
        for off in (0, 0x7FC0):
            self.assertEqual(b.ask(block(CAL + off, OLD[off:off + 64])), "76 00 73")
            self.assertEqual(b.flash[CAL + off:CAL + off + 64], OLD[off:off + 64])
        self.assertOnlyChanged(b, (CAL, 0x10000))

    def test_only_trying(self):
        b = self.ready()
        self.assertEqual(b.ask(block(CAL, b"\xBF\xFF", 0x44)), "76 44 73")          # what the app sends
        self.assertEqual(b.ask(block(SPARE, OLD[:64], 0x44)), "76 44 73")
        self.assertUntouched(b)

    def test_the_copy(self):
        b = self.staged()
        self.assertEqual(b.ask(COPY, 4000), "7d 07 00")
        self.assertEqual(b.flash[CAL:CAL + SIZE], NEW)
        self.assertEqual(b.ecu.erased, [CAL])
        self.assertOnlyChanged(b, (CAL, CAL + SIZE))

    def test_restarting(self):
        for message in (RESTART, "6c10f020"):
            b = self.ready()
            self.assertEqual(b.ask(message), "60")
            b.ecu.run(50)
            self.assertEqual(b.kernel.over, "watchdog")
            self.assertIsNone(b.ecu.kernel)
            self.assertUntouched(b)

    def test_on_the_other_simulator(self):
        """pcm_tuner/sim.py, with which the app can be tried."""
        from pcm_tuner import sim
        b = Bench(STAGED, kernel=sim.Kernel)
        for message, answer in ((WHO, STARTED), (CHIP, CHIP_ANSWER), (ERASE_CAL[:-4] + "0000", "7f 3d 05 31"),
                                (crc_of(SPARE, SIZE), "7d 02 00 80 00 0e 00 00 " + crc32(NEW).to_bytes(4, "big").hex(" ")),
                                (COPY, "7d 07 00")):
            self.assertEqual(b.ask(message), answer)
        self.assertEqual(b.flash, ECU[:CAL] + NEW + STAGED[0x10000:])


class Refusals(OnTheECU):
    """What it may not do it refuses, with a reason, and the flash stays as it was."""

    def refused(self, b: Bench, message, reason: str):
        message = bytes.fromhex(message) if isinstance(message, str) else message
        answer = b.ask(message)
        self.assertEqual((answer[:5], answer[-2:]), (f"7f {message[3]:02x}", f"{constants('reasons')[reason]:02x}"), message[:12].hex(" "))
        self.assertUntouched(b, message[:12].hex(" "))

    def test_every_reason(self):
        """One example of each. If a reason is added to the program, one is missing here."""
        erased = self.ready()
        self.assertEqual(erased.ask(ERASE_CAL, 3000), "7d 05 00")
        examples = {
            "NO_SUCH_MODE": (self.ready(), "6c10f02300800001"),
            "BAD_FORMAT": (self.ready(), "6c10f03d06"),
            "NOT_NOW": (self.fresh(), ERASE_SPARE),
            "OUT_OF_RANGE": (self.ready(), erase_at(0)),
            "NOT_THERE": (self.ready(), block(0x4000, b"\x00\x00")),
            "NOT_THAT_MANY": (self.ready(), block(SPARE, bytes(66))),
            "ABORTED": (self.ready(bad_cell=SPARE + 7), block(SPARE, bytes(64))),
            "WRONG_COUNT": (self.ready(), block(SPARE, bytes(8), size=6)),
            "WRONG_TYPE": (self.ready(), block(SPARE, bytes(8), 0x80)),
            "WRONG_SUM": (self.ready(), block(SPARE, bytes(8), off=1)),
        }
        reasons = {k: v for k, v in constants("reasons").items() if v > 15}
        self.assertEqual(sorted(examples), sorted(reasons))
        for reason, (b, message) in examples.items():
            answer = b.ask(message)
            self.assertEqual((answer[:2], answer[-2:]), ("7f", f"{reasons[reason]:02x}"), reason)
        self.assertEqual(erased.ask(RESTART), "7f 20 22")

    def test_only_two_sectors_can_be_erased(self):
        b = self.ready()
        places = {*range(0, 0x100000, 0x1000), *(a + d for a in (0, CAL, 0x10000, SPARE, 0xF0000) for d in (-2, -1, 1, 2, 0x100, 0x7FFE)),
                  0x108000, 0x1E0000, 0x808000, 0xFF8000, 0xFF9000, 0xFFFFFF}
        for addr in sorted(a & 0xFFFFFF for a in places - {CAL, SPARE}):
            self.refused(b, erase_at(addr), "OUT_OF_RANGE")

    def test_only_two_sectors_can_be_programmed(self):
        b, blank = self.ready(ECU[:0x100000]), b"\xFF" * 64
        outside = [a for a in range(0, 0x100000, 0x1000) if a >> 15 != 1 and a >> 16 != 0xE]
        outside += [0x7FFE, 0x10000, 0xDFFFE, 0xF0000, 0xFFFFE, 0x100000, 0xFF8000, 0xFFB000, 0xFFFFFE]
        for addr in outside:
            for kind in (0x00, 0x44):
                self.refused(b, block(addr, b"\x00\x00", kind), "NOT_THERE")
        for addr in (0x7FC2, 0x7FFE, 0xFFC2, 0xFFFE, 0xDFFC2, 0xDFFFE, 0xEFFC2, 0xEFFFE):
            self.refused(b, block(addr, blank), "NOT_THERE")                        # partly inside
        for addr in (0x7FFF, 0x8001, 0xFFFF, SPARE + 1, 0xEFFFF):
            self.refused(b, block(addr, b"\x00\x00"), "NOT_THERE")                  # half a word on each side
        for addr in (*range(CAL, 0x10000, 0x800), *range(SPARE, 0xF0000, 0x800), 0xFFC0, 0xEFFC0):
            self.assertEqual(b.ask(block(addr, blank, 0x44)), "76 44 73")
        self.assertUntouched(b)

    def test_the_copy_is_one_exact_message(self):
        """With any one bit of it changed it is refused. Everything is ready, so one that is not would be carried out."""
        b, message = self.staged(), bytes.fromhex(COPY)
        for bit in range(8 * 5, 8 * len(message)):
            changed = bytearray(message)
            changed[bit // 8] ^= 0x80 >> bit % 8
            self.refused(b, bytes(changed), "OUT_OF_RANGE")
        for to, start, size in ((SPARE, CAL, SIZE), (0, SPARE, SIZE), (0x10000, SPARE, 0x10000), (CAL, SPARE + SIZE, SIZE), (CAL, SPARE, 0x10000),
                                (CAL, SPARE, 0), (CAL, CAL, SIZE), (CAL, 0xD0000, SIZE)):
            self.refused(b, bytes.fromhex("6c10f03d07") + b"".join(n.to_bytes(3, "big") for n in (to, start, size)), "OUT_OF_RANGE")

    def test_nothing_changes_before_the_chip_is_known(self):
        b = self.fresh(STAGED)
        b.ask(crc_of(SPARE, SIZE))
        for message in (ERASE_SPARE, ERASE_CAL, COPY, block(SPARE + SIZE, bytes(2)), block(CAL, OLD[:2]), block(CAL, OLD[:2], 0x44)):
            self.refused(b, message, "NOT_NOW")

    def test_nothing_changes_on_another_chip(self):
        """Above all not on the BT version. There, 0x8000 is in the middle of the first sector, with the boot code."""
        for maker, device in ((0x01, 0x22D6), (0x01, 0x2251), (0x20, 0x2258), (0x04, 0x2258)):
            with self.subTest(f"{maker:02X} {device:04X}"):
                b = self.fresh(STAGED, maker=maker, device=device)
                self.assertEqual(b.ask(CHIP), f"7d 01 00 {maker:02x} 22 {device & 0xFF:02x}")
                b.ask(crc_of(SPARE, SIZE))
                for message in (ERASE_SPARE, ERASE_CAL, COPY, block(SPARE + SIZE, bytes(2))):
                    self.refused(b, message, "NOT_NOW")

    def test_a_copy_nobody_checked_is_not_used(self):
        b = self.ready(STAGED)
        self.refused(b, COPY, "NOT_NOW")
        for addr, size in ((SPARE, SIZE - 1), (SPARE + 2, SIZE), (SPARE, 0x10000), (CAL, SIZE)):
            b.ask(crc_of(addr, size))
            self.refused(b, COPY, "NOT_NOW")
        b.ask(crc_of(SPARE, SIZE))
        self.assertEqual(b.ask(block(SPARE, NEW[:64])), "76 00 73")                 # it is there already: no change
        self.assertEqual(b.ask(block(SPARE + SIZE - 2, b"\x00\x00")), "76 00 73")   # but this is one
        answer = b.ask(COPY)
        self.assertEqual((answer, b.ecu.erased), ("7f 3d 07 22", []))
        b.ask(crc_of(SPARE, SIZE))
        self.assertEqual(b.ask(ERASE_SPARE, 3000), "7d 05 00")
        self.assertEqual((b.ask(COPY), b.ecu.erased), ("7f 3d 07 22", [SPARE]))
        self.assertEqual(b.flash[CAL:CAL + SIZE], OLD)

    def test_a_copy_that_is_mostly_blank_is_not_used(self):
        most = constants("the flash chip")["BLANK_MAX"]
        for blank, taken in ((0x4000, False), (most + 1, False), (most, True)):
            with self.subTest(blank=blank):
                words = b"\x12\x34" * (0x4000 - blank) + b"\xFF\xFF" * blank
                b = self.staged(ECU[:SPARE] + words + ECU[SPARE + SIZE:])
                if taken:
                    self.assertEqual(b.ask(COPY, 4000), "7d 07 00")
                    self.assertEqual(b.flash[CAL:CAL + SIZE], words)
                else:
                    self.refused(b, COPY, "NOT_NOW")

    def test_what_needs_an_erase_first(self):
        """Not one word of such a block is programmed, even if only its last bit is in the way."""
        flash = ECU[:SPARE] + b"\xFF" * 63 + b"\xFE" + ECU[SPARE + 64:]
        self.refused(self.ready(flash), block(SPARE, bytes(62) + b"\xFF\xFF"), "NOT_NOW")

    def test_blocks_of_a_wrong_size(self):
        b = self.ready()
        for size in (0, 1, 3, 63, 65, 66, 100):
            self.refused(b, block(SPARE, bytes(size)), "NOT_THAT_MANY")
        for size, count in ((64, 62), (62, 64), (2, 64), (64, 2)):
            self.refused(b, block(SPARE, bytes(size), size=count), "WRONG_COUNT")

    def test_blocks_with_a_wrong_sum(self):
        b = self.ready()
        for off in (1, -1, 0x100, 0x8000):
            self.refused(b, block(SPARE, OLD[:64], off=off), "WRONG_SUM")
        for byte in range(7, 76):
            changed = bytearray(block(SPARE, OLD[:64]))
            changed[byte] ^= 0x04
            self.refused(b, bytes(changed), "WRONG_SUM")

    def test_no_code_can_be_started_and_no_ram_written(self):
        b = self.ready()
        for kind in set(range(256)) - {0x00, 0x44}:
            self.refused(b, block(0xFF9000, b"\x4E\x71", kind), "WRONG_TYPE")
        self.refused(b, block(0xFF9000, b"\x4E\x71"), "NOT_THERE")
        self.assertEqual(b.ask(WHO), STARTED)

    def test_unknown_messages(self):
        b = self.ready()
        for mode in set(range(256)) - {0x20, 0x35, 0x36, 0x3D}:
            self.refused(b, bytes([0x6C, 0x10, 0xF0, mode]), "NO_SUCH_MODE")
        for sub in set(range(256)) - {0, 1, 2, 5, 7}:
            self.refused(b, bytes([0x6C, 0x10, 0xF0, 0x3D, sub, 0x0E, 0, 0]), "BAD_FORMAT")

    def test_messages_that_are_too_long_or_too_short(self):
        b = self.staged()
        for message in (WHO, CHIP, crc_of(CAL, 64), ERASE_SPARE, ERASE_CAL, COPY, read_from(CAL, 64), "6c10f020"):
            message = bytes.fromhex(message) if isinstance(message, str) else message
            self.refused(b, message + b"\0", "BAD_FORMAT")
            if len(message) > 4:
                self.refused(b, message[:-1], "NO_SUCH_MODE" if len(message) < 5 else "BAD_FORMAT")
        self.refused(b, block(SPARE + SIZE, b"")[:-1], "BAD_FORMAT")
        self.assertEqual(b.send(block(SPARE + SIZE, bytes(200)), 100), [], "longer than anything it knows")
        self.assertUntouched(b)

    def test_a_message_that_is_far_too_long_changes_nothing_else(self):
        """What the program remembers is right behind the room for a message: first of all, whether it has found the right chip."""
        for size in (127, 128, 129, 130, 133, 137, 160, 300):
            with self.subTest(size=size):
                b = self.fresh(STAGED)
                answers = b.send(b"\x6C\x10\xF0\x3D" + b"\xFF" * (size - 4), 200)
                self.assertEqual([m[3:].hex(" ") for m in answers], ["7f 3d ff 12"] if size < 128 else [])
                self.refused(b, ERASE_SPARE, "NOT_NOW")
                self.assertEqual(b.ask(WHO), STARTED)

    def test_what_can_not_be_read(self):
        """There is nothing at these addresses, and looking would stop the processor."""
        b = self.fresh()
        places = [(0xFFFFF, 2), (0x100000, 1), (0x1E0000, 4), (0xFF7FFF, 1), (0xFF7FFF, 2), (0xFFBFFF, 2), (0xFFC000, 1), (0xFFF60E, 1), (0xFFFFFF, 1)]
        for addr, size in places:
            self.refused(b, read_from(addr, size), "OUT_OF_RANGE")
            self.refused(b, crc_of(addr, size), "OUT_OF_RANGE")
        for size in (0, 1025, 2048, 0xFFFF):
            self.refused(b, read_from(CAL, size), "OUT_OF_RANGE")
        for size in (0, 0x100001, 0xFFFFFF):
            self.refused(b, crc_of(0, size), "OUT_OF_RANGE")
        self.refused(b, read_from(CAL, 4, 1), "BAD_FORMAT")

    def test_no_restart_without_a_whole_calibration(self):
        b = self.staged(bad_cell=0xF000)
        answer = b.ask(COPY, 4000)
        self.assertEqual(answer, "7d 07 01 00 f0 00")
        for message in (RESTART, "6c10f020"):
            self.assertEqual(b.ask(message), "7f 20 22")
        b.ecu.run(100)
        self.assertIsNone(b.kernel.over, "it restarted all the same")
        b.kernel.flash.bad_cell = None
        self.assertEqual(b.ask(COPY, 4000), "7d 07 00")
        self.assertEqual(b.flash[CAL:CAL + SIZE], NEW)
        self.assertEqual(b.ask(RESTART), "60")

    def test_others_get_no_answer(self):
        b = self.ready()
        for message in ("6c10f13d00", "6c11f03d00", "6cf0103d00", "8c10f03d00", "6e10f03d00", "6cfef03d00", "6cfef0350000040080 00".replace(" ", ""),
                        "6cfef03d050e0000", "6cfef1" + "20", "8cfef03f", "6cfef02800", "6cfef0a0", "6cfef0a1", "6c10f0", "6c", ""):
            self.assertEqual(b.send(message, 100), [], message)
        self.assertUntouched(b)
        self.assertEqual(b.ask("6d10f03d00"), STARTED)


class LostMessages(OnTheECU):
    def test_a_block_whose_answer_got_lost(self):
        """The app sends it again. It is confirmed, but not programmed twice."""
        b, message = self.ready(), block(SPARE, OLD[:64])
        self.assertEqual(b.ask(message), "76 00 73")
        jobs = b.kernel.flash.jobs
        self.assertEqual(b.ask(message), "76 00 73")
        self.assertEqual(b.kernel.flash.jobs, jobs)
        self.assertEqual(b.flash[SPARE:SPARE + 64], OLD[:64])

    def test_a_damaged_message_does_nothing(self):
        b = self.staged()
        for ending in (0x80, 0x40, 0xC1, 0x82):             # as the controller marks them
            for message in (block(SPARE + SIZE, bytes(64)), bytes.fromhex(COPY), bytes.fromhex(ERASE_CAL), bytes.fromhex(RESTART)):
                b.kernel.receive(message, ending)
                b.ecu.run(100)
                self.assertEqual(list(b.ecu.outbox), [])
        self.assertUntouched(b)
        self.assertEqual(b.ask(WHO), "7d 00 53 01 00 00 10", "it counts them")

    def test_its_own_messages_are_no_commands(self):
        """The controller hears them too, and marks them. Whatever they look like, they are not for us."""
        b = self.staged()
        for message in (ERASE_CAL, COPY, RESTART, WHO):
            b.kernel.receive(bytes.fromhex(message), 0x30)
            b.ecu.run(100)
            self.assertEqual(list(b.ecu.outbox), [])
        self.assertUntouched(b)
        self.assertEqual(b.ask(WHO), STARTED)

    def test_what_arrives_during_an_erase_is_not_done_later(self):
        b = self.ready(STAGED)
        b.ecu.receive(bytes.fromhex(ERASE_SPARE), 41600)
        for message in (ERASE_CAL, block(SPARE, bytes(64)), COPY, RESTART, ERASE_SPARE):
            b.ecu.receive(bytes.fromhex(message) if isinstance(message, str) else message, 41600)
        b.ecu.run(3000)
        self.assertEqual([m.hex() for m in b.ecu.outbox], ["6cf0107d0500"])
        self.assertEqual((b.ecu.erased, b.kernel.flash.programmed), ([SPARE], []))
        self.assertEqual(b.ask(WHO), STARTED)
        self.assertEqual(b.flash[CAL:CAL + SIZE], OLD)

    def test_the_rest_of_a_message_is_never_taken_for_a_whole_one(self):
        """A message arrives while it still programs, and is half through when it listens again. The rest of it alone
        would be a command to erase the calibration. It must not matter where exactly that happens."""
        head, rest, data = bytes.fromhex("6c10f099") + bytes(4), bytes.fromhex(ERASE_CAL), OLD[:64]

        def program(arrives: float | None) -> tuple[float, Bench]:
            """Has it program a block while the message arrives, and says when it listened again."""
            b = self.ready(word_us=(60, 60))
            began = b.kernel.now
            b.kernel.dlc.rx.extend([("data", x) for x in block(SPARE, data)] + [("end", 0)])
            if arrives is not None:
                b.kernel.dlc.coming.append((began + arrives, head + rest, 0))
            while not b.kernel.flash.jobs:
                b.kernel._run(20 * US)
            b.kernel.waits = 0.0
            while not b.kernel.waits:
                b.kernel._run(20 * US)
            return b.kernel.waits - began, b
        listens, _ = program(None)
        halfway = (75 + 50 + sum(map(strict_ecu.airtime, head))) * US       # from its start to the start of the rest
        split = 0
        for step in range(-40, 41):
            _, b = program(listens - halfway + step * 25 * US)
            split += bool(b.kernel.dlc.active) and b.kernel.dlc.unended     # it has taken a part of it, more is coming
            for _ in range(3):
                b.ecu.run(100)
            self.assertEqual((b.ecu.erased, b.flash[SPARE:SPARE + 64]), ([], data), step)
            b.ecu.outbox.clear()
            self.assertEqual(b.ask(WHO), STARTED, step)
        self.assertGreater(split, 60, "the message was not there at the right time")

    def test_tester_present_during_the_longest_erase(self):
        """Three of them a second. None gets in the way of the next message, also with less room than there should be."""
        for keeps in (20, 8):
            b = self.ready(erase_ms=7900, keeps=keeps)
            b.ecu.receive(bytes.fromhex(ERASE_SPARE), 41600)
            while not b.ecu.outbox:
                b.ecu.receive(bytes.fromhex("8cfef03f"), 41600)
                b.ecu.run(325)
            self.assertEqual(b.ecu.outbox.popleft()[3:].hex(" "), "7d 05 00")
            self.assertGreater(b.kernel.dlc.heard, 20)
            self.assertEqual(b.kernel.dlc.overruns, 0)
            self.assertEqual(b.ask(WHO), STARTED)


class PowerLoss(OnTheECU):
    """Nothing can finish a copy without power. But everything else has to be as it was, so that the ECU can be saved."""

    def cut(self, b: Bench, message, job: int, part: float) -> None:
        b.kernel.flash.cut = b.kernel.flash.jobs + job, part
        self.assertEqual(b.send(message, 5000), [])
        self.assertEqual(b.kernel.over, "power")

    def test_during_the_copy(self):
        """While it erases the calibration, and at some of the 16,000 words after that."""
        words = sum(NEW[i:i + 2] != b"\xFF\xFF" for i in range(0, SIZE, 2))
        for job, part in ((1, 0.001), (1, 0.5), (1, 0.999), (2, 0.5), (3, 0.9), (500, 0.1), (9000, 0.5), (words + 1, 0.5)):
            with self.subTest(job=job, part=part):
                b = self.staged()
                self.cut(b, COPY, job, part)
                self.assertOnlyChanged(b, (CAL, CAL + SIZE))
                self.assertEqual(b.flash[SPARE:SPARE + SIZE], NEW, "the copy is what the ECU is saved with")
                self.assertNotEqual(b.flash[CAL:CAL + SIZE], NEW)

    def test_while_the_spare_sector_is_written(self):
        """The ECU starts with the calibration it has."""
        b = self.ready(STAGED)
        self.cut(b, ERASE_SPARE, 1, 0.4)
        self.assertOnlyChanged(b, (SPARE, 0xF0000))
        b = self.ready()
        self.assertEqual(b.ask(block(SPARE, NEW[:64])), "76 00 73")
        self.cut(b, block(SPARE + 64, NEW[64:128]), 10, 0.5)
        self.assertOnlyChanged(b, (SPARE, SPARE + 128))
        self.assertEqual(b.flash[CAL:CAL + SIZE], OLD)


if __name__ == "__main__":
    unittest.main()
