"""Tests of sessions with the ECU, against the simulated cable and ECU (pcm_tuner.sim). No hardware: the simulator
takes the place of the USB device, and the ECU runs the real flash program.

They need pyusb, pyserial, numpy, unicorn, the flash program and the reads that dumps.py lists, and are skipped without them.
test_live_own_program.py runs all of them once more, with Samson's own flash program.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import random
import unittest
from unittest import mock

from pcm_tuner import image, live
from tests.dumps import HERE, read

CAN = HERE and all(importlib.util.find_spec(m) for m in ("usb", "serial", "numpy", "unicorn"))
READY = CAN and not live.flash_program_problem()
WHY = "needs pyusb, pyserial, numpy, unicorn, the flash program and the reads that tests/dumps.py lists"
if CAN:
    from pcm_tuner import sim

    DUMP = read("DJTF.bin")
    STOCK = read("DJTF.sa3.bin")            # what that ECU had when it was flashed for the first time
    ECONOMY = read("DJTF-tune.sa3.bin")     # what was flashed
    CAR = image.with_sa3(DUMP, STOCK)
REBOOT, COPY, TESTER = bytes.fromhex("6cfef020"), bytes.fromhex("6c10f03d07"), bytes.fromhex("8cfef03f")


class Quiet:
    """Takes a session's events and keeps the ones worth asserting on."""
    def __init__(self):
        self.warnings, self.wires = [], []

    def warning(self, message, phase=None):
        self.warnings.append(message)

    def wire(self, direction, payload):
        self.wires.append((direction, payload))

    def phase(self, *_a, **_k): pass
    progress = narrate = phase


@unittest.skipUnless(READY, WHY)
class LiveCase(unittest.TestCase):
    def setUp(self):
        out = contextlib.redirect_stdout(io.StringIO())      # the cable code prints as it goes
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def ecu(self, flash: bytes | None = None, **options):
        plugged = sim.plugged_in(flash or CAR, **options)
        ecu = plugged.__enter__()
        self.addCleanup(plugged.__exit__, None, None, None)
        return ecu

    def session(self, **kw):
        return live.Session(Quiet(), **kw)

    def calibration(self, ecu) -> bytes:
        return bytes(ecu.flash[0x8000:0x10000])

    def restarts(self, ecu) -> int:
        return ecu.log.count(REBOOT)

    def assertBack(self, ecu):
        """The ECU is running its own software again."""
        self.assertIsNone(ecu.kernel)
        self.assertFalse(ecu.bricked)
        self.assertEqual(ecu.baud, 10400)


