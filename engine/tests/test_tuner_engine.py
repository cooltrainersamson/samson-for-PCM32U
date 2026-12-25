"""Tests of the offline part on reads of real ECUs: tables, tunes, trouble codes, damaged reads. No hardware.

They need the reads that dumps.py lists, and are skipped without them. test_engine.py runs everywhere.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from pcm_tuner import bridge, checksum, dtc, formats, image, layouts, tabledefs
from tests import dumps

DNYY, DSPX, DJTF, DNBN, DLYW = (dumps.path(f"{name}.bin") for name in ("DNYY", "DSPX", "DJTF", "DNBN", "DLYW"))
PATCHED = dumps.path("DNYY-manual.bin")
PARTIAL = dumps.path("partial.bin")                 # 58% of the chip never captured
Y2000 = dumps.path("dead-line.bin")                 # address line A12
GLITCHES = dumps.path("twice.bin")                  # 89 blocks of 256 bytes
DJTF_SA3 = dumps.path("DJTF.sa3.bin")
HEALTHY = (DNYY, DSPX, DJTF, DNBN, PATCHED)         # all in CPU byte order
DPYX, AXIOM, DHYW = (dumps.path(f"{name}.bin") for name in ("DPYX", "axiom", "DHYW"))
EVERY = (*HEALTHY, DLYW, DPYX, AXIOM, DHYW)
SLOW = dumps.path("DNYY-slow.bin")

#: Codes that a manual swap switches off, checked by hand: where DJTF has the first byte of each, and what is in it.
#: DNYY has them 0x50 further on.
BY_HAND = {
    0x0724: (0xF92C, 0xC0), 0x0719: (0xF930, 0xC0), 0x0730: (0xFA84, 0xE0), 0x0748: (0xFBD0, 0xE0), 0x0705: (0xFBD8, 0xC0),
    0x0706: (0xFBDC, 0xC0), 0x0753: (0xFBE4, 0xA0), 0x0751: (0xFBF0, 0xA0), 0x0752: (0xFBF4, 0xA0), 0x0758: (0xFBF8, 0xA0),
    0x0756: (0xFC04, 0xA0), 0x0757: (0xFC08, 0xA0), 0x0742: (0xFC24, 0xA0), 0x0711: (0xFC34, 0xC0), 0x0713: (0xFC38, 0xC0),
    0x0712: (0xFC3C, 0xC0), 0x0723: (0xFC48, 0xA0), 0x0722: (0xFC4C, 0xA0), 0x0218: (0xFC30, 0xC0), 0x1860: (0xFC1C, 0xA0),
}


def read(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def rearranged(img: bytes, inserts: dict[int, int]) -> tuple[bytes, "callable"]:
    """An ECU nobody has seen: `inserts` {address: bytes} pushes everything behind each address further on, up
    to the blank end of that part of the flash, and the software points at the new places. Returns the image
    and a function from old to new addresses."""
    parts = ((0x8000, 0x20000), (0x20000, 0x90000), (0x90000, 0xE0000))
    part = lambda a: next((p for p in parts if p[0] <= a < p[1]), (a, a))
    new = lambda a: a + sum(n for at, n in inserts.items() if part(a)[0] <= at <= a)
    out = bytearray(img)

    def point(at: int) -> None:
        out[at:at + 4] = new(int.from_bytes(img[at:at + 4], "big")).to_bytes(4, "big")
    for a in range(0x20000, 0xD0000, 2):         # instructions with a 32-bit address: (xxx).L and movea.l #
        op = img[a] << 8 | img[a + 1]
        if (op & 0x3F == 0x39 or op & 0xF1FF == 0x207C) and int.from_bytes(img[a + 2:a + 6], "big") < 0xE0000:
            point(a + 2)
    items = tabledefs._ITEMS.search(img, 0x20000, 0xE0000)
    for name in items.groupdict():
        point(items.start(name))
    code = int.from_bytes(dtc._CHECK.search(img, 0x20000)[1], "big")
    while 0x8000 <= int.from_bytes(img[code:code + 4], "big") < 0x20000:
        point(code)
        code += 4
    for lo, hi in parts:
        body = b"".join(b"\xff" * inserts.get(a, 0) + out[a:a + 2] for a in range(lo, hi, 2))
        assert set(body[hi - lo:]) <= {0xFF}, "no room"
        out[lo:hi] = body[:hi - lo]
    return bytes(out), new


@dumps.needed
class EngineCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.events: list[dict] = []
        original = bridge.EM.emit
        bridge.EM.emit = self.events.append
        self.addCleanup(setattr, bridge.EM, "emit", original)

    def run_cmd(self, fn, **args):
        self.events.clear()
        ok = fn(1, args)
        result = next((e["value"] for e in self.events if e["type"] == "result"), None)
        error = next((e["message"] for e in self.events if e["type"] == "error"), None)
        self.assertEqual(ok, error is None)
        self.assertEqual(ok, result is not None)
        return result, error

    def open(self, path, **kw):
        return self.run_cmd(bridge.cmd_locate, path=path, **kw)

    def build(self, path, *edits, **kw):
        return self.run_cmd(bridge.cmd_build_image, baseline=path, out_dir=self.tmp.name,
                            edits=[dict(zip(("table", "row", "col", "value"), e)) for e in edits], **kw)

    def variant(self, src: str, changes: dict[int, int]) -> str:
        """A copy of `src` with some bytes changed."""
        data = bytearray(read(src))
        for addr, byte in changes.items():
            data[addr] = byte
        path = os.path.join(self.tmp.name, "variant.bin")
        with open(path, "wb") as f:
            f.write(data)
        return path

    def cell(self, img: bytes, name: str, row: int, col: int) -> float:
        t = next(t for t in tabledefs.resolve(img)[0] if t.d.name == name)
        values = {formats.decode(t.d.encoding, int.from_bytes(img[a:a + 2], "big"))
                  for a in t.words[row * t.d.cols + col]}
        self.assertEqual(len(values), 1, "the copies of this cell disagree")
        return values.pop()

    def assertClean(self, img: bytes) -> None:
        sums = [checksum.table_sum(img, checksum.parse_ranges(img, at)) for at in checksum.find_checksum_dir(img)]
        self.assertEqual(sums, [0, 0])


class Tables(EngineCase):
    def missing(self, path: str) -> list[str]:
        return sorted(m["title"] for m in self.open(path)[0]["missing"])

    def test_every_table_is_verified_on_every_healthy_dump(self):
        for path in EVERY:
            with self.subTest(os.path.basename(path)):
                dump, _ = self.open(path)
                self.assertEqual((len(dump["tables"]), dump["missing"], dump["damage"], dump["build_blocker"]),
                                 (len(tabledefs.DEFS), [], None, None))

    def test_where_dnyy_has_them(self):
        self.assertEqual({t["name"]: t["addr"] for t in self.open(DNYY)[0]["tables"]}, {
            "maf": 0x82D2, "maf_trim": 0x91EC, "air_model": 0x95DC, "air_model_iat": 0x95B0, "map_model": 0x8844,
            "afr_open": 0xA414, "afr_open_ect": 0xA5F2, "rear_o2": 0xB2C6, "spark_main": 0xBF5C, "spark_ect": 0xC3FC, "spark_iat": 0xC32C,
            "spark_idle": 0xBE3A, "spark_idle_ect": 0xBE64, "pe_afr": 0xA72C, "pe_ect": 0xA860, "pe_throttle": 0xA6FC,
            "pe_delay": 0xA6C4, "pe_skip": 0xA6D4, "pe_rpm": 0xA6C0, "rev_limit": 0xAA52, "speed_limit": 0xAA56,
            "idle_gear": 0x9B14, "idle_load": 0x9B38, "idle_park": 0x9B5C, "inj_flow": 0xA33E, "inj_volts": 0xB690,
            "inj_short": 0xB514})

    def test_an_ecu_nobody_has_seen(self):
        # Something was added between tables that have always been next to each other, and to the software,
        # which now reaches past 0xDF000.
        for path in (DNYY, DSPX, DNBN):
            img = read(path)
            before, codes, slot = {t.d.name: t.words for t in tabledefs.resolve(img)[0]}, dtc.enumerate_dtcs(img), tabledefs.find_comp_slot(img)
            header = lambda name, size=2: before[name][0][0] - size
            routine = lambda a: img.index(b"\x4e\x75", a) + 2
            img, new = rearranged(img, {
                header("maf"): 0x120, header("maf_trim", 4): 0x456, header("pe_rpm", 0): 2, header("pe_skip"): 0x40,
                header("pe_ect"): 0x800, header("spark_idle_ect", 4): 6, header("spark_ect", 4): 0x1002,
                routine(0x20100): 0x2222, routine(0x40000): 0x10, routine(0x90100): 0x10800})
            after = {t.d.name: t.words for t in tabledefs.resolve(img)[0]}
            self.assertEqual(set(after), {d.name for d in tabledefs.DEFS})
            for name, words in before.items():
                self.assertEqual(after[name], tuple(tuple(new(a) for a in at) for at in words), name)
            self.assertEqual([(c.pcode, c.addrs, c.on) for c in dtc.enumerate_dtcs(img)],
                             [(c.pcode, tuple(new(a) for a in c.addrs), c.on) for c in codes])
            self.assertGreater(max(a for c in codes for a in c.addrs) + 0x1DC0, 0x10000, "some are in the second sector now")
            self.assertEqual(tabledefs.find_comp_slot(img), new(slot))
            self.assertEqual(tabledefs.is_manual(img), path == DSPX)
            self.assertGreater(tabledefs._ITEMS.search(img, 0x20000).start(), 0xD0000)

    def test_nothing_depends_on_something_that_was_not_found(self):
        # In the damaged year-2000 read, code that looks like that of the battery voltage table belongs to
        # another one. The word that would tell was never captured.
        named, _ = tabledefs._from_code(read(Y2000))
        self.assertNotIn("INJ_VOLTS", named)
        # Without the word that the airflow curve sets, another curve in three pieces would pass for it.
        img = read(DNYY)
        item = tabledefs._ITEMS.search(img, 0x20000, 0xE0000)
        dump, _ = self.open(self.variant(DNYY, {item.start("AIRFLOW") - 4: 0xEE, item.start("AIRFLOW") - 6: 0xEE}))
        self.assertEqual({m["title"] for m in dump["missing"]}, {"MAF sensor curve", "Rev limiter", "Speed limiter", "Enrichment: RPM without delay"})

    def test_what_is_missing_comes_with_a_reason(self):
        def why(changes):
            return {m["title"]: m["why"] for m in self.open(self.variant(DNYY, changes))[0]["missing"]}
        self.assertEqual(why({0xBF59: 20}), {"Main timing": "it has another size here: 27 x 20 instead of 27 x 18"})
        self.assertEqual(why({0x9B13: 16}), {"Idle speed: in gear": "it has another size here: 16 instead of 17"})
        # The record behind the 400 RPM axis goes to 7000 instead of 7200 RPM. Every table on that axis is out.
        at = read(DNYY).index(bytes.fromhex("00130000e100"), 0x20000)
        reasons = why({at + 4: 0xDA, at + 5: 0xC0})
        self.assertEqual(set(reasons), {"MAF correction", "Airflow model", "Enrichment: throttle", "Enrichment: throttle without delay"})
        self.assertEqual(set(reasons.values()), {"it has another scale here"})
        # The main timing map read with the RPM of another axis would be shown with the wrong numbers.
        self.assertEqual(why({0x6345C: 0x92, 0x6345D: 0x4A}), {"Main timing": "it has another scale here"})

    def test_what_the_ecu_was_made_for(self):
        def made_for(path):
            dump, _ = self.open(path)
            return dump["vehicle"], dump["options"], dump["software"], dump["known"], dump["manual"]
        self.assertEqual(made_for(DJTF), ("2001 Isuzu Rodeo, automatic", "LWB NLEV CRUZ FF", "SWI1A02D01", True, False))
        self.assertEqual(made_for(DNYY), ("2002 Isuzu Rodeo Sport, automatic", "SWB STCL PP", "SWI15V05D4", True, False))
        self.assertEqual(made_for(DSPX), ("2003 Isuzu Rodeo, manual", "LWB NLEV IMMO 2P", "SWI15V09F0", True, True))
        self.assertEqual(made_for(DNBN)[0], "2002 Isuzu Trooper, automatic")
        at = read(DNYY).index(b"SWI15V05D4")
        self.assertIs(self.open(self.variant(DNYY, {at + 9: ord("9")}))[0]["known"], False)
        self.assertIsNone(self.open(PARTIAL)[0]["vehicle"])                # it only has a part number
        self.assertIs(self.open(DJTF_SA3, onto=DJTF)[0]["manual"], True)   # since its crank fix

    def test_the_ecu_is_named_by_its_own_id(self):
        def name(path):
            dump, _ = self.open(path)
            return dump["ecu_id"], dump["cal_text"]
        self.assertEqual(name(DNYY), ("DNYY", "02 UESUS AT"))
        self.assertEqual(name(DJTF), ("DJTF", "calibration DSRM 01 UESUS AT"))
        self.assertEqual(name(DLYW), ("DLYW", "calibration DRJZ 015UESDOMAT"))
        self.assertEqual(name(self.variant(DNYY, {0x400A: 0xFF})), ("DNYY", "02 UESUS AT"))

    def test_stock_values_make_physical_sense(self):
        dump, _ = self.open(DNYY)
        t = {x["name"]: x for x in dump["tables"]}

        def at(name, row, col):
            x = t[name]
            return round(x["cells"][x["row_axis"].index(row)][x["col_axis"].index(col)], 2)

        self.assertEqual((t["spark_main"]["addr"], t["spark_main"]["rows"], t["spark_main"]["cols"]), (0xBF5C, 27, 18))
        self.assertEqual([at("spark_main", rpm, "100") for rpm in ("1000", "3000", "4000", "6000")], [7, 18, 23.5, 30])
        self.assertEqual([at("spark_main", "3000", kpa) for kpa in ("15", "60", "100")], [39.5, 31.62, 18])
        self.assertEqual(at("map_model", "100", "0"), 99)                # wide open, not turning: atmospheric
        self.assertEqual([at("maf", hz, "") for hz in ("768", "4864", "8960", "9984")], [0.59, 30.52, 175.95, 242.05])
        self.assertEqual([at("air_model_iat", "", c) for c in ("-40", "20", "152")], [1.12, 1, 0.8])
        self.assertLess(at("spark_ect", "128", "100"), 0)                # signed: hot engine pulls timing
        self.assertEqual(len(t["maf"]["cells"]), 73)

    def test_limits_mixture_idle_and_injectors_make_sense(self):
        dump, _ = self.open(DNYY)
        t = {x["name"]: x for x in dump["tables"]}
        self.assertEqual((t["rev_limit"]["addr"], t["rev_limit"]["cells"]), (0xAA52, [[6600, 6400], [6350, 6380]]))
        self.assertEqual((t["rev_limit"]["row_axis"], t["rev_limit"]["col_axis"]),
                         (("Fuel off from", "Fuel back below"), ("Driving", "Standing still")))
        self.assertEqual(t["speed_limit"]["cells"], [[255], [200]])

        def at(name, row, col):
            x = t[name]
            return round(x["cells"][x["row_axis"].index(row)][x["col_axis"].index(col)], 2)

        self.assertEqual([at("pe_afr", rpm, "100") for rpm in ("2000", "4000", "6400")], [12.8, 12.1, 10])
        self.assertEqual([at("afr_open", rpm, "100") for rpm in ("2000", "4000", "6400")], [13, 12.5, 11.8])
        self.assertEqual([at("afr_open", "2000", kpa) for kpa in ("20", "85", "100")], [14.6, 14.2, 13])
        self.assertEqual([at("pe_throttle", rpm, "") for rpm in ("0", "2400", "7200")], [62.5, 37, 18])
        self.assertEqual({row[0] for row in t["pe_delay"]["cells"]}, {10})                   # seconds
        self.assertEqual(t["pe_rpm"]["cells"], [[5000]])
        self.assertEqual([at("idle_gear", c, "") for c in ("-40", "92")], [1300, 700])
        self.assertEqual([at("idle_park", c, "") for c in ("-40", "92")], [1350, 750])
        self.assertAlmostEqual(t["inj_flow"]["cells"][0][0], 3.3, 3)                         # g/s, 26 lb/hr
        self.assertEqual([at("inj_volts", v, "") for v in ("6.4", "8", "12.8", "16")], [1.33, 1.1, 1, 0.96])
        self.assertEqual([at("inj_short", ms, "15") for ms in ("0.5", "1.5", "2.5")], [1.15, 1.05, 1])

    def test_every_stock_value_is_inside_its_limits(self):
        for path in EVERY:
            for t in self.open(path)[0]["tables"]:
                values = [v for row in t["cells"] for v in row]
                self.assertTrue(t["lo"] <= min(values) + t["step"] and max(values) - t["step"] <= t["hi"], (path, t["name"]))

    def test_each_ecu_gives_its_own_addresses(self):
        def addr(path):
            return {t["name"]: t["addr"] for t in self.open(path)[0]["tables"]}
        dnyy, djtf, dspx = addr(DNYY), addr(DJTF), addr(DSPX)
        for name, a, b in (("rev_limit", -16, 8), ("inj_flow", -16, 8), ("pe_afr", -16, 8), ("idle_gear", -8, 8)):
            self.assertEqual((djtf[name] - dnyy[name], dspx[name] - dnyy[name]), (a, b), name)

    def test_idle_curves_that_differ_stay_apart(self):
        t = {x["name"]: [row[0] for row in x["cells"]] for x in self.open(DLYW)[0]["tables"]}
        self.assertEqual((t["idle_gear"][11], t["idle_load"][11], t["idle_park"][11]), (620, 700, 740))

    def test_a_single_number_needs_the_code_that_uses_it(self):
        limits, enrich = ["Rev limiter", "Speed limiter"], ["Enrichment: RPM without delay"]
        idle = ["Idle speed: in gear", "Idle speed: in gear, extra load", "Idle speed: Park or Neutral"]
        for change, missing in (
                ({0x5B63E: 0x65}, limits),                           # the comparison goes the other way
                ({0x5C0C6: 0x64}, ["Rev limiter"]),                  # the same for the limit at a standstill
                ({0x5B2E2: 0x66}, []),                               # what follows does not change the numbers
                ({0x544B8: 0x65}, enrich),
                ({0x9B12: 0, 0x9B13: 16}, idle[:1])):                # 16 points instead of 17
            with self.subTest(change):
                self.assertEqual(self.missing(self.variant(DNYY, change)), sorted(missing))

    def test_code_that_is_there_twice_proves_nothing(self):
        img = read(DNYY)
        spare = img.index(b"\xff" * 0x100, 0xC0000, 0xD0000) + 0x10
        copy = {spare + i: byte for i, byte in enumerate(img[0x544AE:0x544C8])}
        self.assertEqual(self.missing(self.variant(DNYY, copy)), ["Enrichment: RPM without delay"])

    def test_the_ecu_must_say_which_word_is_engine_speed(self):
        # 0xBB04C answers OBD-II item 000C. Let it read another word.
        img = read(DNYY)
        at = img.index(b"\x91\x98", 0xBB04C)
        self.assertLess(at, 0xBB094)
        self.assertEqual(self.missing(self.variant(DNYY, {at: 0x92, at + 1: 0x00})),
                         ["Enrichment: RPM without delay", "Rev limiter", "Speed limiter"])

    def test_airflow_curve_rises_through_the_joins(self):
        for path in HEALTHY:
            maf = next(t for t in self.open(path)[0]["tables"] if t["name"] == "maf")
            values = [row[0] for row in maf["cells"]]
            hz = [float(v) for v in maf["row_axis"]]
            self.assertEqual(values, sorted(values), os.path.basename(path))
            self.assertEqual({b - a for a, b in zip(hz, hz[1:])}, {128})

    def test_disproved_names_stay_out(self):
        # They look like a rev limiter, spark maps, warm-up and torque. They are not: see tabledefs.py.
        wrong = range(0x8532, 0x8534), range(0x13BA8, 0x13CE0), range(0x83A0, 0x83C0), range(0x11250, 0x11300), range(0x11060, 0x11100)
        cells = {a for t in tabledefs.resolve(read(DNYY))[0] for at in t.words for a in at}
        self.assertFalse(cells & {a for r in wrong for a in r})

    def test_a_table_needs_its_axis_record_in_the_dump(self):
        # 0x31B8C: the manifold pressure axis of the main timing map in DNYY.
        dump, _ = self.open(self.variant(DNYY, {0x31B8D: 19}))
        self.assertEqual([m["title"] for m in dump["missing"]], ["Main timing"])
        self.assertNotIn("spark_main", [t["name"] for t in dump["tables"]])

    def test_bench_byte_order_is_recognized_as_the_same_dump(self):
        swapped = os.path.join(self.tmp.name, "bench.bin")
        with open(swapped, "wb") as f:
            f.write(image.swap(read(DNYY)))
        a, b = self.open(DNYY)[0], self.open(swapped)[0]
        self.assertEqual((a["order"], b["order"]), ("cpu", "swapped"))
        self.assertEqual((a["sha256"], a["tables"]), (b["sha256"], b["tables"]))

    def test_bad_files_are_explained(self):
        short = os.path.join(self.tmp.name, "short.bin")
        with open(short, "wb") as f:
            f.write(read(DNYY)[:0x80000])
        self.assertIn("not a full 1 MB", self.open(short)[1])
        self.assertIn("could not read", self.open(os.path.join(self.tmp.name, "nope.bin"))[1])
        self.assertIn("32 KB calibration backup", self.open(DJTF_SA3)[1])
        self.assertIn("does not look like", self.open(self.variant(DNYY, {0: 0}))[1])


class DamagedReads(EngineCase):
    """They open all the same, to show what is wrong with them. Nothing can be built on them."""

    def problem(self, path: str, tables: int) -> tuple[str, str]:
        dump, _ = self.open(path)
        self.assertEqual(len(dump["tables"]), tables)
        self.assertEqual(dump["build_blocker"].lower(), dump["damage"]["message"].lower() + ".")
        if tables:
            self.assertEqual(self.build(path, ("spark_main", 20, 5, 30))[1], dump["damage"]["message"])
        return dump["damage"]["message"], dump["damage"]["why"]

    def test_an_address_line_without_contact(self):
        message, why = self.problem(Y2000, 0)
        self.assertEqual(message, "half of this read is missing")
        self.assertIn("every second block of 4 KB only repeats the one before it", why)
        self.assertEqual(self.open(Y2000)[0]["codes"], [], "what the list points at was never captured")

    def test_every_other_address_line(self):
        img, path = read(DNYY), os.path.join(self.tmp.name, "half.bin")
        for bit in range(1, 20):
            apart, size = 1 << bit, min(1 << bit, 256)
            for stuck in ("low", "high"):
                with self.subTest(line=bit, stuck=stuck):
                    where = (a & ~apart if stuck == "low" else a | apart for a in range(0, len(img), size))
                    with open(path, "wb") as f:
                        f.write(b"".join(img[a:a + size] for a in where))
                    dump, error = self.open(path)          # the first bytes can be wrong too: then it does not open
                    self.assertEqual(error or dump["damage"]["message"], "half of this read is missing")

    def test_a_sum_over_nothing_is_no_checksum(self):
        # Regression: with the list of checksums damaged like this, the sums came out right.
        at = checksum.find_checksum_dir(read(DNYY))[0]
        for empty in ({at + 4: 0, at + 5: 0, at + 6: 0, at + 7: 0}, dict(zip(range(at + 36, at + 40), (0, 0, 0x80, 0)))):
            self.assertFalse(image.sums_ok(read(self.variant(DNYY, empty))))

    def test_blocks_that_came_twice(self):
        self.assertEqual(self.problem(GLITCHES, len(tabledefs.DEFS)), ("parts of this read are missing",
                         "22 KB only repeat what comes just before, which a good read never does"))

    def test_blank_parts(self):
        self.assertEqual(self.problem(PARTIAL, 23), ("parts of this read are missing",
                         "306 KB that the ECU's own checksum covers are blank"))

    def test_a_few_wrong_bytes(self):
        for addr, which in ((0x9000, "Its calibration fails and its software passes"), (0x40000, "Its software fails and its calibration passes")):
            message, why = self.problem(self.variant(DNYY, {addr: read(DNYY)[addr] ^ 1}), len(tabledefs.DEFS))
            self.assertEqual(message, "this read fails the ECU's own checksum")
            self.assertIn(which, why)

    def test_a_read_without_the_list_of_checksums(self):
        list_at = checksum.find_checksum_dir(read(DNYY))[0]
        self.assertEqual(self.problem(self.variant(DNYY, dict.fromkeys(range(list_at, list_at + 0x40), 0)), len(tabledefs.DEFS))[0],
                         "this read can't be checked")

    def test_a_file_with_nothing_but_the_right_start(self):
        self.assertEqual(self.problem(self.variant(DNYY, dict.fromkeys(range(8, 0x100000), 0xFF)), 0)[0], "this read can't be checked")

    def test_good_reads_are_not_accused(self):
        for path in EVERY:
            self.assertIsNone(image.damage(image.read_dump(path).data))


class OnlyTheCalibration(EngineCase):
    """The 96 KB that every cable can read. The software, by whose code everything else is found, is not in there."""

    def calibration(self, path: str, changes: dict[int, int] = {}) -> str:
        data = bytearray(image.read_dump(path).data)
        for addr, byte in changes.items():
            data[addr] = byte
        out = os.path.join(self.tmp.name, f"{os.path.basename(path)[:4]}.cal.bin")
        with open(out, "wb") as f:
            f.write(data[0x8000:0x20000])
        return out

    def test_the_known_layouts_are_what_the_code_says(self):
        names = {token[1:] for line in tabledefs.CODE for token in line.split() if token[0] == "@"}
        seen = set()
        for path in EVERY:
            with self.subTest(os.path.basename(path)):
                img = image.read_dump(path).data
                known = layouts.named(image.identity(img))
                seen.add(known.end)
                found, _ = tabledefs._from_code(img)
                self.assertEqual(known.places, {name: found[name] for name in names})
                self.assertEqual([known.codes[0] + 4 * i for i in range(known.codes[1])],
                                 sorted(a for c in dtc.enumerate_dtcs(img) for a in c.addrs))
                self.assertEqual((image.cal_range(img), tabledefs._spare_map(img)), ((0x8000, known.end), known.spare))
                self.assertEqual(len(img[:0x20000].rstrip(b"\xff")), known.end, "it ends where its checksum does, and then it is blank")
        self.assertEqual(seen, {known.end for known in layouts.KNOWN.values()})
        # The Opel's software was never read completely. But what there is of it agrees, and it has the number that DHYW has.
        img = image.read_dump(PARTIAL).data
        known, (found, _) = layouts.named(image.identity(img)), tabledefs._from_code(img)
        self.assertEqual({name: at for name, at in found.items() if known.places.get(name, at) != at}, {})
        self.assertGreater(len(found.keys() & known.places.keys()), 20)

    def test_it_shows_the_same_as_a_full_read(self):
        for path in EVERY:
            with self.subTest(os.path.basename(path)):
                full, _ = self.open(path)
                cal, _ = self.open(self.calibration(path))
                self.assertEqual((full["only_calibration"], cal["only_calibration"]), (False, True))
                for what in ("tables", "missing", "codes", "vehicle", "options", "software", "known", "manual", "damage", "build_blocker"):
                    self.assertEqual(cal[what], full[what], what)

    def test_a_tune_is_the_same_as_on_a_full_read(self):
        for path in (DNYY, DSPX, DJTF):
            edits = [("spark_main", 20, 5, 30), ("maf", 32, 0, 100), ("P0565", 0, 0, 0)]
            full, _ = self.build(path, *edits)
            cal, _ = self.build(self.calibration(path), *edits)
            self.assertEqual(read(cal["sa3"]["path"]), read(full["sa3"]["path"]))
            self.assertEqual((cal["changed_cells"], cal["changed_bytes"], cal["comp"]), (full["changed_cells"], full["changed_bytes"], full["comp"]))
            self.assertIsNone(cal["full"], "without its software, a full image would kill an ECU")
        self.assertEqual([f for f in os.listdir(self.tmp.name) if ".cal." in f and "full" in f], [])

    def test_a_newer_backup_on_top(self):
        dump, _ = self.open(DJTF_SA3, onto=self.calibration(DJTF))
        self.assertEqual((dump["file"], dump["build_blocker"], dump["only_calibration"]), ("DJTF.cal.bin + DJTF.sa3.bin", None, True))
        self.assertIn("does not fit", self.open(DJTF_SA3, onto=self.calibration(DNYY))[1])

    def test_what_was_read_from_a_car(self):
        """Four bytes at a time, by the ECU's own software, in April 2026. That tool made a file of 1 MB of it."""
        self.assertEqual(read(SLOW)[0x8000:0x20000], read(DNYY)[0x8000:0x20000], "every byte is right")
        slow, full = self.open(SLOW)[0], self.open(DNYY)[0]
        self.assertTrue(slow["only_calibration"])
        self.assertEqual((slow["tables"], slow["codes"], slow["damage"]), (full["tables"], full["codes"], None))

    def test_software_that_samson_has_not_seen(self):
        # SWI15V05D4 becomes SWI1055VD4, which leaves the checksum right.
        at = read(DNYY).index(b"SWI15V05D4", 0x18000)
        img = read(DNYY)
        path = self.calibration(DNYY, dict(zip(range(at + 4, at + 8), img[at + 6:at + 8] + img[at + 4:at + 6])))
        dump, _ = self.open(path)
        self.assertEqual((dump["software"], dump["known"], dump["damage"], dump["tables"], dump["codes"]), ("SWI1055VD4", False, None, [], []))
        self.assertIn("has not seen this ECU's software version", dump["build_blocker"])
        self.assertEqual({m["why"] for m in dump["missing"]},
                         {"this read has only the calibration, and Samson has not seen its software version in a full read yet"})
        self.assertIn("is not verified", self.build(path, ("spark_main", 20, 5, 30))[1])
        broken = self.calibration(DNYY, {at + 4: 0x30, 0x9000: img[0x9000] ^ 1})
        self.assertEqual(self.open(broken)[0]["damage"]["message"], "this read fails the calibration's own checksum")

    def test_a_read_that_went_wrong(self):
        for addr in (0x8000, 0x934C, 0x18A46):
            path = self.calibration(DNYY, {addr: read(DNYY)[addr] ^ 4})
            dump, _ = self.open(path)
            self.assertEqual(dump["damage"]["message"], "this read fails the calibration's own checksum")
            self.assertEqual(self.build(path, ("spark_main", 20, 5, 30))[1], dump["damage"]["message"])

    def test_something_else_of_that_size(self):
        path = os.path.join(self.tmp.name, "other.bin")
        for data in (bytes(0x18000), b"\xff" * 0x18000, read(DNYY)[0x40000:0x58000]):
            with open(path, "wb") as f:
                f.write(data)
            self.assertEqual(self.open(path)[1], "this does not look like the calibration of a PCM-32U")

    def test_it_is_not_enough_to_flash(self):
        path = self.calibration(DJTF)
        dump, _ = self.open(path)
        self.events.clear()
        self.assertFalse(bridge.cmd_flash_stage(1, dict(path=path, sha256=dump["sha256"], edits=[])))
        self.assertEqual([e["message"] for e in self.events if e["type"] == "error"], ["the open file has only the calibration of this ECU"])


