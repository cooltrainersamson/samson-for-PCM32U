"""pcm_tuner.tabledefs — the tables Samson shows and edits, each proven from the ECU's own code.

Names, units and axes come from the ECU's OBD-II data table (0xBFBC0 in DNYY), whose routines say which word in
RAM is which quantity and at what scale, followed through the code to the tables:

    engine speed      $9198   raw / 8 RPM        manifold pressure  $923A   raw / 256 kPa
    coolant temp      $92CC   raw / 128 C        intake air temp    $9140   raw / 128 C
    measured airflow  $921A   raw / 256 g/s      throttle           $9264   raw / 327.68 %
    timing advance    $A202   raw / 128 deg

  Fuel   sensor frequency -> `maf` -> $921A, times `maf_trim` -> $95E8, the airflow that sets
         fuel in steady running. `air_model` (times `air_model_iat`) and `map_model` only take
         over in quick throttle changes, or when the airflow sensor has failed.
  Spark  `spark_main` + `spark_ect` + `spark_iat`, or `spark_idle` + `spark_idle_ect` +
         `spark_iat` if that is lower while the ECU controls idle speed. The sum is held to
         0..50 deg, then each cylinder's knock retard comes off to give $A202.

The rest was traced in December 2026, from these items of the same data table:

    vehicle speed     $9340   raw / 128 km/h     commanded air-fuel ratio  $9EBA   raw / 2048
    target idle       $9E38   raw / 8 RPM        injector time, bank 1     $9F22   raw / 64 ms

  Mixture    0x540D4 sets $9EBA and 0x55DE0 divides each cylinder's air by it.
             With the oxygen sensors in use: one fixed number (14.6).
             Without them: `afr_open` x `afr_open_ect`, less an enrichment that fades after a start.
             At full throttle, while $9EB8 is set: `pe_afr` x `pe_ect`, or the line above if that is
             richer. $9EB8 is set when the throttle stays above `pe_throttle` for `pe_delay`, or at
             once if it is above `pe_throttle` + `pe_skip` or fully open, or from `pe_rpm` on. The
             ECU itself reports $9EB8 as "open loop due to driving conditions" (item 0003, 0xC3378).
             Timers count 1/64 s: the loop at 0x27062 has 16 slots, runs them 8 times a second and
             counts in every other slot (0x26A20).
             The mixture the front oxygen sensors hold is shifted a little by the rear ones (0x56E7A, and
             0x58E6C for the other bank), unless one of them has a trouble code, or the coolant is no warmer
             than `rear_o2`. Isuzu's calibrations without those trouble codes have 200 C there.
  Injectors  0x5612C: time = fuel x 64000 / 32768 x 8192 / `inj_flow`, x `inj_volts`, x `inj_short`.
             Air and fuel are raw / 32768 g, so `inj_flow` is raw / 8192 g/s. Nothing is added to the
             time on its way to the injectors (0x5D3AA, 0x29C1C): there is no dead time table.
  Limits     0x5B62E compares engine speed with `rev_limit` and vehicle speed with `speed_limit`.
             0x5C0A0 compares engine speed at a standstill (0x2D1C0: up to 2 km/h), not in gear, from
             5 s after the start. 0x5B2DC then writes zero as the fuel of every cylinder (0x5B3EC).
             Below 10 km/h 0x5B60C skips the first comparison, so from 2 to 10 km/h there is no limit.
  Idle       0x53762 picks one of three curves by coolant temperature for $9E38: automatic in Park or
             Neutral, or else one of two by a switch input. That switch is probably the power
             steering pressure switch; nothing else in the code uses it.

  tests/test_ecu_code.py runs these routines of the ECU on edited calibrations and compares the results.

Some places in the calibration look like something they are not. These are left out on purpose (DNYY):
  * 0x8532, a pair that looks like a rev limiter: compared with coolant temperature at 0x2B98E. It switches
    the coolant sensor between its cold and hot ranges at 50.0 / 39.5 C.
  * 0x13BA8.., maps that look like spark: automatic-transmission line pressure ($AD5A, raw / 16 kPa, which
    data item 19C6 reports in whole psi).
  * 0x83A0, a map that looks like warm-up enrichment: intake pressure drop, used to learn barometric pressure.
  * 0x11250 / 0x11060, maps that look like torque: a valve flow model (actuator command x pressure ratio).

How a table is found in an ECU, whether or not anyone has seen its calibration before:

  1. The ECU's own data table says which words in RAM are engine speed, vehicle speed and airflow.
  2. CODE holds the instructions that use each table. The image must hold them exactly once. They
     name the table's address, so it is found however far it has moved.
  3. The header at that address must have the right size.
  4. The routine those instructions are in must take its place in the table from the very axis shown
     here: it reads the axis record itself, or a word in RAM that the ECU computes from that record.

A read of only the calibration has no instructions. There the addresses come from layouts.py, if a full read of that
software version was seen before, and only 3. is left to check.

The calibration code plays no part in this. Anything that is not proven is reported as missing,
never guessed. Offline only; no hardware.
"""
from __future__ import annotations

