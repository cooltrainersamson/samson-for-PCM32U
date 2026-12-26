"""Tests of the OBD adapters on a serial port: an OBDLink and an ELM327, simulated as their manuals describe them, with
a simulated ECU. No hardware, no reads of real ECUs and no flash program but Samson's own.

The rule that matters most: over such an adapter nothing that could change the flash is ever sent.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

from pcm_tuner import bridge, image, layouts, live
from tests import made_up_ecu
from tests.test_flash_program import FlashingIsOff, OwnProgram

CAN = all(importlib.util.find_spec(m) for m in ("usb", "serial", "unicorn"))
if CAN:
    import serial
    import usb.core

    from pcm_tuner import serial_adapter, sim, transport

ECU = made_up_ecu.build()
WHO = image.identity(ECU)
CALIBRATION = ECU[0x8000:0x20000]
LAYOUT = made_up_ecu.layout(ECU)
TESTER, FACTORY = b"\x8c\xfe\xf0", b"\x6c\x10\xf0"
EDIT = dict(table="spark_main", row=20, col=5, value=30.5)


def may_change_flash(message: bytes) -> bool:
    """Erase, copy, the question that has to come before either, and data for an address in flash."""
    body = message[3:]
    return body[:2] in (b"\x3d\x01", b"\x3d\x05", b"\x3d\x07") or body[:1] == b"\x36" and int.from_bytes(body[4:7], "big") < 0xFF8000


@unittest.skipUnless(CAN, "needs pyusb, pyserial and unicorn")
class AdapterCase(unittest.TestCase):
    def setUp(self):
        out = contextlib.redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        self.addCleanup(setattr, live.Session, "reads_battery", True)

    def plug(self, adapter: str | None, flash: bytes = ECU, **options):
        """A simulated ECU with this adapter on it, or an X3."""
        plugged = sim.plugged_in(flash, adapter=adapter, **options)
        ecu = plugged.__enter__()
        self.addCleanup(plugged.__exit__, None, None, None)
        self.named(ecu.cable)
        return ecu

    def quickly(self):
        """While this is active every look at the clock takes 0.05 s, and waiting for nothing takes no time."""
        clock = [0.0]

        def monotonic():
            clock[0] += 0.05
            return clock[0]
        return mock.patch.object(serial_adapter.time, "monotonic", monotonic)

    def swap(self, ecu, adapter: str | None):
        """Pull the cable out of the ECU and put another one in."""
        ecu.cable = sim.SerialPort(ecu, adapter) if adapter else sim.Cable(ecu)
        self.named(ecu.cable)
        return ecu.cable

    @staticmethod
    def named(cable):
        """An ELM327 that says what it is, as those with Bluetooth do. Most with a USB plug don't: see WhichPort."""
        if getattr(cable, "kind", None) == "elm327":
            cable.info.product = "OBDII"