class NewerCalibration(EngineCase):
    """The flasher's 32 KB SA3 backup, opened on top of an older full dump."""

    def test_the_build_keeps_what_was_flashed_since_the_dump(self):
        # Regression: DJTF's dump is older than its crank fix (0x85AC, comp 0x9350). A payload built
        # from the dump alone passes every flasher check and would stop the engine from cranking.
        dump, _ = self.open(DJTF_SA3, onto=DJTF)
        self.assertEqual((dump["path"], dump["sa3_path"], dump["build_blocker"]), (DJTF, DJTF_SA3, None))
        self.assertEqual(dump["file"], "DJTF.bin + DJTF.sa3.bin")
        out, _ = self.build(DJTF, ("spark_main", 20, 5, 30), sa3=DJTF_SA3, sha256=dump["sha256"])
        payload, live = read(out["sa3"]["path"]), read(DJTF_SA3)
        addr = next(t["addr"] for t in dump["tables"] if t["name"] == "spark_main") + 2 * (20 * 18 + 5)
        self.assertEqual({0x8000 + (i & ~1) for i in range(0x8000) if payload[i] != live[i]}, {addr, 0x934C})
        self.assertEqual((payload[0x5AC], read(DJTF)[0x85AC]), (0, 1))
        self.assertClean(read(out["full"]["path"]))

    def test_a_backup_from_another_ecu_is_refused(self):
        self.assertIn("does not fit", self.open(DJTF_SA3, onto=DNYY)[1])
        self.assertIn("does not fit", self.build(DNYY, ("maf", 40, 0, 50), sa3=DJTF_SA3)[1])

    def test_a_full_dump_replaces_the_open_one(self):
        dump, _ = self.open(DNYY, onto=DJTF)
        self.assertEqual((dump["path"], dump["sa3_path"]), (DNYY, None))

    def test_a_backup_that_changed_on_disk_is_refused(self):
        dump, _ = self.open(DJTF_SA3, onto=DJTF)
        self.assertIn("not the one", self.build(DJTF, ("maf", 40, 0, 50), sha256=dump["sha256"])[1])


