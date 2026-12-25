"""Tests of Samson's own flash program against hardware that gets in the way, and in whole sessions of the app. See
test_flash_program.py.
"""
from __future__ import annotations

import contextlib
import io
import os
import random
import subprocess
import tempfile
import unittest

from pcm_tuner import image, live
from pcm_tuner.image import crc32
from tests.test_flash_program import (ASSEMBLER, BUILD, CAL, CHIP, CHIP_ANSWER, COPY, ECU, ERASE_CAL, ERASE_SPARE, NEW, OLD, READY, RESTART, SIZE,
                                      SOURCE, SPARE, STAGED, STARTED, WHO, OnTheECU, OwnProgram, constants, crc_of, erase_at, read_from)

if READY:
    from tests import strict_ecu
    from tests.strict_ecu import MS, US, block


class Hardware(OnTheECU):
    """What a real ECU does and pcm_tuner/sim.py does not."""

    def test_the_watchdogs_never_wait_for_long(self):
        """A real ECU has put up with 26 milliseconds, for hours: an earlier program that only reads takes that long from
        one feeding to the next. Here it has to be less than 2, with a processor that is slower than the real one."""
        b = self.staged(erase_ms=7900, word_us=(100, 480))
        for message in (WHO, CHIP, read_from(0, 1024), crc_of(0, 0x20000), crc_of(SPARE, SIZE), block(SPARE + SIZE, OLD[:64]),
                        crc_of(SPARE, SIZE), COPY, ERASE_SPARE):
            b.kernel.hungriest = 0
            b.send(message, 30000)
            self.assertLess(b.kernel.hungriest, 2 * MS, message)
            self.assertGreater(b.kernel.hungriest, 0, message)
        self.assertEqual(b.flash[CAL:CAL + SIZE], NEW)

    def test_a_chip_that_fails(self):
        want = constants("reasons")
        CELL = CAL + 0x1235
        for failure, options, answer in (
                ("GAVE_UP", dict(bad_sector=CAL), "00 80 00"), ("GAVE_UP", dict(bad_cell=CELL), "00 92 34"),
                ("NOT_BLANK", dict(protected=(CAL,)), "00 80 00"), ("DIFFERS", dict(silent_cell=CELL), "00 92 34"),
                ("COPY_DIFFERS", dict(disturbs=(CELL + 1, CELL)), "00 92 34")):
            with self.subTest(failure, **options):
                b = self.staged(**options)
                self.assertEqual(b.ask(COPY, 4000), f"7d 07 {want[failure]:02x} {answer}")
                self.assertEqual(b.ask(RESTART), "7f 20 22")
                self.assertEqual(b.ask(crc_of(SPARE, SIZE))[-11:], crc32(NEW).to_bytes(4, "big").hex(" "), "the chip can be read again")
                self.assertOnlyChanged(b, (CAL, CAL + SIZE))

    def test_a_block_that_fails(self):
        for options in (dict(bad_cell=SPARE + 63), dict(silent_cell=SPARE + 1), dict(protected=(SPARE,)), dict(disturbs=(SPARE + 62, SPARE))):
            with self.subTest(**options):
                b = self.ready(**options)
                self.assertEqual(b.ask(block(SPARE, OLD[:64]))[-2:], "72")
                self.assertEqual(b.ask(read_from(CAL, 4))[21:32], OLD[:4].hex(" "), "the chip can be read again")

    def test_a_chip_that_never_answers(self):
        """The program does not wait for ever. In a real ECU it gives up after some 15 seconds, here sooner."""
        polls = constants("the flash chip")["ERASE_POLLS"]
        code = strict_ecu.read(strict_ecu.PROGRAM)[:-4]
        self.assertEqual(code.count(polls.to_bytes(4, "big")), 2)
        code = code.replace(polls.to_bytes(4, "big"), (500).to_bytes(4, "big"))
        b = self.ready(never_ready=True, program=code + crc32(code).to_bytes(4, "big"))
        self.assertEqual(b.ask(ERASE_SPARE, 3000), f"7d 05 {constants('reasons')['TOO_SLOW']:02x} 0e 00 00")
        self.assertEqual(b.kernel.flash.jobs, 1)

    def test_the_two_routines_that_change_flash_look_for_themselves(self):
        """Even if everything before them failed: they are called directly here, with addresses that never get so far."""
        if not ASSEMBLER:
            self.skipTest("needs GNU binutils for the 68000 family, to find them")
        import unicorn.m68k_const as m68k
        with tempfile.TemporaryDirectory() as tmp:
            obj = os.path.join(tmp, "p.o")
            subprocess.run([ASSEMBLER, "-mcpu=68332", SOURCE, "-o", obj], check=True)
            names = subprocess.run([BUILD.tool("nm"), obj], check=True, stdout=subprocess.PIPE, text=True).stdout.split("\n")
        at = {line.split()[2]: 0xFF8000 + int(line.split()[0], 16) for line in names if line}
        b = self.ready(erase_ms=5)
        b.ecu.run(1)

        def call(name: str, a0: int) -> int:
            m, back = b.kernel.m, 0xFFB800
            b.kernel.fed = dict.fromkeys(b.kernel.fed, b.kernel.now)
            m.mem_write(back, bytes.fromhex("60fe"))                    # a loop to come back to
            m.mem_write(0xFFA700, back.to_bytes(4, "big"))
            m.reg_write(m68k.UC_M68K_REG_A7, 0xFFA700)
            m.reg_write(m68k.UC_M68K_REG_A0, a0)
            m.reg_write(m68k.UC_M68K_REG_D0, 0)
            b.kernel.pc = at[name]
            for _ in range(200):
                b.kernel._run(MS / 5)
                if b.kernel.pc == back:
                    break
            self.assertEqual(b.kernel.pc, back, name)
            return m.reg_read(m68k.UC_M68K_REG_D1)
        never = constants("reasons")["NEVER"]
        for addr in (*range(0, 0x100000, 0x1000), 0x7FFE, 0x8001, 0x8002, 0xFFFE, 0xDFFFE, SPARE + 1, SPARE + 2, 0xFFFFE, 0x108000, 0x808000, 0xFF8000):
            if addr not in (CAL, SPARE):
                self.assertEqual(call("erase_sector", addr), never, hex(addr))
            if addr & 1 or addr >> 15 != 1 and addr >> 16 != 0xE:
                self.assertEqual(call("program_word", addr), never, hex(addr))
        self.assertUntouched(b)
        self.assertEqual((call("program_word", 0xFFFE), call("program_word", SPARE), call("erase_sector", CAL)), (0, 0, 0))
        self.assertEqual((b.ecu.erased, b.kernel.flash.programmed), ([CAL], [0xFFFE, SPARE]))

    def test_only_aligned_words(self):
        """The processor of the ECU stops at a word on an odd address. That of the simulator does not, so look."""
        b = self.staged(aligned=True)
        for message in (WHO, read_from(CAL + 1, 33), crc_of(3, 77), block(SPARE + SIZE, OLD[:64]), crc_of(SPARE, SIZE), COPY, ERASE_SPARE,
                        "6c10f099", erase_at(1), block(1, b"\0\0"), RESTART):
            self.assertEqual(len(b.send(message, 4000)), 1, message)

    def test_without_an_echo(self):
        """Should the controller not hear its own messages after all."""
        b = self.staged(echo=False)
        for message in (WHO, read_from(CAL, 1024), WHO, COPY, WHO):
            self.assertEqual(len(b.send(message, 4000)), 1)
        self.assertEqual(b.flash[CAL:CAL + SIZE], NEW)

    def test_a_break_does_not_end_high_speed(self):
        for leaves in (False, True):
            b = self.fresh(leaves_high_speed=leaves)
            b.kernel.receive(b"", 0x83)
            self.assertEqual(b.ask(WHO), "7d 00 53 01 00 00 01")

    def test_at_normal_speed(self):
        """Samson does not use it, but the program works at the speed it is started with, and stays there."""
        b = self.staged(fast=False, aligned=True)
        self.assertEqual(b.ask(read_from(CAL, 1024), 2000)[21:-6], OLD[:1024].hex(" "))
        self.assertEqual(b.ask(block(SPARE + SIZE, OLD[:64])), "76 00 73")
        b.kernel.receive(b"", 0x83)
        b.kernel.dlc.rx.extend(("data", x) for x in b"\x6c\x10\xf0")       # half a message
        b.kernel.run(1)
        self.assertEqual(b.ask(WHO), "7d 00 53 01 00 00 01")
        self.assertEqual(b.kernel.dlc.config, 0x0085)
        b.ask(crc_of(SPARE, SIZE))
        self.assertEqual(b.ask(COPY, 4000), "7d 07 00")
        self.assertEqual(b.flash[CAL:CAL + SIZE], NEW)

    def test_a_blocked_bus(self):
        """It gives up its answer, and hears the next message."""
        b = self.fresh()
        b.kernel.dlc.coming.append((b.kernel.now, read_from(0, 1024), 0))
        b.kernel._run(3 * MS)
        b.kernel.dlc.blocked = True
        b.ecu.run(2000)
        self.assertEqual((list(b.ecu.outbox), b.kernel.dlc.gave_up), ([], 1))
        b.kernel.dlc.blocked = False
        self.assertEqual(b.ask(WHO), STARTED)

    def test_interrupts_are_ignored(self):
        b, dice = self.staged(), random.Random(5)
        b.ecu.receive(bytes.fromhex(COPY), 41600)
        for vector in (15, *range(24, 32), 64, 66, 100, 255):
            b.kernel.exception(vector)
            b.kernel._run(dice.uniform(20, 200) * MS)
        b.ecu.run(4000)
        self.assertEqual([m.hex() for m in b.ecu.outbox], ["6cf0107d0700"])
        b.ecu.outbox.clear()
        self.assertEqual(b.flash[CAL:CAL + SIZE], NEW)
        self.assertEqual(b.ask(WHO), STARTED)

    def test_a_fault_does_not_restart_the_ecu(self):
        """An unknown instruction, a bus error: it starts over, still knows that the calibration is not whole, and can
        be told to copy it again."""
        for vector, after in ((2, 20), (3, 150), (4, 1300), (11, 900)):
            with self.subTest(vector=vector, after=after):
                b = self.staged()
                b.ecu.receive(bytes.fromhex(COPY), 41600)
                b.kernel._run(after * MS)
                self.assertEqual(b.ecu.erased, [CAL] if after > 100 else [])
                b.kernel.exception(vector)
                b.kernel._run(1500 * MS)
                self.assertEqual(list(b.ecu.outbox), [])
                self.assertIsNone(b.kernel.over)
                self.assertEqual(b.ask(WHO), "7d 00 53 01 01 00 00")
                if after > 100:
                    self.assertEqual(b.ask(RESTART), "7f 20 22")
                self.assertEqual(b.ask(COPY), "7f 3d 07 22")
                self.assertEqual(b.ask(CHIP), CHIP_ANSWER)
                b.ask(crc_of(SPARE, SIZE))
                self.assertEqual(b.ask(COPY, 4000), "7d 07 00")
                self.assertEqual(b.flash[CAL:CAL + SIZE], NEW)
                self.assertEqual(b.ask(RESTART), "60")

    def test_a_fault_while_it_answers(self):
        """The answer is given up in the middle. Whether the controller says that this ended a message is not known."""
        for says in (False, True):
            b = self.fresh(says_when_given_up=says)
            b.ecu.receive(read_from(0, 1024), 41600)
            b.kernel._run(50 * MS)
            b.kernel.exception(4)
            b.kernel._run(50 * MS)
            self.assertEqual(b.ask(WHO), "7d 00 53 01 01 00 00")

    def test_a_message_without_an_end(self):
        """Half a message, and its end gets lost. The next one is heard all the same."""
        b = self.fresh()
        for part in ("6c10f0", "6c10f03d", ""):
            b.kernel.dlc.rx.extend(("data", x) for x in bytes.fromhex(part))
            b.kernel.run(1)
            self.assertEqual(b.ask(WHO), STARTED)

    def test_a_program_that_arrived_damaged(self):
        """With one wrong bit behind the start it does not begin to listen. Nearly always the ECU restarts by itself. Nothing
        in its flash has changed."""
        good, dice, restarts = strict_ecu.read(strict_ecu.PROGRAM), random.Random(6), 0
        start = good.index(bytes.fromhex("4e7b0801")) + 4           # the last thing it does before it listens
        for _ in range(60):
            bad, at = bytearray(good), dice.randrange(start, len(good))
            bad[at] ^= 1 << dice.randrange(8)
            try:
                b = self.fresh(program=bytes(bad))
            except strict_ecu.Broken:                       # the bit was in something it does before it has looked
                continue
            self.assertUntouched(b, hex(at))
            if b.kernel.over:
                restarts += 1
            else:
                self.assertEqual(b.send(WHO, 50), [], hex(at))
        self.assertGreater(restarts, 50)

    def test_a_damaged_program_never_erases(self):
        """Even if the damage is in the very instruction that decides about it: it looks again before every erase."""
        good = strict_ecu.read(strict_ecu.PROGRAM)
        at = good.index(bytes.fromhex("0cab4f50454e")) - 2          # "if it is whole, go on"
        self.assertEqual(good[at], 0x67)
        b = self.ready(STAGED, program=good[:at] + b"\x60" + good[at + 1:])      # "go on"
        b.ask(crc_of(SPARE, SIZE))
        for message in (ERASE_SPARE, ERASE_CAL, COPY):
            self.assertEqual(b.ask(message)[-2:], "22")
        self.assertUntouched(b)

    def test_nonsense(self):
        """Thousands of messages that are almost right. Nothing outside the two sectors ever changes."""
        dice = random.Random(int(os.environ.get("SAMSON_FUZZ_SEED", 8)))
        b = self.ready(STAGED, erase_ms=1)
        right = [bytes.fromhex(m) for m in (WHO, CHIP, ERASE_SPARE, ERASE_CAL, COPY)] + [
            crc_of(SPARE, SIZE), crc_of(0, 0x1000), read_from(CAL, 64), block(SPARE, OLD[:64]), block(CAL, OLD[:16]), block(SPARE + SIZE, bytes(2))]
        places = [0, 0x4000, 0x6000, 0x7FFE, CAL, 0xFFFE, 0x10000, 0xDFFFE, SPARE, 0xE8000, 0xEFFFE, 0xF0000, 0xFFFFE, 0x100000, 0xFF8000]
        answered, messages = 0, int(os.environ.get("SAMSON_FUZZ", 800))
        for n in range(messages):
            m = bytearray(dice.choice(right))
            for _ in range(dice.choice((0, 1, 1, 2, 3)) if len(m) > 3 else 0):
                kind = dice.randrange(6)
                if kind < 2 and len(m) > 3:
                    m[dice.randrange(3, len(m))] = dice.getrandbits(8) if kind else m[-1] ^ 1 << dice.randrange(8)
                elif kind == 2:
                    m = m[:dice.randrange(3, len(m) + 1)]
                elif kind == 3:
                    m += dice.randbytes(dice.randrange(1, 9))
                elif len(m) > 9:
                    field = 7 if m[3] in (0x35, 0x36) else 8 if m[4] == 2 else 5
                    m[field:field + 3] = (dice.choice(places) + dice.choice((0, 0, 0, 1, 2, -2, 64)) & 0xFFFFFF).to_bytes(3, "big")
            if m[3:4] == b"\x36" and len(m) > 12 and dice.random() < 0.8:       # with a sum that is right
                m[-2:] = (sum(m[4:-2]) & 0xFFFF).to_bytes(2, "big")
            if m[3:4] == b"\x20":
                continue
            got = b.send(bytes(m), 1000)
            answered += len(got)
            self.assertLessEqual(len(got), 1, m.hex(" "))
            self.assertLessEqual(set(b.ecu.erased), {CAL, SPARE}, m.hex(" "))
            self.assertTrue(all(a >> 15 == 1 or a >> 16 == 0xE for a in b.kernel.flash.programmed), m.hex(" "))
            b.ecu.erased.clear()
            b.kernel.flash.programmed.clear()
            if n % 100 == 0:
                self.assertOnlyChanged(b, (CAL, 0x10000), (SPARE, 0xF0000))
        self.assertOnlyChanged(b, (CAL, 0x10000), (SPARE, 0xF0000))
        self.assertGreater(answered, messages // 3)
        self.assertEqual(b.ask(WHO)[:14], STARTED[:14], "it is still there, without a single fault")


TUNE = image.build(ECU, [dict(table="spark_main", row=20, col=5, value=30)]).data[CAL:CAL + SIZE]


class Quiet:
    """Takes what a session has to say."""
    def phase(self, *_a, **_k): pass
    progress = narrate = warning = wire = phase


@unittest.skipUnless(READY, "needs pyusb, pyserial, numpy and unicorn")
class Sessions(OwnProgram, unittest.TestCase):
    """The app's own code, from connecting to restarting the ECU, against the strict ECU."""

    def setUp(self):
        super().setUp()
        out = contextlib.redirect_stdout(io.StringIO())     # the cable code prints as it goes
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def ecu(self, **options):
        plugged = strict_ecu.plugged_in(ECU, **options)
        ecu = plugged.__enter__()
        self.addCleanup(plugged.__exit__, None, None, None)
        return ecu

    def assertFlashed(self, ecu, kernel):
        self.assertEqual(bytes(ecu.flash[CAL:CAL + SIZE]), TUNE)
        self.assertEqual(bytes(ecu.flash[:CAL]) + bytes(ecu.flash[CAL + SIZE:SPARE]) + bytes(ecu.flash[0xF0000:]),
                         ECU[:CAL] + ECU[CAL + SIZE:SPARE] + ECU[0xF0000:])
        ecu.run(100)
        self.assertEqual((kernel.over, ecu.kernel, kernel.dlc.overruns), ("watchdog", None, 0), "it did not restart as it should")

    def test_a_flash(self):
        for options in ({}, dict(erase_ms=7900, echo=False)):
            with self.subTest(**options):
                ecu = self.ecu(**options)
                with live.Session(Quiet()) as s:
                    kernel = ecu.kernel
                    s.stage(TUNE, ECU)
                    self.assertEqual(bytes(ecu.flash[CAL:CAL + SIZE]), OLD)
                    s.commit()
                self.assertFlashed(ecu, kernel)
                self.assertEqual(ecu.erased, [SPARE, CAL], "nothing had to be done twice")

    def test_messages_get_lost_on_both_ways(self):
        for seed in (1, 2):
            with self.subTest(seed=seed):
                ecu, dice = self.ecu(erase_ms=300), random.Random(seed)
                hear, lost = ecu.receive, []
                with live.Session(Quiet()) as s:
                    kernel = ecu.kernel
                    ecu.receive = lambda m, baud: lost.append(m) if dice.random() < 0.03 else hear(m, baud)
                    ecu.cable.on_reply = lambda m: lost.append(m) if dice.random() < 0.03 else m
                    s.stage(TUNE, ECU)
                    s.commit()
                    ecu.receive, ecu.cable.on_reply = hear, None
                self.assertGreater(len(lost), 20)
                self.assertFlashed(ecu, kernel)

    def test_the_power_fails_during_the_copy(self):
        ecu = self.ecu(erase_ms=300)
        s = live.Session(Quiet())
        s.open()
        s.stage(TUNE, ECU)
        ecu.kernel.flash.cut = ecu.kernel.flash.jobs + 5000, 0.5
        with self.assertRaises(live.Interrupted):
            s.commit()
        s.close()
        self.assertIsNone(ecu.kernel)
        ecu.bricked = True                                  # what the simulator looks at does not cover this. It is silent
        with self.assertRaisesRegex(image.Problem, "the ECU does not answer"):
            live.Session(Quiet()).open()

        ecu.flash[CAL:CAL + SIZE] = ecu.flash[SPARE:SPARE + SIZE]       # what a bench programmer does with it
        ecu.power_cycle()
        with live.Session(Quiet()) as s:
            self.assertTrue(s.whole)
        self.assertEqual(bytes(ecu.flash[CAL:CAL + SIZE]), TUNE)
        self.assertEqual(bytes(ecu.flash[:CAL]), ECU[:CAL])

    def test_the_power_fails_before_the_copy(self):
        ecu = self.ecu(erase_ms=300)
        s = live.Session(Quiet())
        s.open()
        ecu.kernel.flash.cut = ecu.kernel.flash.jobs + 5000, 0.5
        with self.assertRaises(image.Problem):
            s.stage(TUNE, ECU)
        s.close()
        self.assertEqual(bytes(ecu.flash[CAL:CAL + SIZE]), OLD)
        with live.Session(Quiet()) as s:                    # the ECU starts as before, and the next try works
            kernel = ecu.kernel
            s.stage(TUNE, None if not s.whole else ECU)
            s.commit()
        self.assertFlashed(ecu, kernel)

    def test_an_ecu_that_was_left_alone_is_picked_up_again(self):
        ecu = self.ecu(erase_ms=300)
        s = live.Session(Quiet())
        s.open()
        s.stage(TUNE, ECU)
        ecu.kernel.flash.bad_cell = 0xF000
        with self.assertRaises(live.Interrupted):
            s.commit()
        s.close()
        kernel = ecu.kernel
        self.assertIsNotNone(kernel, "it was restarted with half a calibration")
        ecu.run(60_000)
        kernel.flash.bad_cell = None
        with live.Session(Quiet()) as s:
            self.assertEqual((s.resumed, s.whole, s.staged), (True, False, TUNE))
            s.commit()
        self.assertFlashed(ecu, kernel)


if __name__ == "__main__":
    unittest.main()