import functools
import math
import re
from dataclasses import dataclass

from . import layouts

#: The software versions of the good reads there were to test this on, from calibrations of 2001 to 2003.
#: (There is a damaged read of a 2000 Rodeo, which has the first one too.)
KNOWN_SOFTWARE = ("SWI1A02D01", "SWI15V05D4", "SWI15V09F0", "SWI2JV00F0")

SA3_END = 0x10000
CAL_LO = 0x8000
OS_LO, OS_HI = 0x20000, 0xE0000      # the software with its axis records. It ended at 0xC9000 in 2001 and at
                                     # 0xCF100 in 2003; this leaves room for later ones.


@dataclass(frozen=True)
class Axis:
    """A table axis, given as the ECU's own lookup record(s) so its numbers can't be mistyped.

    A record is (count, first, last) for even steps or (count, *breakpoints), in raw counts.
    A curve stored in pieces has one record per piece, each starting where the last ended.
    Rows or columns that are not a quantity have `names` instead."""
    label: str
    per_unit: float = 1
    records: tuple[tuple[int, ...], ...] = ()
    names: tuple[str, ...] = ()

    @property
    def labels(self) -> tuple[str, ...]:
        if self.names:
            return self.names
        raw: list[float] = []
        for count, *points in self.records:
            if len(points) != count:
                first, last = points
                if first > last:
                    first -= 0x10000              # below zero degrees
                points = [first + (last - first) * i / (count - 1) for i in range(count)]
            raw += points[1:] if raw else points
        return tuple(f"{v / self.per_unit:.4g}" for v in raw)


def _points(per_unit: float, *values: float) -> tuple[int, ...]:
    return (len(values), *(round(v * per_unit) for v in values))


def _rpm(*record: int) -> Axis:
    return Axis("RPM", 8, (record,))


def _kpa(*record: int) -> Axis:
    return Axis("Manifold pressure, kPa", 256, (record,))


def _coolant(*record: int) -> Axis:
    return Axis("Coolant °C", 128, (record,))


def _intake(*record: int) -> Axis:
    return Axis("Intake air °C", 128, (record,))


def _throttle(*record: int) -> Axis:
    return Axis("Throttle %", 327.68, (record,))


_RPM_400 = _rpm(19, 0, 57600)
_RPM_TO_6400 = _rpm(17, 0, 51200)
_COOLANT_12 = _coolant(17, 60416, 19456)
_SENSOR = Axis("Sensor Hz", 4, (_points(4, *range(768, 4865, 128)), _points(4, *range(4864, 8961, 128)),
                                _points(4, *range(8960, 9985, 128))))


@dataclass(frozen=True)
class Def:
    name: str                # saved in tune files: never reuse one for a different table
    title: str
    group: str
    hdr: tuple[str, ...]     # what CODE calls the address of its header, one per stored piece
    row_axis: Axis | None    # a map has both axes, a curve one, a single number none
    col_axis: Axis | None
    encoding: str
    unit: str
    decimals: int
    lo: float                # typo guard: edits outside [lo, hi] are refused. These are
    hi: float                # sanity limits chosen for the tool, NOT safe-tune limits.
    about: str
    cells: tuple[str, ...] = ()      # for numbers without a header: what CODE calls each one
    falls: bool = False              # every row must be lower than the one above it

    @property
    def rows(self) -> int:
        return len(self.row_axis.labels) if self.row_axis else 1

    @property
    def cols(self) -> int:
        return len(self.col_axis.labels) if self.col_axis else 1

    def pieces(self) -> list[tuple[str, tuple[int, ...], tuple[tuple[int, ...], ...]]]:
        """(entry of hdr, header words, axis records) of each stored piece. The header is [cols, rows] or
        [count]."""
        if self.row_axis and self.col_axis:
            return [(self.hdr[0], (self.cols, self.rows), self.row_axis.records + self.col_axis.records)]
        axis = self.row_axis or self.col_axis
        return [(h, record[:1], (record,)) for h, record in zip(self.hdr, axis.records)]


