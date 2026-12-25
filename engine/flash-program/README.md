# The flash program

Samson reads and writes the ECU with a small program that it loads into the ECU's RAM. There are two of them:

| | `pcm32u_write_kernel.bin` | `samson_flash.bin` |
|---|---|---|
| Where it comes from | based on the kernels of [PCM Hammer](https://github.com/PcmHammer/PcmHammer) | written for Samson, MIT License |
| Is it in this repository? | **No**, and not in anything you can download. Their license does not allow passing it on outside PCM Hammer | Yes, with its source, and in the installers |
| Has it written a real ECU? | Yes, in July 2026 | **Not yet.** Only simulated ones |
| When does Samson use it? | If you have the file and put it in this folder | Only if you [ask for it](#samsons-own) |
| Can it read over an OBDLink? | No. It has only ever run at the high bus speed, which an OBDLink doesn't have | Yes. It works at both speeds. Samson never flashes at the normal one |

With neither of them in use, Samson can test the cable, identify an ECU, read its calibration by asking the ECU's own software,
tune that, switch trouble codes and build files for a bench programmer or another cable tool. It can't read a whole ECU
or write to one.

Samson only uses the exact versions whose SHA-256 is in `PROVEN` in `../pcm_tuner/live.py`. `npm run pack` makes an app
with the first one for your own use; the installers only have Samson's own.

`stage1.s` is the loader that starts them. That is Samson's own, and `stage1.bin` is built from it.

## Samson's own

**It is switched off until you ask for it.** To switch it on, close Samson and start it from a terminal like this. It
stays on until you close it. An installed copy:

```
# Mac
SAMSON_OWN_PROGRAM=1 "/Applications/Samson for PCM32U.app/Contents/MacOS/Samson for PCM32U"

# Linux
SAMSON_OWN_PROGRAM=1 ./Samson-*.AppImage --no-sandbox

# Windows, in the Command Prompt
set SAMSON_OWN_PROGRAM=1
"%LOCALAPPDATA%\Programs\samson-for-pcm32u\Samson for PCM32U.exe"
```

From source:

```
SAMSON_OWN_PROGRAM=1 npm run dev:sim     # with the simulated ECU
SAMSON_OWN_PROGRAM=1 npm run dev         # with a real one
```

To finish a write that was cut off, Samson does not need it: what already runs in the ECU is enough. So if Samson or the
computer has crashed, it doesn't matter how you start it again.

**No real ECU has run it yet. The first one should be a spare, on the bench: [BENCH_TEST.md](BENCH_TEST.md) says how.**

The top of `samson_flash.s` lists the messages it answers, and what keeps an ECU safe whatever it is told. In short: it
can change two of the 19 sectors, the calibration (`0x8000-0xFFFF`) and the spare one (`0xE0000-0xEFFFF`), and no
others. It copies the calibration only from the spare sector, only after the copy there was checked. It compares every
word it programs. And it doesn't restart an ECU whose calibration it has erased and not completely replaced.

### Building it

`python3 build.py`, with GNU binutils for the 68000 family. It is assembler and has no addresses to fill in, so the
result does not depend on a compiler: `python3 build.py --check` tells whether `samson_flash.bin` is what the source
gives. After a change, put the new SHA-256 into `../pcm_tuner/live.py` and the fingerprint of the messages that load it
into `../tests/test_live.py`, and run the tests.

### Testing it

`../tests/test_flash_program.py` and `../tests/test_flash_program_hardware.py` need neither a dump nor the other
program. They run it on `../tests/strict_ecu.py`, an emulated processor with a flash chip that takes its time and can
fail, a bus controller with little room, watchdogs, and a power supply that can be cut.

### Where the knowledge came from

It was written from scratch in December 2026, from these sources:

* **The messages** and their answers: the app's side of the conversation, `../topdon_x3/tech2_flash_kernel.py` and
  `../pcm_tuner/live.py`. The reason codes are those of SAE J2190. The ECU's own software uses them too.
* **The flash chip:** AMD's data sheet of the Am29F800B, publication 21504, revision E8. Sectors, commands, status bits,
  times, and the way to poll.
* **The processor:** Motorola's MC68332 user's manual. Watchdog, chip selects, exceptions.
* **The board:** the software in the ECU itself, which works with the same hardware. It programs its own ID pages, and
  its boot code sends long messages. That shows which chip select is the write strobe and what goes into it, how both
  watchdogs are fed, and what the registers of the J1850 controller mean. All eight calibrations that were at hand, from
  2001 to 2003, do it in the same way. Only facts about the hardware were taken from there, no code.
* **What works in a real ECU:** the read-only program that Samson's author wrote earlier. It sends its messages in the
  same way, and feeds the watchdogs only every 26 milliseconds.
* **The simulator** `../pcm_tuner/sim.py`, with the registers a flash program needs.

No data sheet of the J1850 controller could be found, so that part rests on the ECU's own software alone. The other
flash program, PCM Hammer's source code and its forum were not opened or searched for this.