class TheAdapter(AdapterCase):
    """Talking to the adapter itself."""

    def open(self, port) -> "serial_adapter.Adapter":
        return serial_adapter.Adapter(port.info.device).open()

    def test_what_it_is(self):
        for kind, name, long in (("elm327", "ELM327 v1.5", False), ("obdlink", "OBDLink EX", True)):
            adapter = self.open(self.plug(kind).cable)
            self.assertEqual((adapter.name, adapter.long_messages), (name, long))
            self.assertEqual(adapter.millivolts(), 12600)

    def test_an_obdlink_that_only_says_which_chip_it_has(self):
        port = self.plug("obdlink").cable
        port.model = "?"
        self.assertEqual(self.open(port).name, "OBDLink with STN2230 v5.6.5")

    def test_every_speed(self):
        port = self.plug("elm327").cable
        for speed in (115200, 38400, 9600, 230400, 57600):
            port.speed = speed
            port._power_on()
            with self.quickly():
                self.assertEqual(self.open(port).line.baudrate, speed)

    def test_something_else_on_that_port(self):
        port = self.plug("elm327").cable
        port.speed = 4800                                   # so it never says anything
        with self.quickly(), self.assertRaisesRegex(OSError, "nothing there answers like an OBD adapter"):
            self.open(port)
        port.speed, port.banner, port.unknown = 115200, "ok T:21.4 /0.0", ("AT",)      # a 3D printer, say
        with self.quickly(), self.assertRaisesRegex(OSError, "nothing there answers like an OBD adapter"):
            self.open(port)

    def test_something_that_never_stops_talking(self):
        port = self.plug("elm327").cable                    # a GPS receiver, say
        port.read = lambda size=1: b"$GPGGA,\r\n"[:size]
        with self.quickly(), self.assertRaisesRegex(OSError, "nothing there answers like an OBD adapter"):
            self.open(port)

    def test_copies_that_do_not_know_every_command(self):
        """Many clones lack some. Everything Samson can do without has to be optional."""
        for unknown in ("ATS0", "ATL0", "ATAL", "ATAT0", "ATM0", "ATTP", "ATRA", "ATSR", "ATR0", "ATST", "ATRV"):
            ecu = self.plug("elm327")
            ecu.cable.unknown = (unknown, "ATRA") if unknown == "ATSR" else (unknown,)
            with self.subTest(unknown):
                cable = transport.open_cable()
                for _ in range(2):
                    cable.tp()
                    self.assertEqual(cable.req(b"\x6c\xfe\xf0\x28\x00")[:2], b"\x68\x00")
                    self.assertEqual(cable.req(FACTORY + b"\x3c\x14")[:6], b"\x7c\x14" + WHO.ecu_id.encode())
                self.assertEqual(int.from_bytes(cable.sess.keepalive_ping(), "little"), 0 if unknown == "ATRV" else 12600)

    def test_an_adapter_without_this_bus(self):
        port = self.plug("obdlink").cable                   # an OBDLink CX, for one, only has CAN
        port.unknown = ("ATTP", "ATSP")
        with self.assertRaisesRegex(OSError, "the OBDLink EX can't do J1850 VPW"):
            self.open(port)

    def test_its_own_settings_are_left_alone(self):
        """"Set protocol" would change what the adapter starts with from then on. "Try protocol" does not."""
        port = self.plug("elm327").cable
        self.open(port)
        self.assertIn("ATTP2", port.commands)
        self.assertFalse([c for c in port.commands if c.startswith("ATSP") or c == "ATM1"])

    def test_no_empty_line_is_ever_sent(self):
        """To an adapter that means: send the last message once more."""
        port = self.plug("obdlink").cable
        adapter, written = self.open(port), []
        write = port.write
        port.write = lambda data: (written.append(data), write(data))[1]
        adapter.late = True
        for message in (FACTORY + b"\x3c\x14", TESTER + b"\x3f", FACTORY + b"\x3c\x16"):
            adapter.here = float("-inf")
            adapter.send(message)
        self.assertGreater(len(written), 5)
        self.assertFalse([w for w in written if w.strip(b" ") == b"\r"])

    def test_messages_are_told_from_everything_else(self):
        text = "\n".join(("NO DATA", "6CF0107D0012AB", "6C F0 10 60 12", "BUS ERROR", "6CF0107D0012 <DATA ERROR", "ABCD", "6CF0107D001", "?", "12.6V",
                          "6CF0107D0012AB<DATA ERROR", "STOPPED", ""))
        self.assertEqual(serial_adapter.Adapter.messages(text), [bytes.fromhex("6CF0107D0012AB"), bytes.fromhex("6CF0106012")])

    def test_what_a_real_obdlink_said(self):
        """An OBDLink EX in April 2026, talking to an ECU: a restart, two refusals, an unlocked ECU, a download that is
        allowed, a program that ran and gave control back, and no answer."""
        port = self.plug("obdlink").cable
        adapter = self.open(port)
        for printed, messages in (("6C F1 10 60 72 \r\r>", ["6cf1106072"]), ("6C F1 10 7F 20 11 36 \r\r>", ["6cf1107f201136"]),
                                  ("6C F1 10 7F 14 FF FF 12 C4 \r\r>", ["6cf1107f14ffff12c4"]), ("6C F1 10 67 02 34 21 \r\r>", ["6cf11067023421"]),
                                  ("6C F1 10 74 00 44 74 \r\r>", ["6cf11074004474"]), ("NO DATA\r\r>", []), ("STOPPED\r\r>", []),
                                  ("6C F1 10 7D 00 00 90 \r6C F1 10 76 80 73 A7 \r\r>", ["6cf1107d000090", "6cf110768073a7"])):
            with mock.patch.object(port, "write", lambda _data: port.output.extend(printed.encode())):
                found = adapter.messages(adapter.ask("20"))
            self.assertEqual([m.hex() for m in found], messages)
            self.assertTrue(all(transport.j1850_crc(m[:-1]) == m[-1] for m in found), "a message ends with its check byte")

    def test_how_many_answers_are_waited_for(self):
        """If the adapter waited for one that never comes, the ECU would hear nothing in the meantime."""
        port = self.plug("obdlink").cable
        adapter = self.open(port)
        for message, command, answers, wait in (
                ("6c10f03c14", "3C141", "ATR1", "64"), ("6cfef02800", "2800", "ATR1", "64"), ("8cfef03f", "3F", "ATR0", "64"),
                ("6c10f035000200008000", "350002000080001", "ATR1", "FF"),
                ("6d10f0368000000000", "368000000000", "ATR0", "64"), ("6cfef0a1", "A1", "ATR0", "64")):
            adapter.here = float("-inf")
            adapter.send(bytes.fromhex(message))
            self.assertEqual(port.commands[-1], command)
            self.assertEqual((adapter.settings["ATR"], adapter.settings["ATST"], adapter.settings["ATSH"]),
                             (answers[-1], wait, message[:6].upper()))

    def test_a_copy_that_does_not_take_the_number_of_answers(self):
        ecu = self.plug("elm327")
        request = ecu.cable._request
        ecu.cable._request = lambda text: "?" if len(text) % 2 else request(text)
        cable = transport.open_cable()
        for _ in range(2):
            self.assertEqual(cable.req(FACTORY + b"\x3c\x14")[:6], b"\x7c\x14" + WHO.ecu_id.encode())
        self.assertEqual([c for c in ecu.cable.commands if c.startswith("3C")], ["3C141", "3C14", "3C14"])

    def test_the_ecu_hears_from_us_often_enough_and_no_more(self):
        ecu, now = self.plug("obdlink"), [100.0]
        cable = transport.open_cable()
        with mock.patch.object(serial_adapter.time, "monotonic", lambda: now[0]):
            for passed, sent in ((0, 1), (0.5, 1), (1, 1), (0.6, 2), (0.1, 2), (2, 3)):
                now[0] += passed
                cable.req(FACTORY + b"\x3c\x14")          # it does not count this
                cable.tp()
                self.assertEqual(ecu.log.count(TESTER + b"\x3f"), sent)

    def test_it_does_not_get_ready_again(self):
        """It may still be busy with the bus. The next character only ends that, so it must not be part of a command."""
        ecu = self.plug("obdlink")
        cable = transport.open_cable()
        ecu.cable.on_send = lambda _msg: setattr(ecu.cable, "asleep", True)
        with self.quickly():
            self.assertIsNone(cable.req(FACTORY + b"\x3c\x14"))
            ecu.cable.on_send = None
            self.assertEqual(cable.req(FACTORY + b"\x3c\x14")[:6], b"\x7c\x14" + WHO.ecu_id.encode())
        self.assertEqual(cable.adapter.settings["ATSH"], "6C10F0")

    def test_the_header_is_never_the_one_of_another_message(self):
        ecu = self.plug("elm327")
        cable = transport.open_cable()
        cable.req(FACTORY + b"\x3c\x14")
        ecu.cable.unknown, ecu.log[:] = ("ATSH",), []
        self.assertIsNone(cable.req(b"\x6c\xfe\xf0\x28\x00"))
        self.assertEqual(ecu.log, [])
        ecu.cable.unknown = ()
        cable.req(FACTORY + b"\x3c\x16")                    # after that nobody knows which header it has
        self.assertEqual(ecu.cable.commands[-2:], ["ATSH6C10F0", "3C161"])

    def test_an_old_answer_is_not_taken_for_a_new_one(self):
        self.plug("obdlink")
        cable = transport.open_cable()
        cable._raw(cable.ch.build_write_msgs(b"\x6c\xfe\xf0\x20"))          # the ECU answers 60, and nobody asks for it
        self.assertEqual(cable.req(FACTORY + b"\x3c\x14")[:2], b"\x7c\x14")

    def test_no_message_is_longer_than_the_adapter_can_send(self):
        ecu = self.plug("elm327")
        cable = transport.open_cable()
        self.assertIsNone(cable._raw(cable.ch.build_write_msgs(FACTORY + bytes(9))))
        self.assertEqual(ecu.log, [])
        self.assertIsNotNone(cable._raw(cable.ch.build_write_msgs(FACTORY + b"\x34" + bytes(7))))

    def test_there_is_no_other_bus_speed(self):
        self.plug("obdlink")
        cable = transport.open_cable()
        self.assertIsNone(cable._raw(cable.ch.build_data_rate_switch(41600)))
        self.assertIsNotNone(cable._raw(cable.ch.build_connect(10400)))
        self.assertFalse(cable.fast)