@dataclass(frozen=True)
class Table:
    """A Def bound to one image. `words[row * cols + col]` is where that cell is stored: two
    places when it is the point where two pieces of a curve meet."""
    d: Def
    words: tuple[tuple[int, ...], ...]


DEFS: tuple[Def, ...] = (
    Def("maf", "MAF sensor curve", "Fuel", ("MAF_LOW", "MAF_MID", "MAF_HIGH"), _SENSOR, None, "u16_256", "g/s", 2, 0, 255.99,
        "Turns the airflow sensor's frequency into grams of air per second. This is the main fuel "
        "calibration: raising a point adds fuel there, lowering it removes fuel."),
    Def("maf_trim", "MAF correction", "Fuel", ("MAF_TRIM",), _throttle(9, 0, 32768), _RPM_400, "q15_frac", "×", 3, 0.5, 1.5,
        "Multiplies the measured airflow by throttle and RPM. With the sensor curve, this sets fuel in "
        "steady running."),
    Def("air_model", "Airflow model", "Fuel", ("AIR_MODEL",),
        _throttle(*_points(327.68, 0, 6.25, 12.5, 18.75, 25, 31.25, 37.5, 43.75, 50, 62.5, 75, 87.5, 100)), _RPM_400,
        "u16_256", "g/s", 2, 0, 255.99,
        "The airflow the ECU expects. Used in quick throttle changes, and instead of the sensor if the "
        "sensor fails. It does not change fuel in steady running."),
    Def("air_model_iat", "Airflow model: air temperature", "Fuel", ("AIR_IAT",), None, _intake(17, 60416, 19456),
        "q15_frac", "×", 3, 0.5, 1.5,
        "Multiplies the airflow model by intake air temperature, because cold air is denser."),
    Def("map_model", "Manifold pressure model", "Fuel", ("MAP_MODEL",),
        _throttle(*_points(327.68, 0, 6.25, 12.5, 18.75, 25, 50, 75, 100)),
        _rpm(*_points(8, *range(0, 1601, 200), *range(2000, 6401, 400))), "u16_256", "kPa", 1, 0, 105,
        "The manifold pressure the ECU expects. Used only in quick throttle changes."),
    Def("afr_open", "Open-loop mixture", "Fuel", ("AFR_OPEN",), _RPM_TO_6400,
        _kpa(*_points(256, 20, 30, 40, *range(50, 101, 5))), "u16_2048", "AFR", 2, 9, 16,
        "The mixture while the oxygen sensors are not in use, so mostly with a cold engine. Lower is richer. "
        "At full throttle the ECU uses this or the full-throttle mixture, whichever is richer."),
    Def("afr_open_ect", "Open-loop mixture: coolant", "Fuel", ("AFR_OPEN_ECT",), _COOLANT_12, None, "q15_frac", "×", 3, 0.5, 1.2,
        "Multiplies the open-loop mixture by coolant temperature. Lower is richer. Right after a start the ECU "
        "makes the mixture richer still."),
    Def("rear_o2", "Rear oxygen sensors: used from", "Fuel", (), None, None, "s16_128", "°C", 0, -40, 200,
        "Above this coolant temperature, the oxygen sensors behind the catalysts correct the mixture a little. At 200 °C they "
        "never do. Isuzu's calibrations for markets outside the US have that, together with those sensors' trouble codes off.",
        cells=("REAR_FROM",)),
    Def("spark_main", "Main timing", "Spark", ("SPARK_MAIN",),
        _rpm(*_points(8, *range(0, 3201, 200), *range(3600, 7201, 400))), _kpa(18, 3840, 25600),
        "s16_128", "° BTDC", 1, 0, 50,
        "The main timing map. The ECU adds the temperature corrections, holds the result between 0 and "
        "50°, then takes off any knock retard."),
    Def("spark_ect", "Timing correction: coolant", "Spark", ("SPARK_ECT",), _coolant(15, 60416, 16384), _kpa(9, 5120, 25600),
        "s16_128", "°", 1, -20, 20,
        "Added to the main timing by coolant temperature."),
    Def("spark_iat", "Timing correction: intake air", "Spark", ("SPARK_IAT",), _intake(11, 63488, 13312), _kpa(9, 5120, 25600),
        "s16_128", "°", 1, -20, 20,
        "Added to both main and idle timing by intake air temperature. Pulls timing when the air is hot."),
    Def("spark_idle", "Idle timing", "Spark", ("SPARK_IDLE",), None, _rpm(17, 0, 12800), "s16_128", "° BTDC", 1, 0, 50,
        "While the ECU is controlling idle speed, it uses this or the main timing, whichever is lower."),
    Def("spark_idle_ect", "Idle timing correction: coolant", "Spark", ("SPARK_IDLE_ECT",), _coolant(15, 60416, 16384),
        _kpa(8, 5120, 14080), "s16_128", "°", 1, -20, 20,
        "Added to the idle timing by coolant temperature."),
    Def("pe_afr", "Full-throttle mixture", "Full throttle", ("PE_AFR",), _RPM_TO_6400, _throttle(9, 0, 32768),
        "u16_2048", "AFR", 2, 9, 14.7,
        "The mixture once full-throttle enrichment is on. Lower is richer. The open-loop mixture is used "
        "instead where that is richer."),
    Def("pe_ect", "Full-throttle mixture: coolant", "Full throttle", ("PE_ECT",), _COOLANT_12, None, "u16_65536", "×", 3, 0.5, 1,
        "Multiplies the full-throttle mixture by coolant temperature. Lower is richer."),
    Def("pe_throttle", "Enrichment: throttle", "Full throttle", ("PE_THROTTLE",), _RPM_400, None, "throttle", "%", 1, 0, 100,
        "Above this throttle, full-throttle enrichment starts after a delay. Until then a warm engine stays "
        "at the normal mixture of about 14.6, however high the load."),
    Def("pe_delay", "Enrichment: delay", "Full throttle", ("PE_DELAY",),
        Axis("Barometric pressure, kPa", 256, ((7, 19200, 26880),)), None, "u16_64", "s", 2, 0, 60,
        "How long the throttle must stay above the enrichment throttle before enrichment starts."),
    Def("pe_skip", "Enrichment: throttle without delay", "Full throttle", ("PE_SKIP",), _RPM_400, None, "throttle", "%", 1, 0, 100,
        "With this much more throttle than the enrichment throttle, or a fully open one, enrichment starts at "
        "once."),
    Def("pe_rpm", "Enrichment: RPM without delay", "Full throttle", (), None, None, "u16_8", "RPM", 0, 0, 8000,
        "From this engine speed on, enrichment starts at once.", cells=("NOWAIT",)),
    Def("rev_limit", "Rev limiter", "Limits", (), Axis("RPM", names=("Fuel off from", "Fuel back below")),
        Axis("", names=("Driving", "Standing still")), "u16_8", "RPM", 0, 2000, 7200,
        "The ECU cuts the fuel of all cylinders from the first engine speed on and gives it back below the "
        "second. The left column applies at 10 km/h and above, the right one at a full stop, with an automatic only "
        "in Park or Neutral. In between, and when stopped in gear, there is no limit.", cells=("CUT", "PCUT", "RESTORE", "PRESTORE"), falls=True),
    Def("speed_limit", "Speed limiter", "Limits", (), Axis("km/h", names=("Fuel off above", "Fuel back at")), None,
        "u16_128", "km/h", 0, 40, 255,
        "The ECU cuts the fuel of all cylinders above the first speed and gives it back at the second. At 255 "
        "km/h (158 mph) it never acts.", cells=("VCUT", "VRESTORE"), falls=True),
    Def("idle_gear", "Idle speed: in gear", "Idle", ("GEAR",), _COOLANT_12, None, "u16_8", "RPM", 0, 500, 2000,
        "The idle speed the ECU aims for with an automatic in gear, and always with a manual."),
    Def("idle_load", "Idle speed: in gear, extra load", "Idle", ("LOAD",), _COOLANT_12, None, "u16_8", "RPM", 0, 500, 2000,
        "Used instead of the one above while a switch input asks for more idle speed. That is most likely the "
        "power steering pressure switch."),
    Def("idle_park", "Idle speed: Park or Neutral", "Idle", ("PARK",), _COOLANT_12, None, "u16_8", "RPM", 0, 500, 2000,
        "The idle speed the ECU aims for with an automatic in Park or Neutral."),
    Def("inj_flow", "Injector flow", "Injectors", (), None, None, "u16_8192", "g/s", 3, 1, 7.99,
        "Fuel that flows through one open injector. Change this when you fit other injectors. 1 g/s is 7.94 "
        "lb/hr.", cells=("FLOW",)),
    Def("inj_volts", "Injector time: battery voltage", "Injectors", ("INJ_VOLTS",), Axis("Battery, V", 2048, ((17, 0, 52428),)), None,
        "q15_frac", "×", 3, 0.5, 1.999,
        "Multiplies the time the injectors are open, because they open more slowly at low voltage."),
    Def("inj_short", "Injector time: short pulses", "Injectors", ("INJ_SHORT",), Axis("Injector time, ms", 64, ((17, 0, 512),)),
        _kpa(11, 3840, 17920), "q15_frac", "×", 3, 0.5, 1.999,
        "Multiplies short injector times. This ECU has no dead time in milliseconds; this and the battery "
        "voltage table take its place."),
)


