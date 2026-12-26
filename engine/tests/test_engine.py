"""Tests that run anywhere: on a made-up ECU, without a cable, a read of a real ECU or the flash program."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from pcm_tuner import bridge, dtc, formats, image, layouts, live, tabledefs
from tests import made_up_ecu
from tests.test_flash_program import FlashingIsOff

HERE = os.path.dirname(os.path.abspath(__file__))
ECU = made_up_ecu.build()
CABLE = importlib.util.find_spec("usb") is not None
SIMULATOR = CABLE and all(importlib.util.find_spec(m) for m in ("serial", "unicorn"))


class Offline(unittest.TestCase):
    """The engine as its own process, the way the app runs it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.dump = self.save("ecu.bin", ECU)

    def save(self, name: str, data: bytes) -> str:
        path = os.path.join(self.dir, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def talk(self, *lines, start=("-m", "pcm_tuner.bridge")) -> list[dict]:
        sent = "".join((line if isinstance(line, str) else json.dumps(line, ensure_ascii=False)) + "\n" for line in lines)
        p = subprocess.run([sys.executable, *start], cwd=os.path.dirname(HERE), input=sent, encoding="utf-8",
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        return [json.loads(line) for line in p.stdout.splitlines()]

    def ask(self, cmd: str, **args):
        """(result, error message) of one command."""
        events = self.talk({"id": 1, "cmd": cmd, "args": args})
        error = next((e["message"] for e in events if e["type"] == "error"), None)
        self.assertEqual(events[-1], {"type": "ack", "id": 1, "ok": error is None, "ts": events[-1]["ts"]})
        return next((e["value"] for e in events if e["type"] == "result"), None), error

    def build(self, *edits, dump=None):
        return self.ask("build-image", baseline=dump or self.dump, out_dir=self.dir,
                        edits=[dict(zip(("table", "row", "col", "value"), e)) for e in edits])

    def test_what_is_missing_is_named(self):
        """And the engine still starts, because dumps need none of it."""
        for package in ("usb", "serial"):
            start = ("-c", f"import sys; sys.modules[{package!r}] = None; from pcm_tuner import bridge; bridge.main()")
            engine = next(e["value"] for e in self.talk({"id": 1, "cmd": "ping"}, start=start) if e.get("key") == "engine")
            self.assertTrue(engine["driver_problem"])
            self.assertIsNone(engine["libusb"])

    def test_a_folder_may_have_any_name(self):
        """The app sends it in UTF-8, and Windows would take it for something else."""
        os.mkdir(os.path.join(self.dir, "José's ECU 車"))
        path = self.save(os.path.join("José's ECU 車", "é.bin"), ECU)
        dump, error = self.ask("locate", path=path)
        self.assertEqual((dump and dump["path"], error), (path, None))

    def test_everything_is_found_in_an_ecu_nobody_has_seen(self):
        dump, _ = self.ask("locate", path=self.dump)
        self.assertEqual((len(dump["tables"]), dump["missing"], dump["damage"], dump["build_blocker"]), (len(tabledefs.DEFS), [], None, None))
        self.assertEqual((dump["ecu_id"], dump["vehicle"], dump["software"], dump["known"], dump["manual"]),
                         ("MADE", "2002 Isuzu Rodeo, automatic", "SWIMADEUP0", False, False))
        self.assertEqual({c["name"] for c in dump["codes"] if not c["on"]}, {f"P{c:04X}" for c in made_up_ecu.CODES_OFF})
        self.assertEqual(len(dump["codes"]), len(made_up_ecu.CODES_ON + made_up_ecu.CODES_OFF))
        for t in dump["tables"]:
            ends = t["cells"][0][0], t["cells"][-1][-1]
            for got, want in zip(ends, made_up_ecu.VALUES[t["name"]]):
                self.assertAlmostEqual(got, want, delta=t["step"], msg=t["name"])

    def test_a_tune(self):
        built, _ = self.build(("spark_main", 20, 5, 30), ("maf", 32, 0, 100), ("P0724", 0, 0, 0))
        self.assertEqual(built["changed_cells"], 3)
        with open(built["full"]["path"], "rb") as f:
            full = f.read()
        with open(built["sa3"]["path"], "rb") as f:
            self.assertEqual(f.read(), full[0x8000:0x10000])
        self.assertTrue(image.sums_ok(full))
        at = {t.d.name: t.words for t in tabledefs.resolve(ECU)[0]}
        code = next(c for c in dtc.enumerate_dtcs(ECU) if c.pcode == 0x0724)
        # 4864 Hz ends the first piece of the airflow curve and starts the second, so it is in two places.
        want = {*at["spark_main"][20 * 18 + 5], *at["maf"][32], *code.addrs, tabledefs.find_comp_slot(ECU)}
        self.assertEqual({a & ~1 for a in range(len(ECU)) if full[a] != ECU[a]}, want)
        self.assertEqual(formats.decode("s16_128", image.u16(full, at["spark_main"][20 * 18 + 5][0])), 30)

    def test_what_is_refused(self):
        broken = bytearray(ECU)
        broken[0x9000] ^= 1
        for edit, dump, message in ((("spark_main", 0, 0, 90), None, "outside 0 to 50"), (("P0601", 0, 0, 0), None, "can't be switched off"),
                                    (("P0410", 0, 0, 1), None, "can't be switched on here"), (("nothing", 0, 0, 1), None, "not verified"),
                                    (("maf", 0, 0, 1), self.save("broken.bin", broken), "fails the ECU's own checksum")):
            with self.subTest(edit):
                self.assertIn(message, self.build(edit, dump=dump)[1])
        self.assertIn("not a full 1 MB dump", self.ask("locate", path=self.save("short.bin", ECU[:1000]))[1])

    def test_a_read_of_only_the_calibration(self):
        """Nobody has seen its software in a full read, so there is not much to show. test_adapters.py reads one."""
        path = self.save("ecu.cal.bin", ECU[0x8000:0x20000])
        dump, _ = self.ask("locate", path=path)
        self.assertEqual((dump["only_calibration"], dump["vehicle"], dump["software"], dump["damage"], dump["tables"], dump["codes"]),
                         (True, "2002 Isuzu Rodeo, automatic", "SWIMADEUP0", None, [], []))
        self.assertIn("has not seen this ECU's software version", dump["build_blocker"])
        self.assertIn("is not verified", self.build(("spark_main", 20, 5, 30), dump=path)[1])

    def test_its_calibration_once_the_software_is_known(self):
        edits = [dict(table=name, row=0, col=0, value=value) for name, value in (("spark_main", 9), ("P0420", 0), ("rear_o2", 200))]
        path, full = self.save("ecu.cal.bin", ECU[0x8000:0x20000]), image.build(ECU, edits, responsible=True)
        self.assertRaisesRegex(image.Problem, "switches emissions codes off: P0420", image.build, ECU, edits)
        with mock.patch.dict(layouts.KNOWN, SWIMADEUP0=made_up_ecu.layout(ECU)):
            dump = image.read_dump(path)
            self.assertIsNone(image.damage(dump.data))
            self.assertEqual(tabledefs.resolve(dump.data), tabledefs.resolve(ECU))
            self.assertEqual(dtc.enumerate_dtcs(dump.data), dtc.enumerate_dtcs(ECU))
            self.assertEqual(image.build(dump.data, edits, responsible=True).sa3, full.sa3)

    def test_half_a_read_is_noticed(self):
        half = b"".join(ECU[a & ~0x1000:(a & ~0x1000) + 0x100] for a in range(0, len(ECU), 0x100))
        dump, _ = self.ask("locate", path=self.save("half.bin", half))
        self.assertEqual(dump["damage"]["message"], "half of this read is missing")

    def test_bench_byte_order(self):
        a, b = (self.ask("locate", path=p)[0] for p in (self.dump, self.save("bench.bin", image.swap(ECU))))
        self.assertEqual((a["order"], b["order"], a["sha256"]), ("cpu", "swapped", b["sha256"]))

    def test_a_bad_line_does_not_stop_it(self):
        events = self.talk("no json", {"id": 1, "cmd": "make tea"}, {"id": 2, "cmd": "locate", "args": {"path": self.dump}})
        self.assertEqual([e["ok"] for e in events if e["type"] == "ack"], [False, True])
        self.assertEqual(sum(e["type"] == "error" for e in events), 2)


class Definitions(unittest.TestCase):
    def test_every_piece_of_a_curve_has_its_axis_record(self):
        for d in tabledefs.DEFS:
            if d.cells:
                self.assertEqual(len(d.cells), d.rows * d.cols, d.name)
            elif not (d.row_axis and d.col_axis):
                self.assertEqual(len(d.hdr), len((d.row_axis or d.col_axis).records), d.name)

    def test_a_number_that_is_not_edited_stays_as_it_is(self):
        for name in formats.ENCODINGS:
            for raw in range(0, 0x10000, 13):
                self.assertEqual(formats.encode(name, formats.decode(name, raw)), raw, name)


@unittest.skipUnless(CABLE, "needs pyusb")
class Frames(unittest.TestCase):
    """What the X3 gets to see. A wrong bit in a frame's CRC, and it says nothing."""

    def test_the_crc_of_captured_frames(self):
        from pcm_tuner import transport  # noqa: F401  (makes the driver's modules available)
        from x3_crc import crc_for
        with open(os.path.join(HERE, "x3_crc_testvecs.json")) as f:
            frames = [bytes.fromhex(h) for h in json.load(f)]
        for frame in frames:
            self.assertEqual(crc_for(frame[:-4]).to_bytes(4, "little"), frame[-4:], len(frame))

    def test_the_frames_are_the_ones_that_worked(self):
        """The fingerprint is of the same frames from the driver that wrote a car."""
        from pcm_tuner.transport import X3Channel
        from topdon_x3_driver import X3Session, build_frame
        ch = X3Channel()
        self.assertEqual(ch.build_connect(10400), X3Channel._CONNECT_BASE)
        frames = [ch.build_connect(10400), ch.build_data_rate_switch(41600), ch.build_data_rate_switch(10400), ch.build_pass_filter(b"\x6C\xF1\x10")]
        frames += [ch.build_read_msgs(n, ms) for n, ms in ((6, 1000), (8, 100), (32, 250))]
        frames += [ch.build_write_msgs(bytes(range(200 - n, 200))) for n in range(4, 78)]
        frames += [build_frame(tag, *cmd) for tag in X3Session.CAPTURED_TAG_POOL for cmd in ((0, 0x0B), (1, 3))]
        self.assertEqual(hashlib.sha256(b"".join(frames)).hexdigest(), "60f30719888504653656ec852ac61bed205d62a5c5efeb38ccb15ca88f810516")


OFF = "reading a whole ECU and writing to one are turned off"


@unittest.skipUnless(SIMULATOR, "needs pyusb, pyserial and unicorn")
class WhileFlashingIsOff(FlashingIsOff, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from pcm_tuner import sim
        plugged = sim.plugged_in(ECU)
        self.ecu = plugged.__enter__()
        self.addCleanup(plugged.__exit__, None, None, None)
        self.addCleanup(setattr, bridge, "TESTED", None)
        self.events: list[dict] = []
        self.addCleanup(setattr, bridge.EM, "emit", bridge.EM.emit)
        bridge.EM.emit = self.events.append

    def do(self, cmd: str, **args) -> dict:
        self.events.clear()
        with redirect_stdout(io.StringIO()):
            bridge.COMMANDS[cmd](1, args)
        return {e["key"]: e["value"] for e in self.events if e["type"] == "result"}

    def test_the_cable_can_be_tested(self):
        found = self.do("probe-cable")["cable_capability"]
        self.assertEqual((found["tier"], found["cable"], found["battery"]), ("VPW_4X", "TOPDON X3", 12.6))
        self.assertEqual((found["cant_read"]["message"], found["cant_write"]["message"]), (OFF, OFF))
        self.assertFalse(any(m[3] == 0x36 for m in self.ecu.log), "a cable test must not load anything")

    def test_the_ecu_can_be_identified(self):
        """By asking its own software. test_adapters.py has more about that."""
        self.assertEqual(self.do("identify")["ecu"]["name"], image.identity(ECU).name)
        self.assertFalse(any(m[3] in (0x27, 0x34, 0x36) for m in self.ecu.log), "nothing is unlocked or loaded")

    def test_nothing_else_is_tried(self):
        for cmd, args in (("dump", {"path": os.path.join(HERE, "not-there.bin")}), ("backup", {"path": os.path.join(HERE, "not-there.bin")})):
            self.do(cmd, **args)
            self.assertEqual([e["message"] for e in self.events if e["type"] == "error"], [OFF], cmd)
        self.assertEqual(self.ecu.log, [], "the ECU was not even asked anything")

    def test_the_app_is_told_when_it_starts(self):
        engine = self.do("ping")["engine"]
        self.assertEqual((engine["flash_program_problem"]["message"], engine["flash_program_problem"]["turn_on"]), (OFF, True))
        self.assertFalse(engine["own_program"])
        self.assertIn(engine["driver_problem"], (None, "libusb is missing"))
        self.assertEqual(engine["libusb"] is None, engine["driver_problem"] is not None)

    def test_it_can_be_turned_on_and_off_again(self):
        with tempfile.TemporaryDirectory() as folder:
            file = os.path.join(folder, "all.bin")
            self.do("probe-cable")
            self.ecu.log.clear()
            on = self.do("allow-flashing", on=True)
            self.assertEqual((on["engine"]["flash_program_problem"], on["engine"]["own_program"]), (None, True))
            self.assertEqual(on["cable_capability"], {"tier": "VPW_4X", "battery": 12.6, "cable": "TOPDON X3", "cant_read": None, "cant_write": None})
            self.assertEqual(self.ecu.log, [], "the ECU is not asked anything for that")
            self.assertTrue(self.do("dump", path=file)["dump_saved"]["checksum_ok"])
            with open(file, "rb") as f:
                self.assertEqual(f.read(), ECU)
            self.assertIsNone(self.ecu.kernel, "and it is back on its own software")
        off = self.do("allow-flashing", on=False)
        self.assertEqual((off["engine"]["flash_program_problem"]["message"], off["engine"]["own_program"]), (OFF, False))
        self.assertEqual((off["cable_capability"]["cant_read"]["turn_on"], off["cable_capability"]["cant_write"]["turn_on"]), (True, True))
        self.ecu.log.clear()
        self.test_nothing_else_is_tried()

    def test_only_a_clear_yes_turns_it_on(self):
        for args in ({}, {"on": None}, {"on": 1}, {"on": "true"}, {"on": False}):
            self.assertEqual(self.do("allow-flashing", **args)["engine"]["flash_program_problem"]["message"], OFF, args)

    def test_a_cable_is_only_mentioned_if_one_was_tested(self):
        self.assertNotIn("cable_capability", self.do("allow-flashing", on=True))
        self.do("probe-cable")
        self.ecu.cable.unplugged = True
        self.do("probe-cable")
        self.assertNotIn("cable_capability", self.do("allow-flashing", on=False), "that one is gone")

    def test_a_copy_without_any_flash_program(self):
        with mock.patch.object(live, "OWN_PROGRAM", "flash-program/not-there-either.bin"):
            problem = self.do("allow-flashing", on=True)["engine"]["flash_program_problem"]
        self.assertEqual((problem["message"], problem["turn_on"]), ("a part of Samson is missing: not-there-either.bin", False))


if __name__ == "__main__":
    unittest.main()
