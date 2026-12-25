"""Tests of the commands that work with the ECU, against the simulated cable and ECU. No hardware. What they need is
in test_live.py.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

from pcm_tuner import bridge, dtc, formats, image, tabledefs
from tests.dumps import path, read
from tests.test_live import CAN, READY, WHY, LiveCase

if CAN:
    from tests.test_live import CAR, DUMP, ECONOMY, STOCK

ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CELL = dict(table="spark_main", row=20, col=5)


def value(img: bytes) -> float:
    t = next(t for t in tabledefs.resolve(img)[0] if t.d.name == CELL["table"])
    return formats.decode(t.d.encoding, image.u16(img, t.words[CELL["row"] * t.d.cols + CELL["col"]][0]))


class Commands(LiveCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.dump = os.path.join(self.dir, "djtf.bin")
        with open(self.dump, "wb") as f:
            f.write(DUMP)
        self.events: list[dict] = []
        original = bridge.EM.emit

        def emit(obj):
            self.events.append(obj)
            if bridge.EM.run is not None:
                bridge.EM.run.append(obj | {"ts": 0})
        bridge.EM.emit = emit
        self.addCleanup(setattr, bridge.EM, "emit", original)
        self.addCleanup(setattr, bridge, "SESSION", None)
        self.addCleanup(setattr, bridge, "UNFINISHED", False)

    def do(self, cmd, **args):
        """(result values by key, error event or None)"""
        self.events.clear()
        ok = bridge.COMMANDS[cmd](1, args)
        error = next((e for e in self.events if e["type"] == "error"), None)
        self.assertEqual(ok, error is None, error)
        return {e["key"]: e["value"] for e in self.events if e["type"] == "result"}, error

    def stage(self, new=38.5, **kw):
        args = dict(path=self.dump, edits=[CELL | {"original": 40.0, "value": new}]) | kw
        return self.do("flash-stage", **args)

    def files(self, end: str) -> list[str]:
        return sorted(f for f in os.listdir(self.dir) if f.endswith(end))

    def content(self, name: str) -> bytes:
        with open(os.path.join(self.dir, name), "rb") as f:
            return f.read()


class Looking(Commands):
    def test_cable_test(self):
        ecu = self.ecu()
        got, _ = self.do("probe-cable")
        self.assertEqual(got["cable_capability"], {"tier": "VPW_4X", "battery": 12.6, "cable": "TOPDON X3", "cant_read": None, "cant_write": None})
        self.assertBack(ecu)
        self.assertFalse(any(m[3] == 0x36 for m in ecu.log), "a cable test must not load anything")

    def test_cable_test_with_the_key_off(self):
        self.ecu(key_on=False)
        got, _ = self.do("probe-cable")
        self.assertEqual(got["cable_capability"]["tier"], "NONE")

    def test_identify(self):
        ecu = self.ecu()
        got, _ = self.do("identify")
        self.assertEqual(got["ecu"]["name"], "DJTF calibration DSRM 01 UESUS AT")
        self.assertEqual(got["session"], {"busy": False, "unfinished": False, "staged": False})
        self.assertBack(ecu)
        report = next(e for e in self.events if e["type"] == "done")["reportMarkdown"]
        vin = got["ecu"]["vin"]
        self.assertIn(vin[-6:], report)
        self.assertNotIn(vin, report)                # the full VIN stays on this computer
        self.assertIn("6c fe f0 28 00", report)      # and the wire log is in there

    def test_a_report_can_be_shared(self):
        """No unlock codes, and no more of the VIN and serial than the last digits, even if the ECU lets
        its ID page be read by address."""
        ecu = self.ecu(id_answers=True)
        with contextlib.redirect_stdout(io.StringIO()) as printed:        # becomes part of the log in the app
            got, _ = self.do("identify")
        text = printed.getvalue() + next(e for e in self.events if e["type"] == "done")["reportMarkdown"]
        text += "".join(e["payload"] for e in self.events if e["type"] == "wire")
        vin, serial = got["ecu"]["vin"].encode(), got["ecu"]["serial"].encode()
        self.assertIn(b"\x6c\x10\xf0\x23\x00\x40\x56\x01", ecu.log)
        key = next(m for m in ecu.log if m[3:5] == b"\x27\x02")
        for secret in (b"\x67\x01" + ecu.seed.to_bytes(2, "big"), key[3:], *(vin[i:i + 4] for i in range(0, 16, 4))):
            self.assertNotIn(secret.hex(" "), text)
        for secret in (vin, serial):
            self.assertNotIn(secret.decode(), text)

    def test_what_the_ecu_was_made_for(self):
        self.ecu()
        got, _ = self.do("identify")
        self.assertEqual((got["ecu"]["ecu_id"], got["ecu"]["vehicle"]), ("DJTF", "2001 Isuzu Rodeo, automatic"))

    def test_full_read(self):
        ecu, new = self.ecu(), os.path.join(self.dir, "new.bin")
        got, _ = self.do("dump", path=new)
        self.assertEqual(self.content("new.bin"), CAR)
        self.assertEqual((got["dump_saved"]["file"], got["dump_saved"]["checksum_ok"]), ("new.bin", True))
        self.assertFalse(os.stat(new).st_mode & stat.S_IWUSR, "a golden dump must be read-only")
        self.assertBack(ecu)
        said = len(ecu.log)
        _, error = self.do("dump", path=new)         # a second read must not replace it
        self.assertEqual(error["message"], "there already is a file named new.bin")
        self.assertEqual(len(ecu.log), said, "it should not even have connected")

    def test_backup_and_check(self):
        self.ecu()
        got, _ = self.do("backup", path=os.path.join(self.dir, "cal.bin"))
        self.assertEqual(self.content("cal.bin"), STOCK)
        self.assertEqual(got["backup_saved"]["crc"], "0x942B8872")       # as the ECU itself computed it
        self.assertEqual(self.do("readback", path=os.path.join(self.dir, "cal.bin"))[0]["readback"]["same"], True)
        self.assertEqual(self.do("readback", path=path("DJTF-tune.sa3.bin"))[0]["readback"]["same"], False)


class Writing(Commands):
    def test_a_tune_from_edit_to_car(self):
        """Made on the July dump, which is older than the crank fix. The fix has to survive."""
        ecu = self.ecu()
        got, _ = self.stage()
        staged = got["staged"]
        self.assertEqual((staged["changed_bytes"], staged["kept_bytes"], staged["reset_cells"]), (4, 2, 0))
        self.assertEqual(self.calibration(ecu), STOCK)
        self.assertEqual(self.content(staged["backup"]), STOCK)
        got, _ = self.do("flash-commit", crc=staged["crc"])
        self.assertEqual(got["flashed"], {"crc": staged["crc"], "restarted": True, "name": "DJTF calibration DSRM 01 UESUS AT"})
        self.assertBack(ecu)
        now = bytes(ecu.flash)
        self.assertEqual(value(now), 38.5)
        self.assertEqual((now[0x85AC], now[0x9350]), (0, 0), "the crank fix is gone")
        self.assertTrue(image.sums_ok(now))
        self.assertEqual(self.content(staged["file"]), self.calibration(ecu))
        self.assertEqual(sum(a != b for a, b in zip(now[:0xE0000], CAR[:0xE0000])), 4)
        report = self.content(self.files(".flash.md")[0]).decode()
        self.assertNotIn(self.dir, report, "a report must not say where the files are on this computer")
        for step in ("Backing up", "Copy verified", "Calibration verified in the ECU", "restarted"):
            self.assertIn(step, report)

    def test_a_dump_from_another_ecu(self):
        ecu = self.ecu()
        _, error = self.stage(path=path("DNYY.bin"))
        self.assertEqual(error["message"], "the open dump is from another ECU")
        self.assertEqual(ecu.erased, [])
        self.assertBack(ecu)

    def flash(self, *edits):
        got, _ = self.do("flash-stage", path=self.dump, edits=[dict(zip(("table", "row", "col", "value"), e)) for e in edits])
        self.do("flash-commit", crc=got["staged"]["crc"])
        return got["staged"]

    def test_the_second_tune_replaces_the_first(self):
        """Edit, flash, drive, edit again: what the app shows is what the ECU gets, also for a cell that
        was flashed before and has been reset since. What it does not show stays."""
        ecu = self.ecu()
        first = self.flash(("spark_main", 20, 5, 38.5), ("spark_main", 20, 6, 37.0), ("P0724", 0, 0, 0))
        self.assertEqual((first["kept_bytes"], first["reset_cells"], first["reset_in"]), (2, 0, []))
        second = self.flash(("spark_main", 20, 6, 36.0), ("spark_main", 21, 5, 39.0))
        self.assertEqual((second["kept_bytes"], second["reset_cells"], second["reset_in"]), (2, 2, ["Main timing", "P0724"]))
        want = image.build(DUMP, [dict(table="spark_main", row=r, col=c, value=v) for r, c, v in ((20, 6, 36.0), (21, 5, 39.0))]).data
        now = bytes(ecu.flash)
        differ = {a & ~1 for a in range(0x8000, 0x10000) if now[a] != want[a]}
        self.assertEqual(differ, {0x85AC, 0x9350})       # only the crank fix, which brings its own correction
        self.assertEqual((now[0x85AC], now[0x9350]), (0, 0))
        self.assertTrue(image.sums_ok(now))

    def test_many_flashes_use_one_checksum_word(self):
        ecu = self.ecu()
        for value in (38.5, 38.0, 37.5):
            self.flash(("spark_main", 20, 5, value))
        cell = next(t for t in tabledefs.resolve(CAR)[0] if t.d.name == "spark_main").words[20 * 18 + 5][0]
        self.assertEqual({a & ~1 for a in range(0x8000, 0x10000) if ecu.flash[a] != CAR[a]}, {cell, 0x934C})

    def test_other_software_in_the_ecu_is_noticed(self):
        for at, message in ((0x24210, "software"), (0x12345, "calibration")):
            with self.subTest(message):
                flash = bytearray(CAR)
                if at == 0x24210:
                    flash[0x24700] ^= 1
                else:
                    flash[at & ~1] ^= 1
                    flash[(at & ~1) + 2] ^= 1
                ecu = self.ecu(bytes(flash))
                _, error = self.stage()
                self.assertEqual(error["message"], f"the ECU's {message} is not the one in the open dump")
                self.assertEqual(ecu.erased, [])
                self.assertBack(ecu)

    def test_trouble_codes_travel_with_the_tune(self):
        ecu = self.ecu()
        got, _ = self.stage(edits=[{"table": "P0724", "row": 0, "col": 0, "original": 1, "value": 0}])
        self.do("flash-commit", crc=got["staged"]["crc"])
        self.assertFalse(next(c for c in dtc.enumerate_dtcs(bytes(ecu.flash)) if c.pcode == 0x0724).on)
        _, error = self.stage(edits=[{"table": "P0724", "row": 0, "col": 0, "original": 1, "value": 0}])
        self.assertEqual(error["message"], "the ECU already has exactly this calibration")

    def test_putting_a_calibration_back(self):
        for source in ("DJTF.sa3.bin", "DJTF.bin"):
            with self.subTest(source):
                ecu = self.ecu(image.with_sa3(CAR, ECONOMY))
                got, _ = self.do("flash-stage", path=self.dump, image=path(source))
                self.assertEqual(got["staged"]["restoring"], source)
                self.do("flash-commit", crc=got["staged"]["crc"])
                want = read(source)
                self.assertEqual(self.calibration(ecu), want if len(want) == 0x8000 else want[0x8000:0x10000])
                self.assertBack(ecu)
        self.assertEqual(len(self.files(".before.sa3.bin")), 2)      # even within the same second

    def test_a_backup_that_does_not_fit(self):
        ecu, other = self.ecu(), os.path.join(self.dir, "other.bin")
        with open(other, "wb") as f:
            f.write(read("DNYY.bin")[0x8000:0x10000])
        _, error = self.do("flash-stage", path=self.dump, image=other)
        self.assertEqual(error["message"], "the file other.bin does not fit this ECU")
        self.assertEqual(ecu.erased, [])

    def test_nothing_to_write(self):
        ecu = self.ecu()
        _, error = self.do("flash-stage", path=self.dump, image=path("DJTF.sa3.bin"))
        self.assertEqual(error["message"], "the ECU already has exactly this calibration")
        self.assertBack(ecu)

    def test_only_what_was_agreed_to_is_written(self):
        ecu = self.ecu()
        self.assertEqual(self.do("flash-commit", crc="0x0")[1]["message"], "nothing is ready to write")
        self.stage()
        _, error = self.do("flash-commit", crc="0x00000000")
        self.assertEqual(error["message"], "what is ready to write is not what was agreed to")
        self.assertEqual(self.calibration(ecu), STOCK)

    def test_walking_away_after_staging(self):
        ecu = self.ecu()
        self.stage()
        self.assertIsNotNone(ecu.kernel)
        self.do("disconnect")
        self.assertEqual(self.calibration(ecu), STOCK)
        self.assertBack(ecu)

    def test_low_battery_is_reported(self):
        ecu = self.ecu()
        ecu.cable.millivolts = 11400
        self.assertEqual(self.stage()[0]["staged"]["battery"], 11.4)


class Rescue(Commands):
    def fail_the_write(self):
        ecu = self.ecu()
        got, _ = self.stage()
        ecu.fail_programs_at = 0xF000
        result, error = self.do("flash-commit", crc=got["staged"]["crc"])
        self.assertEqual(error["message"], "the write is not finished")
        self.assertEqual(result["session"], {"busy": True, "unfinished": True, "staged": True})
        self.assertIsNotNone(ecu.kernel)
        ecu.fail_programs_at = None
        return ecu, got["staged"]

    def test_finish_the_write(self):
        ecu, staged = self.fail_the_write()
        got, _ = self.do("recover")
        self.assertEqual((got["flashed"]["crc"], got["flashed"]["restarted"]), (staged["crc"], True))
        self.assertEqual(self.calibration(ecu), self.content(staged["file"]))
        self.assertEqual(got["session"], {"busy": False, "unfinished": False, "staged": False})
        self.assertBack(ecu)

    def test_finish_after_the_app_was_restarted(self):
        ecu, staged = self.fail_the_write()
        bridge.SESSION.close()                       # what the worker does when the app goes away
        bridge.SESSION = None
        got, error = self.do("identify")
        self.assertEqual(error["message"], "the write is not finished")
        self.assertTrue(got["session"]["unfinished"])
        self.assertIsNotNone(ecu.kernel)
        self.do("recover")
        self.assertEqual(self.calibration(ecu), self.content(staged["file"]))
        self.assertBack(ecu)

    def test_the_warning_stays_until_the_ecu_proves_it_wrong(self):
        """The cable is out when the user chooses Finish the write, or the ECU does not hear it. The app must not look as if
        all were well then, and must not tell anybody to take the ECU's power away."""
        ecu, staged = self.fail_the_write()

        def unplugged(on):
            ecu.cable.unplugged = on

        def not_heard(on):
            ecu.cable.on_reply = (lambda _m: None) if on else None
        for trouble in (unplugged, not_heard):
            trouble(True)
            for cmd in ("recover", "identify", "disconnect"):
                with self.subTest(trouble.__name__, cmd=cmd):
                    got, error = self.do(cmd)
                    self.assertEqual(got["session"], {"busy": False, "unfinished": True, "staged": False})
                    self.assertNotRegex(f"{error['why']} {error['fix']}", "disconnect the battery|key off")
            trouble(False)
        self.assertIsNotNone(ecu.kernel)
        got, _ = self.do("recover")
        self.assertEqual(got["session"], {"busy": False, "unfinished": False, "staged": False})
        self.assertEqual(self.calibration(ecu), self.content(staged["file"]))
        self.assertBack(ecu)

    def test_the_app_or_the_engine_started_again(self):
        """The app remembers it and starts the engine with it. It ends when an ECU has shown that its calibration is whole."""
        ecu, _ = self.fail_the_write()
        bridge.SESSION.close()
        bridge.SESSION, bridge.UNFINISHED = None, True
        self.assertTrue(self.do("ping")[0]["session"]["unfinished"])
        self.do("recover")
        self.assertNotIn("session", self.do("ping")[0])
        bridge.UNFINISHED = True                     # this time the chip was written on the bench meanwhile
        ecu.key_on = False
        got, error = self.do("identify")
        self.assertTrue(got["session"]["unfinished"])
        self.assertIn("Leave the key on", error["fix"])
        ecu.key_on = True
        self.assertFalse(self.do("identify")[0]["session"]["unfinished"])
        self.assertBack(ecu)

    def test_whoever_chooses_finish_the_write_needs_it(self):
        """Whatever the engine remembers."""
        ecu = self.ecu()
        ecu.cable.unplugged = True
        self.assertFalse(self.do("identify")[0]["session"]["unfinished"])
        self.assertTrue(self.do("recover")[0]["session"]["unfinished"])
        self.assertTrue(self.do("identify")[0]["session"]["unfinished"])

    def test_an_ecu_that_started_on_its_calibration_has_one(self):
        """Even if nothing else works then: its own software has answered."""
        ecu = self.ecu()
        ecu.not_ready_for_4x, bridge.UNFINISHED = True, True
        got, error = self.do("backup", path=os.path.join(self.dir, "x.bin"))
        self.assertEqual((error["message"], got["session"]["unfinished"]), ("the ECU is not ready for high speed", False))

    def test_a_program_that_is_found_running_and_then_lost(self):
        """Nobody has seen its calibration yet, so it counts as unfinished."""
        ecu, _ = self.fail_the_write()
        bridge.SESSION.close()
        bridge.SESSION, bridge.UNFINISHED = None, False
        ecu.cable.on_reply = lambda m: None if m[3:5] == b"\x7D\x01" else m
        got, error = self.do("identify")
        self.assertEqual((error["message"], got["session"]["unfinished"]), ("the ECU stopped answering", True))
        self.assertIn("Leave the key on", error["fix"])
        ecu.cable.on_reply = None
        self.assertFalse(self.do("recover")[0]["session"]["unfinished"])
        self.assertBack(ecu)

    def test_nothing_else_runs_until_it_is_finished(self):
        ecu, _ = self.fail_the_write()
        for cmd, args in (("identify", {}), ("dump", {"path": os.path.join(self.dir, "x.bin")}), ("disconnect", {}),
                          ("flash-stage", {"path": self.dump, "edits": [CELL | {"original": 40.0, "value": 30}]})):
            _, error = self.do(cmd, **args)
            self.assertEqual(error["message"], "the write is not finished", cmd)
            self.assertIsNotNone(ecu.kernel, cmd)

    def test_finish_from_a_backup(self):
        ecu, _ = self.fail_the_write()
        ecu.flash[0xE0100] ^= 1
        ecu.kernel.m.mem_write(0xE0000, bytes(ecu.flash[0xE0000:0xF0000]))
        _, error = self.do("recover")
        self.assertIn("choose a 32 KB backup", error["fix"])
        self.assertIsNotNone(ecu.kernel)
        self.do("recover", image=path("DJTF.sa3.bin"))
        self.assertEqual(self.calibration(ecu), STOCK)
        self.assertBack(ecu)


