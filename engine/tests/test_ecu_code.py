"""Edited calibrations, judged by the ECU's own code, and what that code tells about the ECU. No hardware.

The engine builds a tune on the DNYY read, then the routines of that very image run on an emulated
CPU32 with chosen engine conditions in RAM, and what they decide is compared with the edited tables.
So this fails if a table is not what tabledefs.py says: another quantity, scale, axis or orientation.

The last tests do the same with the routines that answer when somebody asks the ECU who it is, for some of its memory,
or to unlock it.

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


    def test_from_which_temperature_the_rear_sensors_count(self):
        """The correction by the rear oxygen sensors: 0x56FAA looks at the coolant and leaves it out if that is not warmer."""
        starts, left_out = 0x56FAA, 0x5700E
        for limit, coolant, used in ((50, 49, False), (50, 50, False), (50, 51, True), (65, 60, False), (200, 130, False), (-40, 0, True)):
            stock = tabledefs.resolve(self.stock)[0]
            at = next(t.words[0][0] for t in stock if t.d.name == "rear_o2")
            cpu = Cpu(self.stock) if limit == 50 else self.tune(rear_o2=[limit])
            self.assertEqual(int.from_bytes(self.stock[starts + 6:starts + 10], "big"), at)
            cpu.words({0x92CA: coolant * 128})
            cpu.uc.emu_start(starts, 0x56FB8, count=3)
            self.assertEqual(cpu.uc.reg_read(m68k.UC_M68K_REG_PC), 0x56FB8 if used else left_out, (limit, coolant))


ALL = ("DNYY", "DJTF", "DSPX", "DNBN", "DLYW", "DPYX", "DHYW", "axiom")


@unittest.skipUnless(unicorn and all(importlib.util.find_spec(m) for m in ("usb", "serial", "numpy")), "needs unicorn, pyusb, pyserial and numpy")
@dumps.needed
class MemoryAndKeys(unittest.TestCase):
    """The routines behind Mode 23, some memory, and Mode 27, seed and key, in every version of the software that there is
    a read of. The simulated ECU, which all other tests go by, has to give the same answers.

    What comes before them is a list of services and a gate (0xC10B4 in DJTF), which only closes when a download has
    begun. Neither looks at whether the ECU is unlocked, and nor does the routine behind Mode 23."""

    SERVICES = re.compile(rb"\x01\x00\x00.{3}\x02\x00\x00.{3}\x03\x00\x00.{3}\x04\x00", re.S)
    MESSAGE, SENT = 0x200000, 0x200020                      # its length and its bytes, and the number of the answer

    def ecu(self, name: str):
        from pcm_tuner import sim
        img = image.read_dump(dumps.path(name + ".bin")).data
        cpu, (services,) = Cpu(img), self.SERVICES.finditer(img)

        def routine(mode: int) -> int:
            at = services.start()
            while img[at] != mode:
                at += 6
            record = int.from_bytes(img[at + 2:at + 6], "big")
            return int.from_bytes(img[record + 6:record + 10], "big")
        self.memory, self.keys = routine(0x23), routine(0x27)
        code = lambda start: img[start:start + 0x320]
        jumps = [int.from_bytes(m[1], "big") for m in re.finditer(rb"\x4e\xb9(....)", code(self.memory), re.S)]
        send = int.from_bytes(re.search(rb"\x70\x2f\x2f\x00\x4e\xb9(....)", code(self.memory), re.S)[1], "big")
        # Instead of the queue of messages: which one it is, how long it is, its n-th byte, and sending answer n.
        for at, stub in ((jumps[0], "70004e75"), (jumps[1], "7000103900200000" "4e75"), (jumps[2], "202f000841f90020000010300800" "4e75"),
                         (send, "23ef000400200020" "4e75")):
            cpu.uc.mem_write(at, bytes.fromhex(stub))
        where = lambda pattern, start: 0xFFFF0000 | int.from_bytes(re.search(pattern, code(start), re.S)[1], "big")
        self.given = where(rb"\x41\xf8(..)\x10\xae\xff\xfe", self.memory)
        self.refused = where(rb"\x41\xf8(..)\x11\xbc\x00.\x78\x00", self.memory)
        self.keyed = where(rb"\x4b\xf8(..)\x1b\x46\x00\x01", self.keys)
        self.timer = where(rb"\x41\xf8(..)\x4a\x68\x00\x12", self.keys) + 0x12
        # Its seed and its key are items 7 and 8 of what it keeps about itself.
        find_item = int.from_bytes(re.search(rb"\x70\x07\x2f\x00\x4e\xb9(....)", code(self.keys), re.S)[1], "big")
        model = sim.Ecu(img)
        for item, value in ((7, model.seed), (8, model.key)):
            cpu.call(find_item, item)
            at = int.from_bytes(cpu.uc.mem_read(cpu.uc.reg_read(m68k.UC_M68K_REG_D0), 4), "big")
            cpu.uc.mem_write(at, value.to_bytes(2, "big"))
        return cpu, model

    def answer(self, cpu: Cpu, message: bytes) -> bytes:
        """What the ECU's own code says to this message, without the header."""
        cpu.uc.mem_write(self.MESSAGE, bytes([len(message)]) + message + bytes(16))
        cpu.uc.mem_write(self.SENT, bytes(4))
        cpu.call(self.memory if message[3] == 0x23 else self.keys)
        sent, read = int.from_bytes(cpu.uc.mem_read(self.SENT, 4), "big"), lambda at, n: bytes(cpu.uc.mem_read(at, n))
        if sent == 0x2F:
            return b"\x63" + read(self.given, 6)
        if sent == 0x31:
            return b"\x67" + read(self.keyed + 1, read(self.keyed, 1)[0])
        self.assertEqual(sent, 0x3B)
        return b"\x7F" + read(self.refused + 1, read(self.refused, 1)[0])

    def both(self, name: str):
        cpu, model = self.ecu(name)

        def ask(body: str) -> bytes:
            message = b"\x6c\x10\xf0" + bytes.fromhex(body)
            model.outbox.clear()
            model.receive(message, 10400)
            said = self.answer(cpu, message)
            self.assertEqual(model.outbox.popleft()[3:], said, f"{name}: the simulated ECU, asked {body}")
            return said
        return cpu, model, ask

    def test_it_hands_out_the_calibration_and_no_other_flash(self):
        for name in ALL:
            with self.subTest(name):
                _, model, ask = self.both(name)
                for at in (0x8000, 0x8001, 0x934C, 0xFFFE, 0x10000, 0x14056, 0x18A46, 0x1FFFC):
                    self.assertEqual(ask(f"23{at:06x}01"), b"\x63" + at.to_bytes(3, "big")[1:] + model.flash[at:at + 4])
                for at in (0x4056, 0x7FFD, 0x7FFF, 0x1FFFD, 0x20000, 0x24100, 0x90000, 0xFF7FFF, 0xFFBFFD, 0xFFC002):
                    self.assertEqual(ask(f"23{at:06x}01"), b"\x7F\x23" + at.to_bytes(3, "big") + b"\x01\x31")
                # With a 04 at the end, as an earlier Samson asked, it says 12: that it does not understand.
                for wrong in ("2300800004", "2300800000", "2300800002", "23008000", "230080000101"):
                    self.assertEqual(ask(wrong)[-1:], b"\x12", wrong)

    def test_what_it_says_to_a_key(self):
        for name in ALL:
            with self.subTest(name):
                cpu, model, ask = self.both(name)
                seed, right, wrong = b"\x67\x01" + model.seed.to_bytes(2, "big"), f"2702{model.key:04x}", f"2702{model.key ^ 1:04x}"
                self.assertEqual(ask("2701"), seed)
                self.assertEqual(ask(wrong), b"\x67\x02\x35")
                self.assertEqual(ask("2701"), seed)
                self.assertEqual(ask(wrong), b"\x67\x02\x36")
                self.assertEqual(ask("2701"), b"\x67\x01\x37", "for the next ten seconds")
                self.assertEqual(int.from_bytes(cpu.uc.mem_read(self.timer, 2), "big"), 0x9FE)
                cpu.uc.mem_write(self.timer, bytes(2))
                model.locked_out, model.wrong_keys = False, 0
                self.assertEqual(ask("2701"), seed)
                self.assertEqual(ask(right), b"\x67\x02\x34")
                self.assertEqual(ask("2701"), b"\x67\x01\x00\x00")
                self.assertEqual(ask(wrong), b"\x67\x02\x34", "it is open already")


@unittest.skipUnless(unicorn and all(importlib.util.find_spec(m) for m in ("usb", "serial", "numpy")), "needs unicorn, pyusb, pyserial and numpy")
@dumps.needed
class WhoItIs(unittest.TestCase):
    """The routine that answers Mode 3C, in every version of the software that there is a read of. Samson asks it when
    it can't load its own program, and image.TOLD says what the answers are."""

    ROUTINE = re.compile(rb"\x4e\x56\xff\x48\x48\xe7\x3f\x1c\x1c\x2e\x00\x0b\x1d\x7c\x00\x01\xff\xff\x49\xf8(..)", re.S)

    def test_the_answers_are_what_samson_takes_them_for(self):
        from pcm_tuner import sim
        for name in ALL:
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