class Reading(LiveCase):
    def test_identify(self):
        ecu = self.ecu()
        with self.session() as s:
            self.assertEqual((s.identity.name, s.battery), ("DJTF calibration DSRM 01 UESUS AT", 12.6))
            self.assertEqual(s.identity.one_ecu, image.identity(DUMP).one_ecu)
        self.assertBack(ecu)
        self.assertEqual(bytes(ecu.flash), CAR)

    def test_full_read_is_exact(self):
        self.ecu()
        with self.session() as s:
            self.assertEqual(s.read_all(), CAR)

    def test_the_reply_to_another_question_is_not_taken_for_the_answer(self):
        """The first block's reply turns up a second time, where the second block's belongs. Taking it
        would shift every block after it by 1 KB, without a word."""
        ecu, step, first = self.ecu(), ["first reply"], []

        def request(msg):
            if msg[3] == 0x35 and step[0] == "second request":
                ecu.outbox.append(first[0])
                step[0] = "stray reply"

        def reply(msg):
            if msg[3:5] == b"\x36\x01":
                if step[0] == "first reply":
                    first.append(msg[:-1])
                    step[0] = "second request"
                elif step[0] == "stray reply":
                    step[0] = "real reply"
                elif step[0] == "real reply":
                    step[0] = "done"
                    return None                                # lost, so only the stray one arrives
            return msg
        with self.session() as s:
            ecu.cable.on_reply, ecu.cable.on_send = reply, request
            self.assertEqual(s.read(0x8000, 0x10000), STOCK)
        self.assertEqual(step[0], "done")

    def test_damage_that_the_bus_check_misses_is_caught(self):
        ecu, hit = self.ecu(), []

        def damaged(msg):
            if len(msg) > 1000 and not hit:
                hit.append(1)
                msg = msg[:500] + bytes([msg[500] ^ 0xFF]) + msg[501:-1]
                return msg + bytes([sim.j1850_crc(msg)])      # one bad byte in 256 looks fine to the bus
            return msg
        with self.session() as s:
            ecu.cable.on_reply = damaged
            self.assertEqual(s.read(0x8000, 0x10000), STOCK)
        self.assertTrue(hit)

    def test_lost_and_damaged_replies_are_read_again(self):
        ecu, dice = self.ecu(), random.Random(7)
        with self.session() as s:
            def noisy(msg):
                if dice.random() < 0.1:
                    return None
                if dice.random() < 0.1:
                    at = dice.randrange(len(msg))
                    return msg[:at] + bytes([msg[at] ^ 0x10]) + msg[at + 1:]
                return msg
            ecu.cable.on_reply = noisy
            self.assertEqual(s.read(0x8000, 0x10000), STOCK)
            ecu.cable.on_reply = None

    def test_never_asks_for_more_than_one_kilobyte(self):
        ecu = self.ecu()
        with self.session() as s:
            s.read_calibration()
        sizes = {int.from_bytes(m[5:7], "big") for m in ecu.log if m[3] == 0x35}
        self.assertLessEqual(max(sizes), 1024)

    def test_a_stuck_cable_is_started_afresh(self):
        ecu, sent = self.ecu(), []

        def stick(msg):
            sent.append(1)
            ecu.cable.stuck = ecu.cable.stuck or len(sent) == 20
        with self.session() as s:
            ecu.cable.on_send = stick
            self.assertEqual(s.read(0x8000, 0x10000), STOCK)
        self.assertBack(ecu)

    def test_a_cable_that_does_not_know_its_battery(self):
        ecu = self.ecu()
        self.addCleanup(setattr, live.Session, "reads_battery", True)
        with mock.patch("topdon_x3_driver.X3Session.keepalive_ping", side_effect=OSError):
            with self.session() as s:
                self.assertIsNone(s.battery)
                self.assertEqual(s.read(0x8000, 0x10000), STOCK)
        self.assertBack(ecu)

    def test_stopping_a_read_hands_the_ecu_back(self):
        ecu, stop = self.ecu(), []
        with self.assertRaises(live.Cancelled):
            with self.session(cancelled=lambda: bool(stop)) as s:
                s.read(0, 0x4000)
                stop.append(1)
                s.read_all()
        self.assertBack(ecu)


