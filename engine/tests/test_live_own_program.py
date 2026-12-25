"""The sessions of test_live.py and test_live_commands.py once more, with Samson's own flash program. They need the reads
that dumps.py lists, but no other flash program."""
from __future__ import annotations

import unittest

from tests import test_live, test_live_commands
from tests.test_flash_program import OwnProgram

for _module in (test_live, test_live_commands):
    for _name, _case in list(vars(_module).items()):
        if isinstance(_case, type) and issubclass(_case, unittest.TestCase) and _case.__module__ == _module.__name__:
            globals()[_name] = type(_name, (OwnProgram, _case), {
                "__module__": __name__, "__unittest_skip__": not test_live.CAN, "__unittest_skip_why__": test_live.WHY})
del _module, _name, _case


if __name__ == "__main__":
    unittest.main()
