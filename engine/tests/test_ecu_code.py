"""Edited calibrations, judged by the ECU's own code, and what that code tells about the ECU. No hardware.

The engine builds a tune on the DNYY read, then the routines of that very image run on an emulated
CPU32 with chosen engine conditions in RAM, and what they decide is compared with the edited tables.
So this fails if a table is not what tabledefs.py says: another quantity, scale, axis or orientation.

The last test does the same with the routine that answers when somebody asks the ECU who it is.

Needs unicorn and the reads that dumps.py lists, and is skipped without them.
"""
from __future__ import annotations

import importlib.util
import random
import re
import struct
import unittest

from pcm_tuner import formats, image, tabledefs
from tests import dumps

try:
    import unicorn
    from unicorn import m68k_const as m68k
except ImportError:
    unicorn = None

MIXTURE, IDLE, INJECTOR, BATTERY, LIMITS, FUEL = 0x540D4, 0x53588, 0x5612C, 0x56100, 0x5B5D8, 0x5B290
STACK, BACK = 0x20F000, 0x300000


class Cpu:
    """Enough of the ECU to call one of its routines."""

    def __init__(self, img: bytes):
        self.uc = unicorn.Uc(unicorn.UC_ARCH_M68K, unicorn.UC_MODE_BIG_ENDIAN, m68k.UC_CPU_M68K_M68020)
        for start, size in ((0, 0x100000), (0x200000, 0x10000), (BACK, 0x1000), (0xFFFF0000, 0x10000)):
            self.uc.mem_map(start, size)
        self.uc.mem_write(0, img)
        self.uc.hook_add(unicorn.UC_HOOK_INTR, self._table_lookup)

    def _reg(self, kind: str, n: int) -> int:
        return getattr(m68k, f"UC_M68K_REG_{kind}{n}")

    def _table_lookup(self, uc, number, _):
        """TBLU.W and TBLS.W, which the CPU32 has and a 68020 has not: interpolate between two words."""
        pc = uc.reg_read(m68k.UC_M68K_REG_PC)
        op, ext = struct.unpack(">HH", uc.mem_read(pc, 4))
        if number != 11 or op & 0xFFC0 != 0xF800 or ext & 0x04C0 not in (0x0040, 0x0000) or op & 0x38 not in (0, 0x10):
            raise RuntimeError(f"exception {number} at 0x{pc:05X}")
        index = self._reg("D", ext >> 12 & 7)
        x, word = uc.reg_read(index), ">h" if ext & 0x0800 else ">H"
        if op & 0x38:
            at = uc.reg_read(self._reg("A", op & 7)) + 2 * (x >> 8 & 0xFF)
            pair = uc.mem_read(at, 4)
        else:
            pair = b"".join(struct.pack(">H", uc.reg_read(self._reg("D", n)) & 0xFFFF) for n in (op & 7, ext & 7))
        a, b = (struct.unpack(word, bytes(pair[i:i + 2]))[0] for i in (0, 2))
        whole, rest = divmod(a * 256 + (b - a) * (x & 0xFF), 256)
        whole += rest > 128 or rest == 128 and whole & 1
        uc.reg_write(index, x & 0xFFFF0000 | whole & 0xFFFF)
        uc.reg_write(m68k.UC_M68K_REG_PC, pc + 4)

    def words(self, values: dict[int, float]) -> None:
        for at, value in values.items():
            self.uc.mem_write(0xFFFF0000 | at, struct.pack(">H", int(value) & 0xFFFF))

    def bytes(self, values: dict[int, int]) -> None:
        for at, value in values.items():
            self.uc.mem_write(0xFFFF0000 | at, bytes([value]))

    def word(self, at: int) -> int:
        return struct.unpack(">H", self.uc.mem_read(0xFFFF0000 | at, 2))[0]

    def byte(self, at: int) -> int:
        return self.uc.mem_read(0xFFFF0000 | at, 1)[0]

    def call(self, routine: int, *args: int) -> int:
        stack = struct.pack(f">{len(args) + 1}I", BACK, *args)
        self.uc.mem_write(STACK, stack)
        self.uc.reg_write(m68k.UC_M68K_REG_A7, STACK)
        self.uc.emu_start(routine, BACK, count=100_000)
        assert self.uc.reg_read(m68k.UC_M68K_REG_PC) == BACK, "the routine did not return"
        return self.uc.reg_read(m68k.UC_M68K_REG_D0) & 0xFFFF


