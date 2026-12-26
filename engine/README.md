# The engine

This does Samson's work with dumps and with the ECU: it reads, tunes and flashes the Delphi PCM-32U (Isuzu 6VD1 and
6VE1 V6, Motorola 68332, big-endian, 1 MB AM29F800BB flash).

The app starts `python3 -m pcm_tuner.bridge` in this folder and exchanges JSON lines with it. The commands and
events are described at the top of `bridge.py`. For a packaged app, `npm run build:engine` puts all
of this into a folder with a Python of its own, so that the app needs none.

| `pcm_tuner/` | What it does | Cable |
|---|---|---|
| `bridge.py` | commands in, events out, one report per run | |
| `image.py` | opens a dump, says whose it is and what is wrong with it, builds a tune on it | no |
| `tabledefs.py` | the 27 tables, and the code by which each is found in any ECU | no |
| `layouts.py` | where known software keeps everything, for a read that has only the calibration | no |
| `dtc.py` | the ECU's own list of trouble codes, and which may be switched off | no |
| `checksum.py`, `formats.py` | the ECU's checksums, and how its tables store numbers | no |
| `live.py` | a session with the ECU: identify, read, flash, recover | yes |
| `transport.py` | finds the cable that is plugged in | yes |
| `serial_adapter.py` | OBDLink and ELM327 adapters | yes |
| `sim.py` | simulated cables and a simulated ECU | no |

`topdon_x3/` is the driver for the TOPDON RLink X3, worked out from captures of its USB traffic. It needs no
TOPDON software. From the bottom up: `topdon_x3_driver.py` is the USB device, `x3_crc.py` and `shift_crc.py` compute
the checks of its frames, `native_x3_channel.py` makes the frames that carry messages to the ECU, `tech2_process.py`
sends one and waits for the answer, and `tech2_flash_kernel.py` loads the flash program and talks to it.

`serial_adapter.py` makes an OBDLink or an ELM327 look like an X3 to everything above it, except for two things that
`live.py` asks about: `fast`, whether it has the high bus speed, and `loads`, whether its messages are long enough to
load a program into the ECU. Without `fast`, nothing is ever erased or written. That is checked before the ECU is asked
anything, once more in the functions that write, and the flash program itself refuses, because over such an adapter
it is never asked for the flash chip. Without `loads`, or without a flash program, all that is left is what the ECU's
own software does by itself: it says who it is (Mode 3C, `image.TOLD`), and it hands out its calibration, four bytes
at a time (Mode 23, `live.Session.read_slowly`).

`flash-program/` is for the programs that run inside the ECU. Samson's own is there and in the installers, but no real
ECU has run it yet, so it is only used once somebody has turned flashing on in the app (`allow-flashing` in `bridge.py`).
The proven one is based on PCM Hammer's and **not included**. The [README](flash-program/README.md) there says why, and
what works without it.

## An ECU nobody has seen

Nothing is looked up by the name of a calibration or by a fixed address. The top of `tabledefs.py` says how a table
is found; the trouble codes and the checksums are found through the ECU's own code and lists too.

If a table is missing in a good read of some ECU, the app says which and why. Usually its compiler arranged the
instructions differently: compare them with the line in `CODE`, loosen that line, and run the tests. Then add the
software version to `KNOWN_SOFTWARE`, and to `KNOWN` in `layouts.py`, so that reads of only the calibration can be tuned
too. `test_tuner_engine.py` compares that with what the code of a full read says.

## How a flash works

The flash program is loaded into the ECU's RAM. It copies the new calibration to the unused sector at `0xE0000`,
checks it there, then copies it over `0x8000-0xFFFF` and checks that. Only those two sectors are erased or written.
The top of `live.py` says what happens when something goes wrong on the way.

## Tests

```
python3 -m pip install -r requirements-dev.txt
python3 -m unittest discover -t . -s tests
```

None of them touches a real cable. `test_engine.py`, `test_adapters.py` and the two `test_flash_program*.py` run
everywhere, on a made-up ECU. The others need reads of real ECUs, which can't be in a public repository: they hold the
maker's software and somebody's VIN. `tests/dumps.py` lists them. `test_live.py` and `test_live_commands.py` also need
the flash program that is not included; `test_live_own_program.py` runs the same tests with Samson's own.

`test_ecu_code.py` builds tunes and lets the ECU's own routines judge them: at which engine speed the fuel goes off,
and which mixture, idle speed and injector time come out. It also has the routines behind Mode 3C, 23 and 27 say who the
ECU is, hand out its memory and judge a key, and the simulated ECU has to answer the same.

`npm run dev:sim` starts the app with the simulated cable and ECU, and `SIM_ADAPTER=obdlink npm run dev:sim` or
`SIM_ADAPTER=elm327 npm run dev:sim` with another adapter. What that can't show is real timing, electrical noise,
factory software beyond the messages it models, and what the many copies of the ELM327 do differently.