class WhichPort(AdapterCase):
    """Finding the adapter, and leaving everything else on this computer alone."""

    def ports(self, *found):
        """(device, vendor, name) of each port there is. Returns the list of those that get opened."""
        self.opened: list[str] = []
        infos = [types.SimpleNamespace(device=d, vid=v, product=n, manufacturer=None, description=n or "n/a") for d, v, n in found]
        ecu = self.plug("elm327")

        def open_port(port, baud, **options):
            self.opened.append(port)
            ecu.cable.info.device = port
            return ecu.cable.opened(port, baud, **options)
        for patch in (mock.patch.object(serial.tools.list_ports, "comports", lambda: infos), mock.patch.object(serial, "Serial", open_port)):
            patch.start()
            self.addCleanup(patch.stop)
        return ecu

    def test_an_adapter_that_says_what_it_is(self):
        self.ports(("/dev/cu.usbserial-1", 0x1A86, "USB Serial"), ("/dev/cu.usbserial-2", 0x0403, "OBDLink EX"), ("/dev/cu.debug-console", None, None))
        self.assertEqual(transport.open_cable().port, "/dev/cu.usbserial-2")
        self.assertEqual(self.opened, ["/dev/cu.usbserial-2"])

    def test_names_that_adapters_have_over_bluetooth(self):
        for name in ("/dev/cu.OBDII", "/dev/cu.OBDLinkMX", "/dev/cu.V-LINK", "/dev/cu.ELM327-SPP", "/dev/cu.VEEPEAK"):
            with self.subTest(name):
                self.ports(("/dev/cu.Bluetooth-Incoming-Port", None, None), ("/dev/cu.Headphones", None, None), (name, None, None))
                self.assertEqual(transport.open_cable().port, name)
                self.assertEqual(self.opened, [name])

    def test_nothing_is_opened_if_it_could_be_something_else(self):
        """Opening the port of a 3D printer restarts it, and many have the chip of a cheap adapter. Only the user knows."""
        for found in ([("/dev/cu.usbserial-7", 0x1A86, "USB Serial")],
                      [("/dev/cu.usbserial-7", 0x1A86, "USB Serial"), ("/dev/cu.usbserial-8", 0x1A86, "USB Serial")],
                      [("/dev/cu.usbmodem1", 0x2341, "Arduino Uno"), ("/dev/cu.Headphones", None, None)], []):
            with self.subTest(found):
                self.ports(*found)
                with self.assertRaises(RuntimeError):
                    transport.open_cable()
                self.assertEqual(self.opened, [])
                self.assertEqual([(p["port"], p["likely"]) for p in live.serial_ports()], [(p[0], False) for p in found])

    def test_the_most_probable_one_is_offered_first(self):
        self.ports(("/dev/cu.Headphones", None, None), ("/dev/cu.usbserial-7", 0x1A86, "USB Serial"))
        self.assertEqual([p["port"] for p in live.serial_ports()], ["/dev/cu.usbserial-7", "/dev/cu.Headphones"])

    def test_the_one_the_user_names(self):
        self.ports(("/dev/cu.usbserial-7", 0x1A86, "USB Serial"), ("/dev/cu.usbserial-8", 0x1A86, "USB Serial"))
        self.assertEqual(transport.open_cable("/dev/cu.usbserial-8").port, "/dev/cu.usbserial-8")
        self.assertEqual(self.opened, ["/dev/cu.usbserial-8"])

    def test_the_x3_comes_first(self):
        self.ports(("/dev/cu.OBDII", None, None))
        self.plug(None)
        with mock.patch.object(serial, "Serial", side_effect=AssertionError("it opened a serial port")):
            self.assertIsInstance(transport.open_cable(), transport.X3Cable)