class Build(EngineCase):
    def test_a_limit_must_let_go_below_where_it_acts(self):
        out, _ = self.build(DJTF, ("rev_limit", 0, 0, 6000), ("rev_limit", 1, 0, 5800), ("speed_limit", 0, 0, 200), ("speed_limit", 1, 0, 190))
        img = read(out["full"]["path"])
        self.assertEqual([self.cell(img, "rev_limit", r, c) for r in (0, 1) for c in (0, 1)], [6000, 6400, 5800, 6380])
        self.assertEqual([self.cell(img, "speed_limit", r, 0) for r in (0, 1)], [200, 190])
        self.assertIsNotNone(out["sa3"], "the cable can write it")
        for edits in ([("rev_limit", 0, 0, 6000)], [("rev_limit", 1, 1, 6400)], [("speed_limit", 0, 0, 180)]):
            error = self.build(DJTF, *edits)[1]
            self.assertIn("must be lower than", error)
            self.assertIn("limiter: 'Fuel back", error)

    def test_payload_plus_baseline_is_the_whole_tune(self):
        for path in HEALTHY:
            with self.subTest(os.path.basename(path)):
                out, _ = self.build(path, ("maf", 40, 0, 50), ("spark_main", 20, 5, 38.5), ("spark_ect", 0, 0, -3.25))
                base, payload = read(path), read(out["sa3"]["path"])
                self.assertEqual(len(payload), 0x8000)
                spliced = base[:0x8000] + payload + base[0x10000:]
                self.assertEqual(spliced, read(out["full"]["path"]))
                self.assertEqual((self.cell(spliced, "maf", 40, 0), self.cell(spliced, "spark_main", 20, 5),
                                  self.cell(spliced, "spark_ect", 0, 0)), (50, 38.5, -3.25))
                self.assertClean(spliced)

    def test_edits_outside_sa3_never_yield_a_cable_payload(self):
        # Regression: the SA3-only payload dropped SA4 edits but kept their checksum word, so the
        # ECU would have seen Table B = 0x0200 while the tool reported it clean. Nothing offered
        # today is in SA4, so this adds a map that is (line pressure).
        pct = tabledefs.Axis("", 1, ((9, 0, 65529),)), tabledefs.Axis("", 1, ((17, 0, 32766),))
        sa4 = tabledefs.Def("sa4", "SA4 map", "", ("SA4",), pct[1], pct[0], "u16_256", "", 0, 0, 255, "")
        at = tuple((0x13BAC + 2 * i,) for i in range(17 * 9))
        cells = lambda img, d, *rest, real=tabledefs._cells: at if d is sa4 else real(img, d, *rest)
        with mock.patch.object(tabledefs, "DEFS", (*tabledefs.DEFS, sa4)), mock.patch.object(tabledefs, "_cells", cells):
            for edits in ([("sa4", 6, 4, 20.5)], [("sa4", 6, 4, 20.5), ("maf", 40, 0, 50)]):
                out, _ = self.build(DNYY, *edits)
                self.assertIsNone(out["sa3"])
                img = read(out["full"]["path"])
                self.assertEqual(self.cell(img, "sa4", 6, 4), 20.5)
                self.assertClean(img)

    def test_only_the_edit_and_the_checksum_word_change(self):
        def changed(*edits):
            a, b = read(DNYY), read(self.build(DNYY, *edits)[0]["full"]["path"])
            return {i & ~1 for i in range(len(a)) if a[i] != b[i]}
        self.assertEqual(changed(("spark_main", 20, 5, 30)), {0xBF5C + 2 * (20 * 18 + 5), 0x934C})
        # 4864 Hz ends the first piece of the airflow curve and starts the second: both must move.
        self.assertEqual(changed(("maf", 32, 0, 31)), {0x82D2 + 2 * 32, 0x831A, 0x934C})

    def test_last_edit_of_a_cell_wins(self):
        out, _ = self.build(DNYY, ("spark_main", 20, 5, 30), ("maf", 0, 0, 1), ("spark_main", 20, 5, 40))
        self.assertEqual(out["changed_cells"], 1)        # 40 is stock there
        self.assertEqual(self.cell(read(out["full"]["path"]), "spark_main", 20, 5), 40)

    def test_bench_order_baseline_gives_bench_order_output(self):
        swapped = os.path.join(self.tmp.name, "bench.bin")
        with open(swapped, "wb") as f:
            f.write(image.swap(read(DNYY)))
        a, _ = self.build(DNYY, ("maf", 40, 0, 50))
        b, _ = self.build(swapped, ("maf", 40, 0, 50))
        self.assertEqual(image.swap(read(b["full"]["path"])), read(a["full"]["path"]))
        self.assertEqual(read(b["sa3"]["path"]), read(a["sa3"]["path"]))   # always CPU order

    def test_already_patched_dump_can_be_tuned(self):
        self.assertNotEqual(read(PATCHED)[0x934C:0x934E], b"\xff\xff")
        out, _ = self.build(PATCHED, ("maf", 40, 0, 50))
        self.assertNotIn("0x00934C", out["comp"])
        self.assertClean(read(out["full"]["path"]))

    def test_baseline_is_never_modified(self):
        before = read(DNYY)
        self.build(DNYY, ("maf", 40, 0, 50))
        self.assertEqual(before, read(DNYY))

    def test_values_at_the_limits_are_accepted(self):
        # The UI sends count * step, which can land a hair past a limit in floating point.
        for t in self.open(DNYY)[0]["tables"]:
            for limit in (t["lo"], t["hi"]):
                value = int(limit / t["step"]) * t["step"]
                row = t["rows"] - 1 if limit == t["lo"] else 0       # a limiter's last row is the lower one
                with self.subTest(t["name"], limit=limit):
                    self.assertIsNone(self.build(DNYY, (t["name"], row, 0, value), ("maf", 40, 0, 50))[1])

    def test_refusals(self):
        edit = ("maf", 40, 0, 50)
        stock = self.cell(read(DNYY), "maf", 40, 0)
        flipped = self.variant(DNYY, {0x9000: read(DNYY)[0x9000] ^ 1})
        cases = {
            "out of range value": (DNYY, [("spark_main", 0, 0, 255)], "outside 0 to 50"),
            "not a number": (DNYY, [("maf", 0, 0, float("nan"))], "outside"),
            "row outside table": (DNYY, [("maf", 73, 0, 50)], "only 73 x 1"),
            "column outside table": (DNYY, [("maf", 0, 1, 50)], "only 73 x 1"),
            "negative row": (DNYY, [("maf", -1, 0, 50)], "only 73 x 1"),
            "unknown table": (DNYY, [("torque", 0, 0, 5)], "not verified"),
            "no edits": (DNYY, [], "no edits"),
            "edit equal to stock": (DNYY, [("maf", 40, 0, stock)], "already in the dump"),
            "damaged dump": (flipped, [edit], "own checksum"),
            "partial dump": (PARTIAL, [edit], "parts of this read are missing"),
        }
        for name, (path, edits, message) in cases.items():
            with self.subTest(name):
                before = set(os.listdir(self.tmp.name))
                self.assertIn(message, self.build(path, *edits)[1])
                self.assertEqual(before, set(os.listdir(self.tmp.name)), "wrote a file")
        self.assertIn("not the one", self.build(DNYY, edit, sha256="0" * 64)[1])