@unittest.skipUnless(READY, WHY)
class Worker(unittest.TestCase):
    """The worker as its own process, the way the app runs it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.put("flash.bin", CAR)
        self.put("djtf.bin", DUMP)
        self.p = subprocess.Popen([sys.executable, "-W", "ignore", "-m", "pcm_tuner.sim", self.dir], cwd=ENGINE, text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (self.p.kill(), self.p.wait(), self.p.stdin.close(), self.p.stdout.close()))

    def put(self, name, data=b""):
        with open(os.path.join(self.dir, name), "wb") as f:
            f.write(data)

    def send(self, cmd, **args):
        self.p.stdin.write(json.dumps({"id": cmd, "cmd": cmd, "args": args}) + "\n")
        self.p.stdin.flush()

    def until(self, want):
        for line in self.p.stdout:
            event = json.loads(line)                 # every line is JSON, whatever the cable code prints
            if want(event):
                return event
        self.fail("the worker ended early")

    def ack(self, cmd):
        return self.until(lambda e: e["type"] == "ack" and e["id"] == cmd)["ok"]

    def ecu(self) -> dict:
        self.p.wait(30)
        with open(os.path.join(self.dir, "ecu.json")) as f:
            return json.load(f)

    def flash(self) -> bytes:
        with open(os.path.join(self.dir, "flash.bin"), "rb") as f:
            return f.read()

    def test_stopping_a_read(self):
        self.put("slow", b"2")
        self.send("dump", path=os.path.join(self.dir, "new.bin"))
        self.until(lambda e: e["type"] == "progress" and e["phase"] == "dump")
        self.send("abort")
        self.assertEqual(self.until(lambda e: e["type"] == "error")["message"], "stopped")
        self.assertFalse(self.ack("dump"))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "new.bin")))
        os.remove(os.path.join(self.dir, "slow"))
        self.send("identify")                        # the same worker goes on
        self.assertTrue(self.ack("identify"))
        self.p.stdin.close()
        self.assertTrue(self.ecu()["own_software"])

    def test_a_stop_that_comes_before_the_engine_is_up(self):
        """Everything is sent before it has started, so it reads all of it at once."""
        new = os.path.join(self.dir, "new.bin")
        for i in range(3):
            self.send("backup", path=new)
            self.send("abort")
        self.send("identify")
        self.assertEqual([self.ack("backup") for _ in range(3)], [False] * 3)
        self.assertTrue(self.ack("identify"), "sent after the stop, so it runs")
        self.assertFalse(os.path.exists(new))

    def test_the_app_disappears_during_a_read(self):
        self.put("slow", b"2")
        self.send("dump", path=os.path.join(self.dir, "new.bin"))
        self.until(lambda e: e["type"] == "progress" and e["phase"] == "dump")
        self.p.stdin.close()
        self.p.stdout.close()
        self.assertEqual({k: self.ecu()[k] for k in ("own_software", "bricked")}, {"own_software": True, "bricked": False})

    def test_the_app_disappears_during_the_write(self):
        self.send("flash-stage", path=os.path.join(self.dir, "djtf.bin"), edits=[CELL | {"original": 40.0, "value": 38.5}])
        staged = self.until(lambda e: e.get("key") == "staged")["value"]
        self.assertTrue(self.ack("flash-stage"))
        self.put("slow", b"2")
        self.send("flash-commit", crc=staged["crc"])
        self.until(lambda e: e["type"] == "phase" and e["phase"] == "commit" and e["message"].startswith("Writing"))
        self.p.stdin.close()
        self.p.stdout.close()
        ecu = self.ecu()
        self.assertTrue(ecu["own_software"])
        self.assertFalse(ecu["bricked"])
        self.assertEqual(value(self.flash()), 38.5)
        self.assertTrue(image.sums_ok(self.flash()))


if __name__ == "__main__":
    unittest.main()
