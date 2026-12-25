"""Real reads of ECUs, for the tests that need them.

They are not in the repository: each one holds the ECU maker's software and somebody's VIN. Without them those
tests are skipped. They go in tests/dumps, which git ignores, or in the folder SAMSON_DUMPS names:

    DNYY DJTF DSPX DNBN DLYW DPYX DHYW axiom .bin   good reads. DLYW is in bench byte order
    DNYY-manual.bin                     DNYY after a manual swap, with its checksum word already used
    DNYY-slow.bin                       DNYY's calibration, read by asking the ECU's own software for four bytes at a time.
                                        That was over an OBDLink in April 2026, and the rest of the file is blank
    DJTF.sa3.bin, DJTF-tune.sa3.bin     DJTF's calibration after a repair, and with a tune
    dead-line.bin                       a 2000 Rodeo, read while one address line had no contact
    twice.bin, partial.bin              reads of which parts came twice, or not at all
"""
from __future__ import annotations

import os
import unittest

FOLDER = os.environ.get("SAMSON_DUMPS") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "dumps")
ALL = ("DNYY.bin", "DJTF.bin", "DSPX.bin", "DNBN.bin", "DLYW.bin", "DPYX.bin", "DHYW.bin", "axiom.bin", "DNYY-manual.bin", "DNYY-slow.bin",
       "DJTF.sa3.bin", "DJTF-tune.sa3.bin", "dead-line.bin", "twice.bin", "partial.bin")


def path(name: str) -> str:
    return os.path.join(FOLDER, name)


def read(name: str) -> bytes:
    with open(path(name), "rb") as f:
        return f.read()


HERE = all(os.path.isfile(path(name)) for name in ALL)
needed = unittest.skipUnless(HERE, "needs the reads that tests/dumps.py lists")