class TroubleCodes(EngineCase):
    def test_the_list_is_found_in_every_build(self):
        for path in EVERY:
            with self.subTest(os.path.basename(path)):
                codes = {c["name"]: c for c in self.open(path)[0]["codes"]}
                self.assertGreater(len(codes), 200)
                self.assertTrue(codes["P0601"]["on"])
                self.assertEqual(codes["P0601"]["lock"], "the ECU's check on itself")

    def test_it_agrees_with_the_hand_checked_map(self):
        for path, further in ((DJTF, 0), (DNYY, 0x50)):
            img = read(path)
            found = {c.pcode: c for c in dtc.enumerate_dtcs(img)}
            for pcode, (at, first) in BY_HAND.items():
                self.assertIn(at + further, found[pcode].addrs, hex(pcode))
                self.assertEqual(img[at + further], first, hex(pcode))

    def test_the_manual_swap_is_what_the_factory_did(self):
        on = [{c.pcode for c in dtc.enumerate_dtcs(read(p)) if c.on} for p in (DNYY, DJTF, DSPX)]
        self.assertEqual((on[0] & on[1]) - on[2], set(dtc.MANUAL_SWAP))
        manual = {c.pcode: c for c in dtc.enumerate_dtcs(read(DSPX))}
        self.assertEqual({b for p in dtc.MANUAL_SWAP for b in manual[p].first}, {0x00})

    def test_switching_codes_off(self):
        off = [(f"P{p:04X}", 0, 0, 0) for p in dtc.MANUAL_SWAP]
        built, _ = self.build(DJTF, *off, ("spark_main", 20, 5, 38.5))
        self.assertEqual(built["changed_cells"], 23)
        img = read(built["full"]["path"])
        self.assertClean(img)
        state = {c.pcode: c.on for c in dtc.enumerate_dtcs(img)}
        self.assertFalse(any(state[p] for p in dtc.MANUAL_SWAP))
        self.assertEqual({p for p, on in state.items() if not on} - set(dtc.MANUAL_SWAP),
                         {c.pcode for c in dtc.enumerate_dtcs(read(DJTF)) if not c.on})
        self.assertIsNotNone(built["sa3"])

    def test_what_can_not_be_switched(self):
        for name, value, message in (("P0601", 0, "P0601 can't be switched off"), ("P1271", 0, "P1271 can't be switched off"),
                                     ("P0102", 0, "P0102 can't be switched off"), ("P0300", 0, "P0300 can't be switched off"),
                                     ("P0420", 0.5, "P0420 can only be on or off"), ("P0724", 0.5, "P0724 can only be on or off"),
                                     ("P0410", 1, "P0410 is off in this calibration and can't be switched on here")):
            self.assertEqual(self.build(DJTF, (name, 0, 0, value), responsible=True)[1], message)
        self.assertEqual(self.build(DJTF, ("P0724", 0, 0, 1))[1], "every edit equals the value already in the dump")

    def test_why_the_others_stay_on(self):
        why = {c["name"]: c["lock"] for c in self.open(AXIOM)[0]["codes"] if c["on"] and c["lock"]}
        relied_on = "the ECU relies on it to keep the engine running safely when that part fails"
        for name in ("P0101", "P0102", "P0108", "P0113", "P0118", "P0131", "P0206", "P0356", "P0502", "P1154"):
            self.assertEqual(why[name], relied_on, name)
        self.assertEqual({why[f"P{p:04X}"] for p in dtc._IMMOBILIZER}, {"belongs to the immobilizer"})
        self.assertEqual({why[name] for name in ("P0171", "P0300", "P0325", "P0336", "P1171")}, {"warns of trouble with the engine itself"})