def index(value: float, first: float, last: float, points: int) -> int:
    """A place on an even axis as the ECU keeps it: cells, times 256."""
    cells = 256 * (points - 1)
    return int(min(cells - 1, max(0, (value - first) * cells / (last - first))))


@unittest.skipUnless(unicorn, "needs unicorn")
@dumps.needed
class EcuCode(unittest.TestCase):
    def setUp(self):
        self.random = random.Random(3)
        self.stock = dumps.read("DNYY.bin")

    def tune(self, **tables) -> Cpu:
        """Fill whole tables: a list of values, or (lowest, highest) for random ones."""
        defs = {t.d.name: t for t in tabledefs.resolve(self.stock)[0]}
        edits = []
        for name, values in tables.items():
            d = defs[name].d
            if isinstance(values, tuple):
                values = [round(self.random.uniform(*values), 2) for _ in range(d.rows * d.cols)]
            edits += [dict(table=name, row=i // d.cols, col=i % d.cols, value=v) for i, v in enumerate(values)]
        self.img = image.build(self.stock, edits).data
        self.defs = defs
        cpu = Cpu(self.img)
        cpu.bytes({0x9F21: 1, 0x9301: 3, 0x977C: 2, 0x977D: 2, 0x9F28: 6, 0x9222: 0})       # running, all well
        cpu.bytes({0x9F2A + 6 * i + 4: i + 1 for i in range(6)})                            # cylinder i + 1
        return cpu

    def at(self, name: str, row: float = 0, col: float = 0) -> float:
        """The edited table at a place between cells."""
        t, value = self.defs[name], 0.0
        for r, part_r in ((int(row), 1 - row % 1), (int(row) + 1, row % 1)):
            for c, part_c in ((int(col), 1 - col % 1), (int(col) + 1, col % 1)):
                if part_r * part_c:
                    a = t.words[r * t.d.cols + c][0]
                    value += part_r * part_c * formats.decode(t.d.encoding, image.u16(self.img, a))
        return value

    def test_limiters_take_the_fuel_away_and_give_it_back(self):
        cpu = self.tune(rev_limit=[6000, 5000, 5800, 4900], speed_limit=[150, 140])
        cpu.words({0x805A: 100, 0x9262: 0x4000, 0x9F52: 5000})

        def switches(points, rpm=lambda x: x, speed=lambda x: 60, in_gear=1):
            """The points at which the fuel of all six cylinders goes off or comes back."""
            out, last = [], None
            for x in points:
                kmh = speed(x)
                cpu.words({0x9198: rpm(x) * 8, 0x9340: kmh * 128})
                cpu.bytes({0x9189: in_gear, 0x9344: kmh > 2})
                cpu.call(LIMITS)
                cpu.call(FUEL)
                fuel = {cpu.word(0xA07C + 2 * i) for i in range(6)}
                self.assertIn(fuel, ({0}, {5000}))
                if last is not None and fuel != last:
                    out.append(x)
                last = fuel
            return out
        sweep = [*range(4000, 7000, 10), *range(7000, 4000, -10)]
        self.assertEqual(switches(sweep), [6000, 5790])
        self.assertEqual(switches(sweep, speed=lambda x: 10), [6000, 5790])
        self.assertEqual(switches(sweep, speed=lambda x: 0, in_gear=0), [5000, 4900])
        for speed, in_gear in ((0, 1), (3, 0), (9.9, 0), (9.9, 1)):
            self.assertEqual(switches(sweep, speed=lambda x: speed, in_gear=in_gear), [], (speed, in_gear))
        self.assertEqual(switches([*range(100, 200), *range(200, 100, -1)], rpm=lambda x: 3000, speed=lambda x: x), [151, 140])

    def conditions(self, cpu, rpm, kpa, throttle, coolant, *, sensors, start=True):
        if start:
            cpu.bytes(dict.fromkeys((0x9EB8, 0x9EB9, 0x9ECC, 0x9ECA, 0x9EC2, 0x9EA2), 0) | {0x9ECB: 1})
            cpu.words({0x9ED8: 14.6 * 2048, 0x9EDA: 0, 0x84FA: 0, 0x9E74: 0})
        raw = int(throttle * 327.68)
        cpu.bytes({0x9FEE: sensors, 0x9344: 1})
        cpu.words({0x9262: raw, 0x9510: raw, 0x9198: rpm * 8, 0x9238: kpa * 256, 0x92CA: coolant * 128,
                   0x91D2: index(rpm, 0, 6400, 17), 0x91D8: index(rpm, 0, 7200, 19), 0x92AA: index(raw, 0, 32768, 9),
                   0x92E0: index(coolant, -40, 152, 17), 0x930E: index(100, 75, 105, 7)})

    def test_mixture(self):
        cpu = self.tune(afr_open=(11, 16), afr_open_ect=(0.8, 1.1), pe_afr=(10, 14.5), pe_ect=(0.8, 0.99),
                        pe_throttle=(20, 40), pe_skip=(20, 40), pe_rpm=[5000])
        kpa_axis = [float(x) for x in self.defs["afr_open"].d.col_axis.labels]
        seen = set()
        for _ in range(40):
            rpm, kpa, coolant = self.random.uniform(300, 6300), self.random.uniform(22, 99), self.random.uniform(-35, 145)
            throttle = self.random.uniform(0, 99)
            row, warmth = rpm / 400, (coolant + 40) / 12
            left = max(i for i, x in enumerate(kpa_axis) if x <= kpa)
            col = left + (kpa - kpa_axis[left]) / (kpa_axis[left + 1] - kpa_axis[left])
            by_load = self.at("afr_open", row, col) * self.at("afr_open_ect", warmth)
            by_throttle = self.at("pe_afr", row, throttle / 12.5) * self.at("pe_ect", warmth)
            enough = self.at("pe_throttle", row)
            at_once = throttle > enough + self.at("pe_skip", row) or throttle > enough and rpm >= 5000
            for sensors in (0, 1):
                self.conditions(cpu, rpm, kpa, throttle, coolant, sensors=sensors)
                for _ in range(100):                     # it moves there in steps of 0.075
                    cpu.call(MIXTURE)
                want = min(by_load, by_throttle) if at_once else 14.6 if sensors else by_load
                self.assertEqual(cpu.byte(0x9EB8), at_once)
                self.assertAlmostEqual(cpu.word(0x9EBA) / 2048, want, delta=0.03)
                seen.add((sensors, at_once, by_load < by_throttle))
        self.assertGreaterEqual(len(seen), 6, "too few different situations")

    def test_the_wait_before_enrichment(self):
        cpu = self.tune(pe_throttle=[30.0] * 19, pe_skip=[50.0] * 19, pe_delay=[2.0] * 7, pe_rpm=[5000])
        self.conditions(cpu, 3000, 60, 50, 90, sensors=1)
        ticks = 0
        while not cpu.byte(0x9EB8):
            cpu.call(MIXTURE)
            ticks += cpu.byte(0x9EA2)                    # the ECU runs this timer 64 times a second
            cpu.words({0x9E74: ticks})
            self.assertLess(ticks, 1000)
        self.assertAlmostEqual(ticks / 64, 2, delta=0.05)

    def test_idle_speed(self):
        cpu = self.tune(idle_gear=(600, 1400), idle_load=(600, 1400), idle_park=(600, 1400))
        cpu.words({0x913A: 14 * 2048})                   # a good battery; a weak one asks for more
        for _ in range(40):
            coolant = self.random.uniform(-35, 145)
            place = index(coolant, -40, 152, 17)
            cpu.words({0x92E0: place})
            for name, in_gear, switch in (("idle_gear", 1, 0), ("idle_load", 1, 1), ("idle_park", 0, 0), ("idle_park", 0, 1)):
                cpu.bytes({0x9180: switch})
                self.assertAlmostEqual(cpu.call(IDLE, in_gear, 0) / 8, self.at(name, place / 256), delta=0.2)

    def test_injector_time(self):
        cpu = self.tune(inj_flow=[4.2], inj_volts=(0.9, 1.9), inj_short=(0.8, 1.6))
        cpu.words({0x9EEC: 0x8000, 0x9EEE: 0x8000})      # no fuel trim
        for _ in range(60):
            grams, volts, kpa = self.random.uniform(0.012, 0.07), self.random.uniform(7, 16), self.random.uniform(16, 69)
            battery = index(volts, 0, 25.6, 17)
            cpu.words({0x913E: battery, 0x9238: kpa * 256, 0xA0C0: grams * 32768}
                      | {0xA0C6 + 2 * i: grams * 32768 for i in range(6)})
            cpu.call(BATTERY)
            cpu.call(INJECTOR)
            before = cpu.word(0x9FAE)                    # in 1/64 ms, before the short pulse table
            self.assertAlmostEqual(before, 64000 * grams / self.at("inj_flow") * self.at("inj_volts", battery / 256), delta=6)
            want = before * self.at("inj_short", index(before, 0, 512, 17) / 256, index(kpa * 256, 3840, 17920, 11) / 256)
            for i in range(6):
                self.assertAlmostEqual(cpu.word(0x9FC2 + 2 * i), want, delta=2)


@unittest.skipUnless(unicorn and all(importlib.util.find_spec(m) for m in ("usb", "serial", "numpy")), "needs unicorn, pyusb, pyserial and numpy")
@dumps.needed
class WhoItIs(unittest.TestCase):
    """The routine that answers Mode 3C, in every version of the software that there is a read of. Samson asks it when
    it can't load its own program, and image.TOLD says what the answers are."""

    ROUTINE = re.compile(rb"\x4e\x56\xff\x48\x48\xe7\x3f\x1c\x1c\x2e\x00\x0b\x1d\x7c\x00\x01\xff\xff\x49\xf8(..)", re.S)

    def test_the_answers_are_what_samson_takes_them_for(self):
        from pcm_tuner import sim
        for name in ("DNYY", "DJTF", "DSPX", "DNBN", "DLYW", "DPYX", "DHYW", "axiom"):
            with self.subTest(name):
                img = image.read_dump(dumps.path(name + ".bin")).data
                (found,) = self.ROUTINE.finditer(img)
                routine, answer, cpu = found.start(), 0xFFFF0000 | int.from_bytes(found[1], "big"), Cpu(img)
                # The ECU keeps a copy of its data page in RAM. The routine asks another one where an item is.
                find_item = int.from_bytes(re.search(rb"\x4e\xb9(....)", img[routine:routine + 0x200], re.S)[1], "big")
                cpu.call(find_item, 0)
                item = cpu.uc.mem_read(cpu.uc.reg_read(m68k.UC_M68K_REG_D0), 4)
                page = next(p for p in (0x4000, 0x6000) if img[p:p + 2] == b"\x80\x80")
                cpu.uc.mem_write(int.from_bytes(item, "big") - 2, img[page:page + 0x80])
                told = {}
                for what in range(1, 0x25):
                    if cpu.call(routine, what) & 0xFF == 1:
                        size, asked, *data = cpu.uc.mem_read(answer, 12)
                        self.assertEqual(asked, what)
                        told[what] = bytes(data[:size - 1])
                self.assertEqual({w: len(told[w]) for w in image.TOLD}, {w: n + (w == 1) for w, (_, n) in image.TOLD.items()})
                ecu = sim.Ecu(img)
                self.assertEqual({w: ecu._told(w) for w in image.TOLD}, {w: told[w] for w in image.TOLD}, "the simulated ECU")
                who, really = image.told_identity({w: told[w] for w in image.TOLD}), image.identity(img)
                self.assertEqual((who.serial, who.vin, who.options, who.software, who.vehicle),
                                 (really.serial, really.vin, really.options, really.software, really.vehicle))
                self.assertIn(f"{who.ecu_id} {who.cal_text}", (really.name, really.cal_text.removeprefix("calibration ")))


if __name__ == "__main__":
    unittest.main()