#: The instructions that use each table, by which it is recognised in any image. Hex as in the ROM, '.' for a
#: digit that may differ (compilers picked other registers), ~ for one instruction that may differ, +N for up
#: to N (hex) bytes of other code, NAME for a word in RAM and @NAME for an address in the calibration. A name
#: is the same thing everywhere, and =NAME must be known already, from the ECU's own data table or from a line
#: above. RPM_400 is the place on the axis with a step of 400 RPM, and so on.
CODE = (
    # RPM reaches CUT: FAST = 1, until RPM is below RESTORE. SPEED is above VCUT: QUICK = 1, until it is at
    # VRESTORE. Either one: LIMIT = 1.
    "1.38 FAST 660e 3.38 =RPM b.79 @CUT 6414 6016 b.3c 0001 6610 3.38 =RPM b.79 @RESTORE 6504 7.01 6002 7.00 "
    "11c. FAST 6004 4238 FAST 1.38 QUICK 660e 3.38 =SPEED b.79 @VCUT 6214 6016 b.3c 0001 6610 3.38 =SPEED b.79 "
    "@VRESTORE 6304 7.01 6002 7.00 11c. QUICK 1038 FAST 5300 6706 b.3c 0001 6608 11fc 0001 LIMIT 6004 4238 LIMIT",
    # Not in gear, not moving, some seconds after the start: the same with PCUT and PRESTORE for STANDING.
    "1.38 STANDING 4a38 .... 6632 4a38 .... 662c 3.38 .... b.79 ........ 6520 3.38 =RPM b.79 @PCUT 6504 7.01 "
    "6012 3.38 =RPM b.79 @PRESTORE 6206 7.00 6002 7.00 11c. STANDING",
    # The routine that hands out the fuel looks at LIMIT and STANDING first.
    "1038 LIMIT 5300 6740 1038 STANDING 5300 6606 4a38 .... 6732",
    # The airflow sensor's curve is stored in three pieces, which all set AIRFLOW.
    "2.7c @MAF_LOW +20 31c. =AIRFLOW 6000 +100 2.7c @MAF_MID +20 31c. =AIRFLOW 6000 +100 2.7c @MAF_HIGH +20 31c. =AIRFLOW",
    "7.00 3.38 RPM_400 2.4. 3.38 THROTTLE 2.0. 2.7c @MAF_TRIM",
    # The airflow model: its correction, held to 16 bits, then the map itself.
    "3.38 INTAKE_17 2.7c @AIR_IAT +30 6306 3.3c ffff 6002 2.0. 2.0. 2.7c @AIR_MODEL",
    "7.00 1.0. e14. 8.4. 2.7c @MAP_MODEL 7.00 3.15 588d",
    # The mixture by pressure and RPM, then its coolant factor (/ 32768).
    "8.4. 3.38 RPM_6400 2.7c @AFR_OPEN +80 3.38 COOLANT 2.7c @AFR_OPEN_ECT +20 c.c. 720f e2a.",
    # While ENRICH is 1, the mixture by throttle and RPM, then its coolant factor.
    "1.38 ENRICH b.3c 0001 6600 .... 3.38 THROTTLE 3.38 RPM_6400 2.7c @PE_AFR +80 3.38 COOLANT 2.7c @PE_ECT",
    # The correction by the rear sensors is skipped while a front or a rear one has a fault, or up to REAR_FROM.
    "1.38 .... 1.39 .... .... 1.38 .... 4fef 000c 4a0. 6600 .... 4a0. 6600 .... 1.0. 5300 6614 +140 3.38 .... b.79 @REAR_FROM 6f00",
    # ENRICH = 1: with PE_SKIP more throttle than PE_THROTTLE, from NOWAIT on, or after PE_DELAY.
    "3.38 RPM_400 2.7c @PE_THROTTLE +20 1038 ENRICH +60 4a0. 6600 .... 2.7c @PE_SKIP",
    "3.38 =RPM b.79 @NOWAIT 6408 b.79 ........ 6508 11fc 0001 ENRICH",
    "11fc 0001 ENRICH 6044 41f8 .... 117c 0001 0002 3.38 BAROMETER 2.7c @PE_DELAY",
    # The timing routine looks up the coolant correction first, then the intake air correction, then the main
    # map, and adds BY_COOLANT to that. (Two other maps with the same pressure axis are not added to anything.)
    "3.38 PRESSURE_9 3.38 COOLANT_15 2.0. 2.7c @SPARK_ECT +60 31c. BY_COOLANT 3.38 INTAKE_11 2.0. 2.7c @SPARK_IAT",
    "3.38 PRESSURE_18 2.7c @SPARK_MAIN +60 3.38 =BY_COOLANT",
    # For the idle timing it is the correction first, then the curve.
    "48e7 .... 3.38 PRESSURE_8 3.38 COOLANT_15 2.7c @SPARK_IDLE_ECT +c0 4a38 .... 6600 .... 3.38 RPM_1600 2.7c @SPARK_IDLE",
    # Target idle by COOLANT: GEAR, or LOAD while a switch is on, or PARK.
    "b.3c 0001 6642 4a38 .... 661e 3.38 COOLANT 2.7c @GEAR 548d 7000 300. 2.00 204d 200. f810 0140 2.00 603a "
    "3.38 COOLANT 2.7c @LOAD 548d 7000 300. 2.00 204d 200. f810 0140 2.00 601c 3.38 COOLANT 2.7c @PARK 548d",
    # Fuel x 64000 / 32768, before it is divided by FLOW.
    "e388 e188 2.00 e588 9.80 eb88 d.80 700f e0a. ~ 6306 3.3c ffff 6002 2.0. 3.39 @FLOW",
    # BATTERY is set by the routine just before the one that divides by FLOW and then uses it.
    "3.38 VOLTS 2.7c @INJ_VOLTS +20 31c. BATTERY +100 6306 3.3c ffff 6002 2.0. 3.39 @FLOW +400 3.38 BATTERY",
    "9.8. 4c41 .00. 3.0. 2.7c @INJ_SHORT 7.00 3.14 4.e. 0004",
    # TRANSMISSION is 1 for an automatic: only then do positions 9 and 10 (Park, Neutral) count.
    "1039 @TRANSMISSION 5300 6618 1038 .... b03c 0009 670e b03c 000a 6708 11fc 0001 .... 6004 4238 .... 4e75",
)
#: How the ECU finds its place on an evenly spaced axis: from the axis record (count, first, last) to a word
#: in RAM. Routines that read tables use that word.
_EVEN = "2.7c @RECORD 3.2. 0002 3.2. 0004 3.1. e14. d.7c feff +40 31c. PLACE"