class Emissions(EngineCase):
    """Codes that the law may forbid to switch off, so somebody has to answer for it."""

    OFF_OUTSIDE_US = set(dtc.EMISSIONS) - set(dtc.CONTROLS["egr"]) - {0x0444, 0x0445}

    def test_most_of_them_are_what_the_factory_did_for_other_markets(self):
        codes = lambda path: {c.pcode: c for c in dtc.enumerate_dtcs(image.read_dump(path).data)}
        on = lambda path: {p for p, c in codes(path).items() if c.on}
        self.assertEqual([image.identity(image.read_dump(p).data).cal_text[-5:-2] for p in (DNBN, DLYW)], ["DOM", "DOM"])
        everywhere_in_the_us = on(DNYY) & on(DJTF) & on(AXIOM)
        others = everywhere_in_the_us - on(DNBN) - on(DLYW) - set(dtc.MANUAL_SWAP)
        self.assertEqual(others, self.OFF_OUTSIDE_US | set(dtc._IMMOBILIZER) & everywhere_in_the_us)
        self.assertEqual({b for path in (DNBN, DLYW) for p in self.OFF_OUTSIDE_US for b in codes(path)[p].first}, {0})
        for path in EVERY:                                      # and nobody else has any of them off, but one that DHYW has
            if path not in (DNBN, DLYW):
                self.assertLessEqual(set(dtc.EMISSIONS) - on(path), {0x0456} if path == DHYW else set())

    def test_the_factory_also_stopped_the_correction_by_the_rear_sensors(self):
        for path in EVERY:
            self.assertEqual(self.cell(image.read_dump(path).data, "rear_o2", 0, 0), 200 if path in (DNBN, DLYW) else 50)

    def test_only_for_somebody_who_answers_for_it(self):
        edits = [("P0420", 0, 0, 0), ("P0401", 0, 0, 0), ("P0724", 0, 0, 0), ("spark_main", 20, 5, 30)]
        for args in ({}, {"responsible": False}, {"responsible": "yes"}, {"responsible": 1}):
            built, error = self.build(DNYY, *edits, **args)
            self.assertIsNone(built)
            self.assertEqual(error, "this tune switches emissions codes off: P0401, P0420")
        self.assertEqual([f for f in os.listdir(self.tmp.name)], [])
        built, _ = self.build(DNYY, *edits, responsible=True)
        img = read(built["full"]["path"])
        self.assertClean(img)
        before, after = ({c.pcode: c.on for c in dtc.enumerate_dtcs(x)} for x in (read(DNYY), img))
        self.assertEqual({p for p in before if before[p] != after[p]}, {0x0401, 0x0420, 0x0724})
        # A tune without any is nobody's business.
        self.assertIsNotNone(self.build(DNYY, ("P0724", 0, 0, 0))[0])
        self.assertIsNotNone(self.build(DNYY, ("P0420", 0, 0, 1), ("spark_main", 20, 5, 30))[0])
        self.assertIsNotNone(self.build(DNBN, ("P0420", 0, 0, 0), ("spark_main", 20, 5, 30))[0], "it is off there already")

    def test_all_of_them_at_once(self):
        for path in (DNYY, DJTF, AXIOM):
            built, _ = self.build(path, *[(f"P{p:04X}", 0, 0, 0) for p in dtc.EMISSIONS], ("rear_o2", 0, 0, 200), responsible=True)
            self.assertEqual((built["changed_cells"], len(dtc.EMISSIONS)), (32, 31))
            img = read(built["full"]["path"])
            self.assertFalse(any(c.on for c in dtc.enumerate_dtcs(img) if c.pcode in dtc.EMISSIONS))
            self.assertIsNotNone(built["sa3"])