class Commands(AdapterCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.dump = os.path.join(self.dir, "ecu.bin")
        with open(self.dump, "wb") as f:
            f.write(ECU)
        self.events: list[dict] = []

        def emit(event):
            self.events.append(event)
            if bridge.EM.run is not None:
                bridge.EM.run.append(event | {"ts": 0})
        self.addCleanup(setattr, bridge.EM, "emit", bridge.EM.emit)
        bridge.EM.emit = emit
        for name, value in (("SESSION", None), ("PORT", None), ("CHOSEN", None), ("TESTED", None), ("UNFINISHED", False)):
            self.addCleanup(setattr, bridge, name, value)

    def do(self, cmd: str, **args):
        """({key: value} of its results, its error event or None)"""
        self.events.clear()
        ok = bridge.COMMANDS[cmd](1, args)
        error = next((e for e in self.events if e["type"] == "error"), None)
        self.assertEqual(ok, error is None, error)
        return {e["key"]: e["value"] for e in self.events if e["type"] == "result"}, error

    def report(self) -> str:
        return next(e for e in self.events if e["type"] == "done")["reportMarkdown"]

    def everything_that_writes(self):
        """Each command with which a user could get something written, and its arguments."""
        yield "flash-stage", dict(path=self.dump, edits=[EDIT])
        yield "flash-stage", dict(path=self.dump, image=self.dump)
        yield "flash-commit", dict(crc="0x00000000")
        yield "recover", {}
        yield "recover", dict(image=self.dump)

    def assertUntouched(self, ecu, flash: bytes = ECU):
        self.assertEqual(bytes(ecu.flash), flash)
        self.assertEqual(ecu.erased, [])
        self.assertEqual([m.hex(" ") for m in ecu.log if may_change_flash(m)], [])


class AnElm327(Commands):
    """And an OBDLink, with a flash program that is only known to work at the high bus speed."""

    adapters = ("elm327", "obdlink")

    def setUp(self):
        super().setUp()
        for name, value in (("PROGRAM", "flash-program/only-at-high-speed.bin"), ("flash_program_problem", lambda: None)):
            patch = mock.patch.object(live, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_cable_test_says_what_it_is_good_for(self):
        for kind, name in zip(self.adapters, ("ELM327 v1.5", "OBDLink EX")):
            ecu = self.plug(kind)
            got = self.do("probe-cable")[0]["cable_capability"]
            self.assertEqual((got["tier"], got["cable"], got["battery"]), ("VPW_1X", name, 12.6))
            self.assertEqual(got["cant_read"]["message"], f"the {name} can't read a whole ECU" if kind == "elm327" else
                             f"this copy of Samson can't read a whole ECU over the {name}")
            self.assertIn("read its calibration instead", got["cant_read"]["fix"])
            self.assertEqual(got["cant_write"]["message"], f"Samson does not flash over the {name}")
            self.assertEqual({m[3] for m in ecu.log}, {0x28, 0x20})

    def test_the_key_is_off(self):
        for kind in self.adapters:
            self.plug(kind, key_on=False)
            self.assertEqual(self.do("probe-cable")[0]["cable_capability"]["tier"], "NONE")
            _, error = self.do("identify")
            self.assertEqual(error["message"], "the ECU does not answer")
            self.assertIn("After a write that was cut off, leave the battery connected", error["fix"])
            self.assertEqual("Some copies of the ELM327" in error["why"], kind == "elm327")

    def test_identify(self):
        for kind in self.adapters:
            ecu = self.plug(kind)
            who = self.do("identify")[0]["ecu"]
            self.assertEqual((who["name"], who["vin"], who["serial"], who["vehicle"]), (WHO.name, WHO.vin, WHO.serial, WHO.vehicle))
            self.assertTrue(who["told"])
            self.assertEqual({m[3] for m in ecu.log}, {0x28, 0x3C, 0x20}, "nothing is unlocked or loaded")
            self.assertLessEqual(max(len(m) for m in ecu.log), 3 + 8)
            self.assertIsNone(ecu.kernel)

    def test_identify_when_some_answers_are_lost(self):
        ecu, lost = self.plug("elm327"), set()

        def reply(msg):
            if msg[3] == 0x7C and msg[4] not in lost:
                lost.add(msg[4])
                return None if msg[4] % 2 else msg[:-2] + bytes([msg[-2] ^ 1]) + msg[-1:]       # lost, or damaged
            return msg
        ecu.cable.on_reply = reply
        self.assertEqual(self.do("identify")[0]["ecu"]["name"], WHO.name)
        self.assertEqual(len(lost), len(image.TOLD))

    def test_an_ecu_that_does_not_know_the_question(self):
        ecu = self.plug("elm327")
        with mock.patch.object(sim.Ecu, "_told", lambda *_: b""):
            _, error = self.do("identify")
        self.assertEqual(error["message"], "the ECU did not say who it is")
        self.assertUntouched(ecu)

    def read_calibration(self, name="new.cal.bin"):
        """(what the command reported, its error, the file or None)"""
        path = os.path.join(self.dir, name)
        got, error = self.do("read-calibration", path=path)
        if error:
            self.assertFalse(os.path.exists(path))
            return got, error, None
        with open(path, "rb") as f:
            return got, None, f.read()

    def test_read_the_calibration(self):
        for kind in self.adapters:
            for known in (True, False):
                with self.subTest(kind, known=known), mock.patch.dict(layouts.KNOWN, {WHO.software: LAYOUT} if known else {}):
                    ecu = self.plug(kind)
                    got, _, data = self.read_calibration(f"{kind}-{known}.cal.bin")
                    self.assertEqual(data, CALIBRATION)
                    self.assertEqual({k: got["dump_saved"][k] for k in ("checksum_ok", "name", "only_calibration")},
                                     {"checksum_ok": True, "name": WHO.name, "only_calibration": True})
                    self.assertFalse(got["session"]["busy"] or got["session"]["unfinished"])
                    self.assertUntouched(ecu)
                    self.assertIsNone(ecu.kernel)
                    self.assertEqual({m[3] for m in ecu.log}, {0x28, 0x3C, 0x23, 0x3F, 0x20}, "nothing is unlocked or loaded")
                    self.assertLessEqual(max(len(m) for m in ecu.log), 3 + 8)
                    asked = [int.from_bytes(m[4:7], "big") for m in ecu.log if m[3] == 0x23]
                    self.assertEqual(asked, list(range(0x8000, 0x18C00 if known else 0x19000, 4)), "and not a KB more than it has to")
                    self.assertEqual(ecu.log[-1][3], 0x20, "back to normal")
                    said = [e["message"] for e in self.events if e["type"] == "narrate"]
                    self.assertEqual(any("has not seen this software version" in s for s in said), not known)
                    done = [e for e in self.events if e["type"] == "progress"]
                    self.assertEqual((done[-1]["done"], done[-1]["total"]), ((67 if known else 68) * 1024,) * 2)
                    self.assertLess(sum(e["type"] == "wire" for e in self.events), 100, "a log of all this would help nobody")

    def test_the_ecu_hears_that_somebody_is_there(self):
        """It goes back to normal after five seconds without a 3F, and does not count anything else."""
        ecu, clock, heard = self.plug("elm327"), [0.0], []

        def send(msg):
            clock[0] += 0.05                                # what a question and its answer take
            if msg[3] in (0x28, 0x3F, 0x23):
                heard.append((clock[0], msg[3] == 0x23))
        ecu.cable.on_send = send
        with mock.patch.object(serial_adapter.time, "monotonic", lambda: clock[0]):
            self.assertEqual(self.read_calibration()[2], CALIBRATION)
        signs = [at for at, question in heard if not question]
        self.assertLess(max(b - a for a, b in zip(signs, signs[1:] + [heard[-1][0]])), 2.5)
        self.assertLess(len(signs), clock[0] / 1.9, "nor more often than it has to")

    def test_a_bad_line(self):
        """Lost answers, damaged ones, and the answer to another question."""
        ecu, n, last = self.plug("elm327"), [0], [b""]

        def reply(msg):
            if msg[3] != 0x63:
                return msg
            n[0] += 1
            before, last[0] = last[0], msg
            if n[0] % 97 == 0:
                return None
            if n[0] % 89 == 0:
                return msg[:6] + bytes([msg[6] ^ 0x40]) + msg[7:]
            return before if n[0] % 83 == 0 else msg
        ecu.cable.on_reply = reply
        self.assertEqual(self.read_calibration()[2], CALIBRATION)
        self.assertGreater(n[0], 0x11000 // 4 + 500)

    def test_it_goes_on_where_it_was_cut_off(self):
        self.addCleanup(setattr, live, "_cut_off", None)
        questions = lambda: sum(m[3] == 0x23 for m in ecu.log)
        ecu = self.plug("elm327")
        ecu.cable.on_send = lambda msg: setattr(ecu.cable, "unplugged", msg[3:7] == b"\x23\x01\x20\x00")
        got, error, _ = self.read_calibration()
        self.assertEqual(error["message"], "the ECU stopped answering")
        self.assertIn("What was read so far is kept", error["why"])
        self.assertFalse(got["session"]["unfinished"], "nothing was written, so nothing is unfinished")
        # Another ECU is another matter. The user stops this one, and then lets it go on.
        other = bytearray(ECU)
        other[0x4056 + 16] ^= 1
        ecu = self.plug("elm327", bytes(other))
        with mock.patch.object(bridge, "STOP", mock.Mock(is_set=lambda: questions() > 12_000)):
            self.assertEqual(self.read_calibration()[1]["message"], "stopped")
        self.assertGreater(questions(), 12_000, "it did not start where the other one was cut off")
        ecu.log.clear()
        self.assertEqual(self.read_calibration()[2], CALIBRATION)
        self.assertTrue(any("goes on from there" in e["message"] for e in self.events if e["type"] == "narrate"))
        self.assertLess(questions(), 0x11000 // 4 - 11_000)
        # The next one starts from the beginning.
        ecu.log.clear()
        self.assertEqual(self.read_calibration("again.cal.bin")[2], CALIBRATION)
        self.assertEqual(questions(), 0x11000 // 4)
        self.assertUntouched(ecu, bytes(other))

    def test_the_cable_needs_a_fresh_start_on_the_way(self):
        ecu = self.plug("elm327")
        opened, dead = [], []

        def reply(msg):                                     # from here on nothing gets through until it is opened again
            if msg[3:6] == b"\x63\x90\x00" and not opened:
                dead.append(1)
            return None if dead else msg
        ecu.cable.on_reply = reply
        original = serial.Serial

        def again(*args, **kwargs):
            if dead:
                opened.append(dead.clear())
            return original(*args, **kwargs)
        with mock.patch.object(serial, "Serial", again):
            _, _, data = self.read_calibration()
        self.assertEqual((data, len(opened)), (CALIBRATION, 1))

    def test_an_ecu_that_does_not_hand_it_out(self):
        """In May 2026 a 2003 Rodeo refused with 11. All that we know the software of do not."""
        for kind in self.adapters:
            ecu = self.plug(kind, hands_out=False)
            _, error, _ = self.read_calibration()
            self.assertEqual(error["message"], "this ECU does not hand out its calibration")
            self.assertIn("with code 11", error["why"])
            self.assertEqual(sum(m[3] == 0x23 for m in ecu.log), 2)
            self.assertIn("7f 23 00 80 00 01 11", self.report())
            self.assertUntouched(ecu)

    def test_an_ecu_that_does_not_say_who_it_is(self):
        ecu = self.plug("elm327")
        with mock.patch.object(sim.Ecu, "_told", lambda *_: b""):
            got, _, data = self.read_calibration()
        self.assertEqual((data, got["dump_saved"]["name"]), (CALIBRATION, "MADE 02 UESUS AT"))
        self.assertUntouched(ecu)

    def test_a_calibration_with_a_wrong_checksum(self):
        flash = bytearray(ECU)
        flash[0x9000] ^= 1
        for known in ({WHO.software: LAYOUT}, {}):
            with mock.patch.dict(layouts.KNOWN, known):
                self.plug("elm327", bytes(flash))
                got, _, data = self.read_calibration(f"{len(known)}.cal.bin")
                self.assertEqual((data, got["dump_saved"]["checksum_ok"]), (bytes(flash[0x8000:0x20000]), False))
                self.assertTrue(any("checksum does not come out right" in e["message"] for e in self.events if e["type"] == "warning"))

    def test_a_calibration_with_a_gap_that_reaches_further(self):
        """No known one does. But a blank KB alone is not taken for the end."""
        flash = bytearray(ECU)
        flash[0x18000:0x1C000] = b"\xff" * 0x4000
        flash[0x1C000:0x1C100] = bytes(range(256))
        total = sum(int.from_bytes(flash[i:i + 2], "big") for i in range(0x8000, 0x1C100, 2)) & 0xFFFF
        flash[0x1C002:0x1C004] = ((int.from_bytes(flash[0x1C002:0x1C004], "big") - total) & 0xFFFF).to_bytes(2, "big")
        self.plug("elm327", bytes(flash))
        got, _, data = self.read_calibration()
        self.assertEqual((data, got["dump_saved"]["checksum_ok"]), (bytes(flash[0x8000:0x20000]), True))

    def test_what_it_never_replaces(self):
        self.plug("elm327")
        self.assertIn("there already is a file", self.do("read-calibration", path=self.dump)[1]["message"])
        self.assertIn("no file name", self.do("read-calibration")[1]["message"])

    def test_nothing_else_even_asks_the_ecu(self):
        for kind in self.adapters:
            ecu = self.plug(kind)
            for cmd, args in (("dump", dict(path=os.path.join(self.dir, "new.bin"))), ("backup", dict(path=os.path.join(self.dir, "new.bin"))),
                              ("readback", dict(path=self.dump)), *self.everything_that_writes()):
                _, error = self.do(cmd, **args)
                self.assertIsNotNone(error, cmd)
                self.assertEqual(ecu.log, [], cmd)
            self.assertEqual(os.listdir(self.dir), ["ecu.bin"])
            self.assertUntouched(ecu)

    def test_the_report_can_be_shared(self):
        vin, number, flash = b"1VEHICLENOBODY007", b"9QRTXYZWVJ", bytearray(ECU)
        page = next(p for p in (0x4000, 0x6000) if ECU[p:p + 2] == b"\x80\x80")
        flash[page + 0x4A:page + 0x54], flash[page + 0x56:page + 0x67] = number, vin
        for kind in self.adapters:
            ecu, damaged = self.plug(kind, bytes(flash)), set()

            def reply(msg):                                 # each answer arrives damaged the first time
                if msg in damaged:
                    return msg
                damaged.add(msg)
                return msg[:-1] + bytes([msg[-1] ^ 1])
            ecu.cable.on_reply = reply
            who = self.do("identify")[0]["ecu"]
            self.assertEqual((who["vin"], who["serial"]), (vin.decode(), number.decode()))
            text = self.report() + "".join(e["payload"] for e in self.events if e["type"] == "wire")
            for secret in (vin, number):
                self.assertNotIn(secret.decode(), text)
                for i in range(len(secret) - 2):
                    self.assertNotIn(secret[i:i + 3].hex(" "), text)
                    self.assertNotIn(secret[i:i + 3].hex(), text.lower())
            self.assertIn("7c 01 (left out)", text)
            self.assertIn("6CF0107C01…<DATA ERROR", text)
            self.assertIn("adapter: ", text)
            self.assertNotIn("000000000001", text)          # the port's name has the adapter's serial number in it


class AnObdlink(OwnProgram, Commands):
    """With Samson's own flash program."""

    def test_read_the_whole_ecu(self):
        ecu = self.plug("obdlink")
        self.assertIsNone(self.do("probe-cable")[0]["cable_capability"]["cant_read"])
        path = os.path.join(self.dir, "read.bin")
        got, _ = self.do("dump", path=path)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), ECU)
        self.assertEqual((got["dump_saved"]["checksum_ok"], got["ecu"]["told"]), (True, False))
        self.assertIsNone(ecu.kernel)
        self.assertEqual({int.from_bytes(m[5:7], "big") for m in ecu.log if m[3] == 0x35}, {512})
        self.assertUntouched(ecu)
        report = self.report()                              # which adapter it was matters most when somebody sends one in
        self.assertIn("| Cable | OBDLink EX |", report)
        self.assertRegex(report, r"(?s)adapter: OBDLink EX r2\.1.*6c fe f0 28 00.*\d+ lines left out.*6c fe f0 20")
        self.assertLess(report.count("\n"), 3100)

    def test_back_up_and_compare(self):
        ecu, path = self.plug("obdlink"), os.path.join(self.dir, "sa3.bin")
        self.do("backup", path=path)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), ECU[0x8000:0x10000])
        self.assertTrue(self.do("readback", path=path)[0]["readback"]["same"])
        self.assertUntouched(ecu)

    def test_it_never_flashes(self):
        ecu = self.plug("obdlink")
        for cmd, args in self.everything_that_writes():
            _, error = self.do(cmd, **args)
            self.assertIn(error["message"], ("Samson does not flash over the OBDLink EX", "nothing is ready to write"), cmd)
            self.assertEqual(ecu.log, [], cmd)
        self.assertUntouched(ecu)

    def test_not_even_if_somebody_calls_the_functions_that_do(self):
        ecu = self.plug("obdlink")
        with live.Session(bridge.EM) as s:
            for write in (lambda: s.stage(ECU[0x8000:0x10000], ECU), lambda: s.stage(ECU[0x8000:0x10000], None)):
                with self.assertRaisesRegex(image.Problem, "Samson does not flash over the OBDLink EX"):
                    write()
            s.staged = ecu.flash[0xE0000:0xE8000]            # as if it had been prepared
            with self.assertRaisesRegex(image.Problem, "Samson does not flash over the OBDLink EX"):
                s.commit()
        self.assertUntouched(ecu)

    def test_the_ecu_itself_would_refuse(self):
        """The flash program does not erase or write before it was asked for the flash chip, and over an adapter it
        never is. So messages that nobody sends would not do anything either."""
        ecu = self.plug("obdlink")
        with live.Session(bridge.EM) as s:
            from mode_download import build_transfer_data
            for message in ("6c10f03d050e0000", "6c10f03d070080000e0000008000", "6c10f03d05008000",
                            build_transfer_data(0x8000, b"\0\0", safe=False).hex(), build_transfer_data(0xE0000, b"\0\0", safe=False).hex()):
                r = s.K.k_req(s.t, bytes.fromhex(message))
                self.assertEqual(r[3] if r else 0x7F, 0x7F, message)
        self.assertEqual((bytes(ecu.flash), ecu.erased), (ECU, []))

    def test_the_line_is_bad(self):
        import random
        dice, ecu = random.Random(5), self.plug("obdlink")
        with live.Session(bridge.EM) as s:
            def reply(msg):
                roll = dice.random()
                return None if roll < 0.05 else msg[:20] + bytes([msg[20] ^ 4]) + msg[21:] if roll < 0.1 and len(msg) > 30 else msg
            ecu.cable.on_reply = reply
            self.assertEqual(s.read(0x8000, 0x30000), ECU[0x8000:0x30000])

    def test_an_adapter_with_a_smaller_limit(self):
        for longest, piece in ((300, 256), (150, 128), (80, 64)):
            ecu = self.plug("obdlink")
            ecu.cable.longest_answer = longest
            with live.Session(bridge.EM) as s:
                self.assertEqual(s.read(0x8000, 0x10000), ECU[0x8000:0x10000])
                self.assertEqual(s.piece, piece)

    def test_unplugged_while_reading(self):
        ecu = self.plug("obdlink")
        ecu.cable.on_send = lambda msg: setattr(ecu.cable, "unplugged", msg[3] == 0x35 and msg[7:10] == b"\x01\x00\x00")
        _, error = self.do("backup", path=os.path.join(self.dir, "sa3.bin"))
        self.assertEqual(error["message"], "the ECU stopped answering")
        self.assertNotIn("000000000001", self.report())
        ecu.cable.unplugged, ecu.cable.on_send = False, None
        self.assertIsNotNone(ecu.kernel)
        got, _ = self.do("identify")                        # the flash program still runs, and is picked up again
        self.assertEqual((got["ecu"]["name"], got["session"]["unfinished"]), (WHO.name, False))
        self.assertIsNone(ecu.kernel)
        self.assertUntouched(ecu)

    def test_the_x3_picks_up_what_an_adapter_left_behind(self):
        """The ECU is at the normal speed then. It is read like that, but it has to restart before it is flashed."""
        ecu = self.plug("obdlink")
        s = live.Session(bridge.EM)
        s.open()
        s.t.close()                                         # the app went away without a word
        self.swap(ecu, None)
        _, error = self.do("flash-stage", path=self.dump, edits=[EDIT])
        self.assertEqual(error["message"], "the ECU is still at the normal bus speed")
        self.assertIsNone(ecu.kernel)
        self.assertEqual((bytes(ecu.flash), ecu.erased), (ECU, []))
        got, _ = self.do("flash-stage", path=self.dump, edits=[EDIT])
        self.assertEqual((ecu.baud, ecu.erased), (41600, [0xE0000]))
        self.do("flash-commit", crc=got["staged"]["crc"])
        self.assertIsNone(ecu.kernel)
        self.assertNotEqual(ecu.flash[0x8000:0x10000], ECU[0x8000:0x10000])

    def cut_off(self, ecu) -> dict:
        """The X3 is flashing, and the write does not get finished."""
        got, _ = self.do("flash-stage", path=self.dump, edits=[EDIT])
        ecu.fail_programs_at = 0xF000
        self.assertEqual(self.do("flash-commit", crc=got["staged"]["crc"])[1]["message"], "the write is not finished")
        ecu.fail_programs_at = None
        return got["staged"]

    def test_an_unfinished_write_waits_for_the_x3(self):
        ecu = self.plug(None)
        staged = self.cut_off(ecu)
        for adapter in ("obdlink", "elm327"):
            self.swap(ecu, adapter)
            flash, log = bytes(ecu.flash), len(ecu.log)
            got, error = self.do("recover")
            self.assertEqual(error["message"].split(" the ")[0], "Samson does not flash over")
            self.assertIn("leave the key on and the battery connected", error["fix"])
            self.assertEqual(got["session"], {"busy": False, "unfinished": True, "staged": False})
            got, error = self.do("identify")
            self.assertEqual(error["fix"], "leave the key on and the battery connected. Plug in the TOPDON X3, then choose Finish the write")
            self.assertTrue(got["session"]["unfinished"])
            self.assertEqual((bytes(ecu.flash), len(ecu.log)), (flash, log))
            self.assertIsNotNone(ecu.kernel)
        self.swap(ecu, None)
        got, _ = self.do("recover")
        self.assertEqual((got["flashed"]["crc"], got["flashed"]["restarted"]), (staged["crc"], True))
        self.assertFalse(got["session"]["unfinished"])
        self.assertIsNone(ecu.kernel)

    def test_a_read_that_was_cut_off_is_no_alarm(self):
        """Nothing is ever written at the normal speed, so an ECU that was left there needs no X3 and no warning."""
        ecu = self.plug("obdlink")
        s = live.Session(bridge.EM)
        s.open()
        s.t.close()                                         # the app went away without a word
        ecu.cable.on_reply = lambda msg: None if msg[3] == 0x36 else msg        # and now the line is so bad that no block gets through
        got, error = self.do("identify")
        self.assertEqual((error["message"], got["session"]["unfinished"]), ("the ECU stopped answering", False))
        self.assertNotIn("disconnect", f"{error['why']} {error['fix']}")
        ecu.cable.on_reply = None
        self.assertEqual(self.do("identify")[0]["ecu"]["name"], WHO.name)
        self.assertIsNone(ecu.kernel)

    def test_a_write_is_finished_at_normal_speed_if_the_ecu_only_answers_there(self):
        """With the X3. High speed is there, but this ECU can't restart to get to it."""
        ecu = self.plug(None)
        staged = self.cut_off(ecu)
        ecu.baud = 10400
        got, _ = self.do("recover")
        self.assertEqual(got["flashed"]["crc"], staged["crc"])
        self.assertIsNone(ecu.kernel)

    def test_a_lost_connection_is_looked_for_at_the_speed_it_had(self):
        """In the middle of a write, the ECU gets no message at a speed it is not listening to."""
        ecu = self.plug(None)
        self.do("flash-stage", path=self.dump, edits=[EDIT])
        asked, receive = [], ecu.receive
        ecu.receive = lambda msg, baud: (asked.append((msg[3:5].hex(), baud)), receive(msg, baud))
        self.assertTrue(bridge.SESSION._reconnect())
        self.assertEqual(asked, [("3d00", 41600)])
        self.assertTrue(bridge.SESSION.at_high_speed)
        ecu.key_on = False
        self.assertFalse(bridge.SESSION._reconnect())
        self.assertTrue(bridge.SESSION.at_high_speed, "it still is, as far as anybody knows")
        self.assertEqual({baud for _, baud in asked}, {41600})

    def test_a_session_keeps_to_its_cable(self):
        ecu = self.plug(None)
        self.do("flash-stage", path=self.dump, edits=[EDIT])
        self.swap(ecu, "obdlink")
        with mock.patch.object(serial, "Serial", side_effect=AssertionError("it changed to another cable")):
            self.assertFalse(bridge.SESSION._reconnect())

    def test_stop(self):
        ecu, stop = self.plug("obdlink"), []
        ecu.cable.on_send = lambda msg: msg[3] == 0x35 and len(stop) < 40 and stop.append(1)
        with self.assertRaises(live.Cancelled):
            with live.Session(bridge.EM, lambda: len(stop) == 40) as s:
                s.read_all()
        self.assertIsNone(ecu.kernel)

    def test_the_calibration_of_an_ecu_that_still_runs_the_flash_program(self):
        """Then that is asked, which is quicker, and the ECU is handed back to its own software."""
        for left_by, read_by in ((None, None), ("obdlink", "obdlink"), ("obdlink", "elm327")):
            ecu, path = self.plug(left_by), os.path.join(self.dir, f"{left_by}-{read_by}.cal.bin")
            s = live.Session(bridge.EM)
            s.open()
            ecu.cable.unplugged = True                      # the app went away without a word
            s.close()
            self.assertIsNotNone(ecu.kernel)
            ecu.log.clear()
            self.swap(ecu, read_by)
            got, _ = self.do("read-calibration", path=path)
            with open(path, "rb") as f:
                self.assertEqual((f.read(), got["dump_saved"]["checksum_ok"]), (CALIBRATION, True))
            self.assertFalse(any(m[3] == 0x23 for m in ecu.log))
            self.assertIsNone(ecu.kernel)
            self.assertEqual((bytes(ecu.flash), ecu.erased), (ECU, []))
            if read_by:
                self.assertUntouched(ecu)

    def test_an_elm327_still_only_uses_the_ecu_s_own_software(self):
        ecu = self.plug("elm327")
        got = self.do("probe-cable")[0]["cable_capability"]
        self.assertIn("an OBDLink SX, EX, LX or MX+", got["cant_read"]["fix"])
        self.assertTrue(self.do("identify")[0]["ecu"]["told"])
        self.assertIsNotNone(self.do("dump", path=os.path.join(self.dir, "new.bin"))[1])
        self.assertUntouched(ecu)


class TheX3(Commands):
    def test_without_a_flash_program_it_can_read_the_calibration_too(self):
        ecu, path = self.plug(None), os.path.join(self.dir, "new.cal.bin")
        gone = "flash-program/not-there.bin"
        with mock.patch.object(live, "PROGRAM", gone), mock.patch.object(live, "PROVEN", {gone: ""}):
            got, _ = self.do("read-calibration", path=path)
        with open(path, "rb") as f:
            self.assertEqual((f.read(), got["dump_saved"]["checksum_ok"]), (CALIBRATION, True))
        self.assertEqual({m[3] for m in ecu.log}, {0x28, 0x3C, 0x23, 0x3F, 0x20})
        self.assertUntouched(ecu)

    def test_an_ecu_that_has_another_key(self):
        """It can't be flashed, but it hands out its calibration all the same."""
        ecu = self.plug(None, key=0x1234)
        _, error = self.do("probe-cable")
        self.assertEqual(error["message"], "the ECU did not accept the key")
        ecu.log.clear()
        got, _ = self.do("read-calibration", path=os.path.join(self.dir, "new.cal.bin"))
        self.assertTrue(got["dump_saved"]["checksum_ok"])
        self.assertFalse(any(m[3] == 0x27 for m in ecu.log), "no second try with a wrong key")
        self.assertUntouched(ecu)

    def test_without_a_flash_program_it_can_identify_too(self):
        ecu = self.plug(None)
        gone = "flash-program/not-there.bin"
        with mock.patch.object(live, "PROGRAM", gone), mock.patch.object(live, "PROVEN", {gone: ""}):
            got, _ = self.do("identify")
            self.assertEqual((got["ecu"]["name"], got["ecu"]["vin"], got["ecu"]["told"]), (WHO.name, WHO.vin, True))
            self.assertEqual({m[3] for m in ecu.log}, {0x28, 0x3C, 0x20})
            self.assertEqual(self.do("probe-cable")[0]["cable_capability"]["tier"], "VPW_4X")

    def test_the_user_names_a_port(self):
        """And everything after that uses it too. Samson asks only once, but a cable that it knows comes first."""
        ecu = self.plug("elm327")
        ecu.cable.info.product = "FT232R USB UART"          # nothing says that this is an adapter
        got, error = self.do("probe-cable")
        self.assertEqual((error["message"], got["ports"]), ("no cable found", [{"port": ecu.cable.info.device, "name": "FT232R USB UART", "likely": False}]))
        self.assertEqual(self.do("identify")[1]["message"], "no cable found")
        self.assertEqual(self.do("probe-cable", port=ecu.cable.info.device)[0]["cable_capability"]["cable"], "ELM327 v1.5")
        elm327, x3 = ecu.cable, sim.Cable(ecu)
        for _ in range(2):
            self.assertEqual(self.do("identify")[0]["ecu"]["cable"], "ELM327 v1.5")
            self.assertEqual(self.do("probe-cable")[0]["cable_capability"]["cable"], "ELM327 v1.5")
            elm327.unplugged = True                         # taken to the car, say
            got, error = self.do("probe-cable")
            self.assertEqual((error["message"], got["ports"]), ("no cable found", []))
            elm327.unplugged = False
            self.assertEqual(self.do("probe-cable")[0]["cable_capability"]["cable"], "ELM327 v1.5")
            ecu.cable = x3
            self.assertEqual(self.do("probe-cable")[0]["cable_capability"]["cable"], "TOPDON X3")
            self.assertEqual(self.do("identify")[0]["ecu"]["cable"], "TOPDON X3")
            ecu.cable = elm327
            self.assertEqual(self.do("probe-cable")[0]["cable_capability"]["cable"], "ELM327 v1.5")

    def test_an_adapter_that_is_plugged_in_at_the_last_moment(self):
        ecu = self.plug(None)
        elm327 = sim.SerialPort(ecu, "elm327")

        def look_for_an_x3(**_ids):
            ecu.cable = elm327
        with mock.patch("usb.core.find", look_for_an_x3):
            got, error = self.do("probe-cable")
        self.assertEqual((error["message"], [p["port"] for p in got["ports"]]), ("no cable found", [elm327.info.device]))

    def test_a_port_that_does_not_work(self):
        self.plug("elm327")
        _, error = self.do("probe-cable", port="/dev/cu.usbserial-999999999999")
        self.assertEqual(error["message"], "the OBD adapter does not work")
        self.assertIn("could not open port /dev/cu.usbserial-…", error["why"])
        self.assertNotIn("999999", self.report())

    def test_a_cable_that_linux_keeps_to_itself(self):
        """Which is how it comes. Another program that uses the cable is not the reason then."""
        self.plug("elm327")
        forbidden = {"probe-cable": mock.patch.object(serial, "Serial", side_effect=serial.SerialException(13, "Permission denied")),
                     "identify": mock.patch("usb.core.find", side_effect=usb.core.USBError("Access denied", -3, 13))}
        for command, patch in forbidden.items():
            for system, fix in (("linux", ("dialout", "README.md")), ("win32", ("close any other program",)), ("darwin", ("close any other program",))):
                with self.subTest(command, system=system), patch, mock.patch.object(sys, "platform", system):
                    self.assertTrue(any(f in self.do(command)[1]["fix"] for f in fix))

    def test_a_cable_that_windows_has_another_driver_for(self):
        ecu = self.plug(None)
        with mock.patch("usb.core.find", side_effect=NotImplementedError("Operation not supported or unimplemented on this platform")):
            _, error = self.do("probe-cable")
            self.assertEqual(error["message"], "this computer does not let Samson use the TOPDON X3")
            self.assertIn("OBDLink or ELM327", error["fix"])
            ecu.cable = sim.SerialPort(ecu, "elm327")
            self.named(ecu.cable)
            self.assertEqual(self.do("probe-cable")[0]["cable_capability"]["cable"], "ELM327 v1.5")


class TurningFlashingOn(FlashingIsOff, Commands):
    """What that changes depends on the cable."""

    def test_what_each_cable_can_do(self):
        off, slow, short = ("reading a whole ECU and writing to one are turned off", True), "Samson does not flash over the {}", "the {} can't read a whole ECU"
        for kind, name, before, after in (
                (None, "TOPDON X3", (off, off), (None, None)),
                ("obdlink", "OBDLink EX", (off, (slow, False)), (None, (slow, False))),
                ("elm327", "ELM327 v1.5", ((short, False), (slow, False)), ((short, False), (slow, False)))):
            ecu = self.plug(kind)
            tested = self.do("probe-cable")[0]["cable_capability"]
            turned_on = self.do("allow-flashing", on=True)[0]["cable_capability"]
            turned_off = self.do("allow-flashing", on=False)[0]["cable_capability"]
            for got, want in ((tested, before), (turned_on, after), (turned_off, before)):
                with self.subTest(name):
                    self.assertEqual(got["cable"], name)
                    self.assertEqual([p and (p["message"], p["turn_on"]) for p in (got["cant_read"], got["cant_write"])],
                                     [w and (w[0].format(name), w[1]) for w in want])
            self.assertFalse(any(m[3] in (0x34, 0x36) for m in ecu.log), "nothing is loaded for it")

    def test_an_obdlink_still_never_flashes(self):
        ecu = self.plug("obdlink")
        self.do("allow-flashing", on=True)
        for command, args in self.everything_that_writes():
            self.assertIsNotNone(self.do(command, **args)[1], command)
        self.assertUntouched(ecu)


class AWriteThatWasCutOff(OwnProgram, Commands):
    """And then somebody opens Samson again and flashing is off. The ECU still runs the flash program, and that is all it
    takes to finish. Nobody may be told then that this copy of Samson can't write."""

    def setUp(self):
        super().setUp()
        self.ecu = self.plug(None)
        self.staged = self.do("flash-stage", path=self.dump, edits=[EDIT])[0]["staged"]
        self.ecu.fail_programs_at = 0xF000
        self.assertEqual(self.do("flash-commit", crc=self.staged["crc"])[1]["message"], "the write is not finished")
        self.ecu.fail_programs_at = None
        bridge.SESSION.close()
        bridge.SESSION, bridge.UNFINISHED = None, True      # which is how the app starts the engine then
        for name in ("CAR_PROGRAM", "PROGRAM"):
            patch = mock.patch.object(live, name, "flash-program/not-there.bin")
            patch.start()
            self.addCleanup(patch.stop)
        self.assertTrue(self.do("ping")[0]["engine"]["flash_program_problem"]["turn_on"])
        self.ecu.log.clear()

    def assertFinished(self, got, calibration: bytes):
        self.assertTrue(got["flashed"]["restarted"])
        self.assertEqual(got["session"], {"busy": False, "unfinished": False, "staged": False})
        self.assertEqual(bytes(self.ecu.flash[0x8000:0x10000]), calibration)
        self.assertFalse(any(m[3] in (0x27, 0x34) for m in self.ecu.log), "nothing is unlocked or loaded for it")

    def test_the_copy_in_the_ecu_finishes_it(self):
        got, _ = self.do("recover")
        with open(os.path.join(self.dir, self.staged["file"]), "rb") as f:
            self.assertFinished(got, f.read())
        self.assertEqual(got["flashed"]["crc"], self.staged["crc"])

    def test_a_backup_finishes_it(self):
        self.ecu.flash[0xE0100] ^= 1
        self.ecu.kernel.m.mem_write(0xE0000, bytes(self.ecu.flash[0xE0000:0xF0000]))
        self.assertEqual(self.do("recover")[1]["message"], "the copy in the ECU is not usable either")
        backup = next(os.path.join(self.dir, f) for f in os.listdir(self.dir) if f.endswith(".before.sa3.bin"))
        self.assertFinished(self.do("recover", image=backup)[0], ECU[0x8000:0x10000])

    def test_only_over_a_cable_that_has_the_speed_for_it(self):
        x3, self.ecu.cable = self.ecu.cable, sim.SerialPort(self.ecu, "elm327")
        self.named(self.ecu.cable)
        got, error = self.do("recover")
        self.assertRegex(error["message"], "^Samson does not flash over")
        self.assertTrue(got["session"]["unfinished"])
        self.ecu.cable = x3
        self.assertFalse(self.do("recover")[0]["session"]["unfinished"])

    def test_an_ecu_that_has_a_whole_calibration_again(self):
        """Somebody else finished it, or its chip was written on the bench."""
        self.do("recover")
        bridge.UNFINISHED = True
        got, error = self.do("recover")
        self.assertEqual((error, got["session"]["unfinished"]), (None, False))

    def test_a_new_write_still_needs_the_program(self):
        self.do("recover")
        for command, args in (("dump", {"path": os.path.join(self.dir, "x.bin")}), ("flash-stage", {"path": self.dump, "edits": [EDIT]})):
            self.assertEqual(self.do(command, **args)[1]["message"], "reading a whole ECU and writing to one are turned off")


if __name__ == "__main__":
    unittest.main()