class Connecting(LiveCase):
    def test_the_engine_can_check_itself_without_a_cable(self):
        with mock.patch("usb.core.find", side_effect=AssertionError("it looked for a device")):
            self.assertIsNone(live.driver_problem())
        self.assertIsNone(live.flash_program_problem())
        with mock.patch.dict(live.PROVEN, {live.PROGRAM: "0" * 64}):
            self.assertIn("not the version", live.flash_program_problem().message)

    def failure(self, ecu, **kw) -> image.Problem:
        with self.assertRaises(image.Problem) as caught:
            self.session(**kw).open()
        self.assertEqual(bytes(ecu.flash), CAR)
        return caught.exception

    def test_no_cable(self):
        ecu = self.ecu()
        ecu.cable.unplugged = True
        self.assertEqual(self.failure(ecu).message, "no cable found")

    def test_key_off(self):
        p = self.failure(self.ecu(key_on=False))
        self.assertEqual(p.message, "the ECU does not answer")
        self.assertIn("key on", p.fix)

    def test_engine_running(self):
        ecu = self.ecu()
        ecu.not_ready_for_4x = True
        self.assertEqual(self.failure(ecu).message, "the ECU is not ready for high speed")
        self.assertBack(ecu)

    def test_a_refused_key_is_not_tried_again(self):
        """An ECU says 67 02 to a wrong key too. A real one did so in May 2026, and Samson took it for a yes."""
        ecu = self.ecu(key=0x1234)
        problem = self.failure(ecu)
        self.assertEqual(problem.message, "the ECU did not accept the key")
        self.assertIn("Somebody may have changed it", problem.why)
        self.assertIn("read its calibration instead", problem.fix)
        self.assertEqual(sum(m[3:5] == b"\x27\x02" for m in ecu.log), 1)
        self.assertFalse(any(m[3] in (0x34, 0x36, 0xA0) for m in ecu.log), "nothing else was tried")
        self.assertBack(ecu)

    def test_no_key_is_sent_during_a_lockout(self):
        ecu = self.ecu()
        ecu.locked_out = True
        self.assertIn("refusing security requests", self.failure(ecu).message)
        self.assertFalse(any(m[3:5] == b"\x27\x02" for m in ecu.log))

    def test_a_changed_kernel_file_is_never_sent(self):
        ecu = self.ecu()
        with mock.patch.dict(live.PROVEN, {live.PROGRAM: "0" * 64}):
            self.assertIn("not the version that was proven", self.failure(ecu).message)
        self.assertEqual(ecu.log, [])

    def test_picks_up_a_kernel_left_running(self):
        ecu = self.ecu()
        s = self.session()
        s.open()
        ecu.cable.unplugged = True          # the app went away without a word
        s.close()
        ecu.cable.unplugged = False
        self.assertIsNotNone(ecu.kernel)
        uploads = sum(m[3] == 0x36 for m in ecu.log)
        with self.session() as s:
            self.assertTrue(s.resumed and s.whole)
            self.assertEqual(s.identity.ecu_id, "DJTF")
        self.assertLess(sum(m[3] == 0x36 for m in ecu.log) - uploads, 5)     # nothing was loaded again
        self.assertBack(ecu)