class SpareSector(EngineCase):
    def test_what_an_earlier_flash_left_there_does_not_count(self):
        img = read(DJTF)
        cal = bytearray(img[0x8000:0x10000])
        cal[0x3F64] ^= 0x10                                    # a tune differs a little from what is in use
        with_spare = lambda data: img[:0xE0000] + data + img[0xE0000 + len(data):]
        self.assertTrue(image.spare_is_free(img))
        self.assertTrue(image.spare_is_free(with_spare(bytes(cal))))
        self.assertTrue(image.spare_is_free(with_spare(bytes(cal[:5000]))), "a copy that was stopped half-way")
        self.assertFalse(image.spare_is_free(with_spare(img[0x40000:0x48000])))
        self.assertFalse(image.spare_is_free(img[:0xEF000] + b"x" + img[0xEF001:]))


class CompSlot(EngineCase):
    def test_slot_is_free_on_every_healthy_dump(self):
        for path in HEALTHY:
            img = read(path)
            slot = tabledefs.find_comp_slot(img)
            self.assertEqual(img[slot:slot + 2], b"\xff\xff", os.path.basename(path))
        self.assertEqual(tabledefs.find_comp_slot(read(DNYY)), 0x934C)

    def test_no_slot_when_the_ecu_uses_the_map(self):
        # 0x987E is DNYY's enable byte for the check that reads the map holding the slot.
        img = bytearray(read(DNYY))
        self.assertEqual(img[0x987E], 0)
        img[0x987E] = 1
        self.assertIsNone(tabledefs.find_comp_slot(bytes(img)))


if __name__ == "__main__":
    unittest.main()