#: Items 000B to 0010 of the ECU's OBD-II data table, 10 bytes each: item, size - 1, three bytes, and the
#: address of the routine that answers it.
_ITEMS = re.compile(rb"\x00\x0B.{8}\x00\x0C.{4}(?P<RPM>.{4})\x00\x0D.{4}(?P<SPEED>.{4})"
                    rb"\x00\x0E.{8}\x00\x0F.{8}\x00\x10.{4}(?P<AIRFLOW>.{4})", re.S)
_RTS = b"\x4e\x75"


def _u16(img: bytes, a: int) -> int:
    return (img[a] << 8) | img[a + 1]


def _find(img: bytes, want: bytes, lo: int, hi: int):
    """Every word-aligned address of `want` in this part of the image."""
    a = lo - 1
    while (a := img.find(want, a + 1, hi)) != -1:
        if a % 2 == 0:
            yield a


@functools.lru_cache(maxsize=None)
def _code(text: str) -> re.Pattern[bytes]:
    out, seen = b"", set()
    for token in text.split():
        name = token.lstrip("=@")
        if token == "~":
            out += b"(?:..){1,2}"
        elif token[0] == "+":
            out += b"(?:..){0,%d}?" % (int(token, 16) // 2)
        elif not name.isupper():
            for hi, lo in zip(token[::2], token[1::2]):
                out += (b"." if hi == "." else b"[\\x%c0-\\x%cf]" % (ord(hi), ord(hi)) if lo == "." else
                        b"\\x%c%c" % (ord(hi), ord(lo)))
        elif name in seen:
            out += b"(?P=%s)" % name.encode()
        else:
            seen.add(name)
            out += b"(?P<%s>.{%d})" % (name.encode(), 4 if token[0] == "@" else 2)
    return re.compile(out, re.S)


def _in_code(img: bytes, text: str) -> list[re.Match[bytes]]:
    return [m for m in _code(text).finditer(img, OS_LO, OS_HI) if m.start() % 2 == 0]


def _own_words(img: bytes) -> dict[str, int]:
    """Which words in RAM the ECU itself says are RPM, SPEED and AIRFLOW: the only one that the routine
    answering that item reads."""
    out, items = {}, _ITEMS.search(img, OS_LO, OS_HI)
    for name, raw in (items.groupdict() if items else {}).items():
        start = int.from_bytes(raw, "big")
        end = next(_find(img, _RTS, start, start + 0x100), start)
        words = {_u16(img, a + 2) for a in range(start, end, 2) if img[a] >> 4 == 3 and img[a + 1] == 0x38}
        if len(words) == 1:
            out[name] = words.pop()
    return out


def _from_code(img: bytes) -> tuple[dict[str, int], dict[str, int]]:
    """What the names in CODE stand for in this image, and where its code uses each of them. A piece of code
    counts if exactly one place in the image has it and agrees with everything known before."""
    named, used_at = _own_words(img), {}

    def fits(name: str, raw: bytes, must_be_known: bool) -> bool:
        value = int.from_bytes(raw, "big")
        if name in named or must_be_known:
            return named.get(name) == value
        return len(raw) == 2 or CAL_LO <= value < OS_LO

    for text in CODE:
        places = [m for m in _in_code(img, text)
                  if all(fits(name, raw, "=" + name in text.split()) for name, raw in m.groupdict().items())]
        if len(places) == 1:
            for name, raw in places[0].groupdict().items():
                named[name] = int.from_bytes(raw, "big")
                used_at.setdefault(name, places[0].start(name))
    return named, used_at


def is_manual(img: bytes) -> bool | None:
    """Whether the calibration is set up for a manual transmission. None if the code does not tell."""
    known = layouts.of(img)
    at = (known.places if known else _from_code(img)[0]).get("TRANSMISSION")
    return {0: True, 1: False}.get(img[at]) if at is not None else None


def _even_axes(img: bytes) -> dict[bytes, set[bytes]]:
    """{word in RAM: the axis records the ECU computes it from}."""
    out: dict[bytes, set[bytes]] = {}
    for m in _in_code(img, _EVEN):
        at = int.from_bytes(m["RECORD"], "big")
        out.setdefault(m["PLACE"], set()).add(bytes(img[at:at + 6]))
    return out


def _on_axis(img: bytes, even: dict[bytes, set[bytes]], use: int, record: tuple[int, ...]) -> bool:
    """Whether the routine that reads a table at `use` finds its place in it along this axis: before that, it
    reads the axis record itself, or a word in RAM that is computed from that record and no other."""
    want = b"".join(w.to_bytes(2, "big") for w in record)
    start = max(_find(img, _RTS, max(OS_LO, use - 0x1000), use), default=use)
    routine = img[start:use]
    return (any(a.to_bytes(4, "big") in routine for a in _find(img, want, OS_LO, OS_HI))
            or any(records == {want} and re.search(rb"[\x30-\x3f]\x38" + re.escape(place), routine)
                   for place, records in even.items()))


def _cells(img: bytes, d: Def, named: dict[str, int], used_at: dict[str, int] | None,
           even: dict[bytes, set[bytes]]) -> tuple[tuple[int, ...], ...] | str:
    """Where this image stores each cell of `d`, or why that is not proven. `used_at` is None if there is no code to ask
    about its axes."""
    if not all(name in named for name in (*d.hdr, *d.cells)):
        return "the code that uses it was not recognized"
    if d.cells:
        return tuple((named[name],) for name in d.cells)
    out: list[tuple[int, ...]] = []
    for name, header, records in d.pieces():
        data = named[name] + 2 * len(header)
        size = tuple(_u16(img, a) for a in range(named[name], data, 2))
        if size != header:
            return f"it has another size here: {' x '.join(map(str, size[::-1]))} instead of {' x '.join(map(str, header[::-1]))}"
        if used_at is not None and not all(_on_axis(img, even, used_at[name], record) for record in records):
            return "it has another scale here"
        piece = [(data + 2 * i,) for i in range(math.prod(header))]
        if out:
            out[-1] += piece.pop(0)          # the point this piece shares with the one before
        out += piece
    return tuple(out)


def resolve(img: bytes) -> tuple[list[Table], dict[str, str]]:
    """Return (tables verified in this image, {title of each other table: why it is not})."""
    if known := layouts.of(img):
        named, used_at, even = known.places, None, {}
    elif layouts.only_calibration(img):
        why = "this read has only the calibration, and Samson has not seen its software version in a full read yet"
        return [], {d.title: why for d in DEFS}
    else:
        (named, used_at), even = _from_code(img), _even_axes(img)
    cells = {d: _cells(img, d, named, used_at, even) for d in DEFS}
    return ([Table(d, at) for d, at in cells.items() if not isinstance(at, str)],
            {d.title: why for d, why in cells.items() if isinstance(why, str)})


# ---------------------------------------------------------------------------
# Checksum compensation slot
# ---------------------------------------------------------------------------
#: The slot that was used on cars before. Preferred when it is still free.
PROVEN_SLOT = 0x00934C


def find_comp_slot(img: bytes) -> int | None:
    """Find a spare 0xFFFF word for the Table-B checksum, proven inert from THIS image's code.

    The long-used slot 0x934C is not padding: it is a cell of a 13x19 map (DNYY header
    0x9348) that the ECU does read. It is harmless because of what reads it. The map is
    the trip threshold of a check comparing two air estimates:

        cmp.w  <map result>,d6      ; mismatch bigger than the threshold?
        bls    clear
        move.b <enable>.l,d0        ; and is the check switched on (== 1)?
        subq.b #1,d0
        bne    clear

    With the enable byte not 1 the result is ignored, so any cell may hold any value.
    That is what this verifies, build by build. Returns None if any step fails; the caller
    must then refuse to build rather than write the checksum somewhere unproven.
    """
    known = layouts.of(img)
    hdr, enable = known.spare if known else _spare_map(img) or (0, 0)
    if not 0x8000 <= enable < 0x20000 or img[enable] == 1:
        return None
    if not 0x8000 <= hdr < SA3_END or (_u16(img, hdr), _u16(img, hdr + 2)) != (19, 13):
        return None
    free = [w for w in range(hdr + 4, hdr + 4 + 19 * 13 * 2, 2) if _u16(img, w) == 0xFFFF]
    return PROVEN_SLOT if PROVEN_SLOT in free else (free[0] if free else None)


def _spare_map(img: bytes) -> tuple[int, int] | None:
    """The header of that map and the address of its enable byte, from the code above."""
    a = OS_LO - 1
    while (a := img.find(b"\xbc\x78", a + 1, OS_HI)) != -1:        # cmp.w <ram>.w,d6
        if a % 2 or img[a + 4:a + 8] != b"\x63\x12\x10\x39" or img[a + 12:a + 14] != b"\x53\x00":
            continue
        ram = img[a + 2:a + 4]
        store = img.rfind(b"\x31\xc2" + ram, a - 0xA00, a)          # move.w d2,<ram>.w
        load = img.rfind(b"\x28\x7c", store - 0x80, store)          # movea.l #<map>,a4
        if store == -1 or load == -1:
            return None
        return int.from_bytes(img[load + 2:load + 6], "big"), int.from_bytes(img[a + 8:a + 12], "big")
    return None