class Flashing(LiveCase):
    def test_a_flash(self):
        ecu = self.ecu()
        with self.session() as s:
            s.stage(ECONOMY, CAR)
            self.assertEqual(self.calibration(ecu), STOCK)
            s.commit()
        self.assertEqual(self.calibration(ecu), ECONOMY)
        self.assertEqual(bytes(ecu.flash[:0x8000]) + bytes(ecu.flash[0x10000:0xE0000]), CAR[:0x8000] + CAR[0x10000:0xE0000])
        self.assertEqual(ecu.erased, [0xE0000, 0x8000])
        self.assertBack(ecu)
        self.assertTrue(live.restarted(Quiet()))

    def test_the_messages_are_the_ones_that_wrote_a_car(self):
        """Everything up to starting the flash program, and everything that changes flash, is what the command
        line sent that this comes from, in the same order. The fingerprints are of its messages. With Samson's own flash
        program only the messages that load it are others."""
        loading = {"flash-program/pcm32u_write_kernel.bin": (164, "76bdedc4a090cd5c18f3f738b1438081f43ba24bdbba294cf397a6b90eaa7092"),
                   live.OWN_PROGRAM: (54, "6480488521eb5f0c40db13e610d539c0d07b9e928457fbb0277a21198a9c32fe")}
        ecu = self.ecu()
        with self.session() as s:
            s.stage(ECONOMY, CAR)
            s.commit()

        def fingerprint(messages):
            return hashlib.sha256(b"".join(len(m).to_bytes(2, "big") + m for m in messages)).hexdigest()

        def changes_flash(m):
            return (m[3:5] in (b"\x3D\x05", b"\x3D\x07", b"\x3D\x08")
                    or m[3:5] == b"\x36\x00" and int.from_bytes(m[7:10], "big") < 0xFF0000)
        log = [m for m in ecu.log if m != TESTER]
        start = log[:next(i for i, m in enumerate(log) if m[3:5] == b"\x36\x80") + 1]
        writes = [m for m in log if changes_flash(m)]
        self.assertEqual((len(start), fingerprint(start)), loading[live.PROGRAM])
        self.assertEqual(len(writes), 514)
        self.assertEqual(fingerprint(writes), "cdce0db18d1fc6f6bfaa02f69d07776f56d30b2345425b4bcbe97d0dc77703fd")

    def test_every_software_family(self):
        for name in ("DNYY.bin", "DSPX.bin", "DNBN.bin"):
            with self.subTest(name):
                flash = read(name)
                ecu = self.ecu(flash)
                new = bytearray(flash[0x8000:0x10000])
                new[0x100] ^= 1
                with self.session() as s:
                    s.stage(bytes(new), flash)
                    s.commit()
                self.assertEqual(self.calibration(ecu), bytes(new))
                self.assertBack(ecu)

    def test_a_sector_in_use_is_not_erased(self):
        flash = bytearray(CAR)
        flash[0xE8000:0xE8004] = b"code"
        ecu = self.ecu(bytes(flash))
        with self.assertRaisesRegex(image.Problem, "spare flash sector is in use"):
            with self.session() as s:
                s.stage(ECONOMY, bytes(flash))
        self.assertEqual(ecu.erased, [])

    def test_a_dump_of_other_software_is_refused(self):
        ecu = self.ecu()
        with self.assertRaisesRegex(image.Problem, "does not read back like the dump"):
            with self.session() as s:
                s.stage(ECONOMY, read("DNYY.bin"))
        self.assertEqual(ecu.erased, [])

    def test_stopping_before_the_write_changes_nothing(self):
        ecu, stop = self.ecu(), []
        with self.assertRaises(live.Cancelled):
            with self.session(cancelled=lambda: len(stop) > 100) as s:
                ecu.cable.on_send = lambda m: stop.append(1) if m[3:8] == b"\x36\x00\x00\x40\x0E" else None
                s.stage(ECONOMY, CAR)
        self.assertEqual(self.calibration(ecu), STOCK)
        self.assertBack(ecu)

    def test_the_write_can_not_be_stopped(self):
        ecu, stop = self.ecu(), []
        with self.session(cancelled=lambda: bool(stop)) as s:
            s.stage(ECONOMY, CAR)
            stop.append(1)
            s.commit()
        self.assertEqual(self.calibration(ecu), ECONOMY)

    def test_nothing_is_written_if_the_copy_went_bad(self):
        ecu = self.ecu()
        with self.assertRaisesRegex(image.Problem, "no longer verifies"):
            with self.session() as s:
                s.stage(ECONOMY, CAR)
                ecu.flash[0xE0000] ^= 1
                ecu.kernel.m.mem_write(0xE0000, bytes(ecu.flash[0xE0000:0xE0001]))
                s.commit()
        self.assertEqual(self.calibration(ecu), STOCK)
        self.assertBack(ecu)

    def test_cable_replugged_between_the_two_steps(self):
        ecu = self.ecu()
        with self.session() as s:
            s.stage(ECONOMY, CAR)
            gone, ecu.cable = ecu.cable, sim.Cable(ecu)        # the same port, but a new device to the computer
            gone.unplugged = True
            s.commit()
        self.assertEqual(self.calibration(ecu), ECONOMY)
        self.assertBack(ecu)

    def test_a_noisy_link_still_ends_right(self):
        for seed in range(4):
            with self.subTest(seed=seed):
                ecu, dice = self.ecu(), random.Random(seed)
                with self.session() as s:
                    ecu.cable.on_reply = lambda m: None if dice.random() < 0.03 else m
                    s.stage(ECONOMY, CAR)
                    s.commit()
                    ecu.cable.on_reply = None
                self.assertEqual(self.calibration(ecu), ECONOMY)
                self.assertBack(ecu)


class Interruptions(LiveCase):
    """Whatever goes wrong once the final copy has started, the ECU must stay in the flash program
    until its calibration is complete. Restarting it earlier is what kills it."""

    def assertHeld(self, ecu, restarts_before: int):
        self.assertIsNotNone(ecu.kernel, "the ECU was restarted on an incomplete calibration")
        self.assertEqual(self.restarts(ecu), restarts_before)

    def test_a_failed_copy_is_held_and_can_be_finished(self):
        ecu = self.ecu()
        s = self.session()
        s.open()
        s.stage(ECONOMY, CAR)
        ecu.fail_programs_at = 0xF000
        before = self.restarts(ecu)
        with self.assertRaises(live.Interrupted) as caught:
            s.commit()
        self.assertIn("Leave the key on", caught.exception.fix)
        s.close()                                              # even closing must not restart it
        self.assertHeld(ecu, before)

        ecu.fail_programs_at = None
        with self.session() as s:                              # a new session, as after restarting the app
            self.assertTrue(s.resumed)
            self.assertFalse(s.whole)
            self.assertEqual(s.staged, ECONOMY)
            s.commit()
        self.assertEqual(self.calibration(ecu), ECONOMY)
        self.assertBack(ecu)

    def test_cable_pulled_as_the_copy_starts(self):
        ecu = self.ecu()
        s = self.session()
        s.open()
        s.stage(ECONOMY, CAR)
        before = self.restarts(ecu)

        def pull(m):
            if m[:5] == COPY:
                ecu.receive(m, 41600)                          # the ECU got the message
                ecu.cable.unplugged = True
        ecu.cable.on_send = pull
        with self.assertRaises(live.Interrupted):
            s.commit()
        s.close()
        self.assertHeld(ecu, before)
        self.assertEqual(self.calibration(ecu), ECONOMY)       # it finished on its own, but we can't know yet

        ecu.cable.on_send, ecu.cable.unplugged = None, False
        with self.session() as s:
            self.assertTrue(s.resumed and s.whole)
        self.assertBack(ecu)

    def test_cable_stuck_during_the_copy(self):
        """It sorts itself out: a fresh start of the cable finds the kernel, and the copy verifies."""
        ecu = self.ecu()
        with self.session() as s:
            s.stage(ECONOMY, CAR)

            def stick(msg):
                if msg[:5] == COPY:
                    ecu.receive(msg, 41600)
                    ecu.cable.stuck, ecu.cable.on_send = True, None
            ecu.cable.on_send = stick
            s.commit()
        self.assertEqual(self.calibration(ecu), ECONOMY)
        self.assertBack(ecu)

    def test_the_answer_to_the_copy_gets_lost(self):
        ecu = self.ecu()
        with self.session() as s:
            s.stage(ECONOMY, CAR)
            ecu.cable.on_reply = lambda m: None if m[3:5] == b"\x7D\x07" else m
            s.commit()
        self.assertEqual(self.calibration(ecu), ECONOMY)
        self.assertEqual(sum(m[:5] == COPY for m in ecu.log), 1)     # not copied twice for a lost answer
        self.assertBack(ecu)

    def test_identifying_a_half_written_ecu_leaves_it_running(self):
        ecu = self.ecu()
        s = self.session()
        s.open()
        s.stage(ECONOMY, CAR)
        ecu.fail_programs_at = 0x9000
        with self.assertRaises(live.Interrupted):
            s.commit()
        s.close()
        before = self.restarts(ecu)
        for _ in range(2):
            with self.session() as s:
                self.assertFalse(s.whole)
        self.assertHeld(ecu, before)

    def test_without_a_good_copy_nothing_is_offered(self):
        ecu = self.ecu()
        s = self.session()
        s.open()
        s.stage(ECONOMY, CAR)
        ecu.fail_programs_at = 0x9000
        with self.assertRaises(live.Interrupted):
            s.commit()
        s.close()
        ecu.fail_programs_at = None
        ecu.flash[0xE0100] ^= 1                                # and the copy is damaged too
        ecu.kernel.m.mem_write(0xE0000, bytes(ecu.flash[0xE0000:0xF0000]))
        with self.session() as s:
            self.assertIsNone(s.staged)
            with self.assertRaisesRegex(image.Problem, "nothing is ready"):
                s.commit()
            s.stage(STOCK, CAR)                                # a backup from disk gets it out
            s.commit()
        self.assertEqual(self.calibration(ecu), STOCK)
        self.assertBack(ecu)

    def test_the_simulator_would_notice_a_brick(self):
        """Keeps the tests above honest: restarting half-way really does kill the simulated ECU."""
        ecu = self.ecu()
        s = self.session()
        s.open()
        s.stage(ECONOMY, CAR)
        ecu.lose_power_after_erase_of = 0x8000
        with self.assertRaises(live.Interrupted):
            s.commit()
        self.assertTrue(ecu.bricked)


if __name__ == "__main__":
    unittest.main()
