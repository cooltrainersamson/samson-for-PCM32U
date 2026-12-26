# Samson for PCM32U

Open-source tuning tool for the Delphi 68332-based PCM32U ECU in Isuzu and GM
vehicles (2002–2004 Rodeo/Trooper/Axiom and siblings). It reads the ECU through
the OBD-II port, edits its fuel and spark tables, and writes the result back.

> **An early version, with [installers for Windows, Mac and Linux](#download).** With them you can
> identify the ECU, read its calibration [over any cable](#supported-hardware), tune it, switch
> trouble codes, and build files for a bench programmer or another cable tool.
>
> **Writing to an ECU and reading a whole one are off until you [turn flashing on](#turning-flashing-on).**
> They take a small program that runs inside the ECU. [Samson's own](engine/flash-program/README.md) is
> included, but no real ECU has run it yet, so the first one should be a spare on the bench. The program
> that has written a car is based on PCM Hammer's, whose license doesn't allow passing it on.
>
> **The app has not written to a car yet.** Its way of writing was used on one car from
> the command line, and the app has been tested against a simulated ECU that runs
> the real flash program. Until it has done the same on a car, have a bench
> programmer within reach.

## Why this exists — right to repair

Samson is a diagnostic tool built to support **right to repair** for
owners of a specific, aging fleet of vehicles. Modern vehicles embed
technological protection measures that prevent owners from inspecting,
diagnosing, or understanding the computers in cars they legally own. For the
2002–2004 Isuzu and GM vehicles this tool targets, the manufacturers walked
away from dealer support more than a decade ago, and the remaining community
of owners and independent mechanics has been left without viable first-party
diagnostic options.

This project exists to chip away at that problem for one specific ECU
platform — the Delphi PCM32U — by providing an open, auditable, cross-platform
diagnostic tool that owners can run on their own hardware, against their own
vehicles, to understand their own property.

Samson started out read-only. With flashing turned on it can now also write
a calibration to the ECU; [Safety](#safety) says how it keeps a write from leaving an
ECU dead, and what it can't protect you from.

## Download

Get the file for your computer from the
[newest release](https://github.com/cooltrainersamson/samson-for-PCM32U/releases/latest).
Everything Samson needs is in it.

| Your computer | File |
| --- | --- |
| **Windows** 10 or later | `Samson-…-Windows-x64.exe` |
| **Mac with an Apple chip**, macOS 12 or later | `Samson-…-macOS-arm64.dmg` |
| **Mac with an Intel processor**, macOS 12 or later | `Samson-…-macOS-x64.dmg` |
| **Linux** as new as Ubuntu 22.04 or Debian 12 | `Samson-…-Linux-x86_64.AppImage` |

Samson has no paid certificate from Microsoft or Apple, so your computer warns you the first time.
Go on only if the file is from the page above.

* **Windows:** click **More info**, then **Run anyway**. If your adapter gets no COM port in the
  Device Manager, install the driver of its maker.
* **Mac:** drag Samson to Applications, open it, and close the warning. Then open System Settings →
  Privacy & Security, scroll down and click **Open Anyway**.
* **Linux:** make the file executable and start it. On Ubuntu 24.04 and later it needs `--no-sandbox`,
  because they don't let apps like this one set up their sandbox:

  ```
  chmod +x Samson-*.AppImage
  ./Samson-*.AppImage --no-sandbox
  ```

  Linux also keeps cables to itself until you allow them. For an OBDLink or ELM327, do this and restart
  the computer (on Arch Linux the group is `uucp`):

  ```
  sudo usermod -a -G dialout $USER
  ```

  For a TOPDON X3, do this and plug it in again:

  ```
  echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="a8a8", ATTR{idProduct}=="2534", MODE="0666"' | sudo tee /etc/udev/rules.d/70-topdon-x3.rules
  ```

When it starts, Samson looks for a newer version. On Windows and Linux it downloads that by itself and
installs it when you quit. On a Mac it only tells you.

## What it does

1. **Connect** tests the cable and the ECU, and says what Samson can do with
   [that cable](#supported-hardware).
2. **Read** shows which ECU it is, saves all 1 MB of it (about 6 minutes) or backs
   up only the 32 KB calibration (under a minute). While flashing is off, or over
   other cables, it reads [only the calibration](#only-the-calibration), which takes 15
   to 45 minutes. Reading changes nothing.
3. **Tune** edits the calibration tables of a saved read.
4. **Codes** switches trouble codes off, for example after a manual swap.
5. **Flash** writes the tune to the ECU, or puts an earlier calibration back.
6. **Report** has the steps and the wire log of the last run, to save or share.

Flashing and reading a whole ECU take a [flash program](engine/flash-program/README.md), and that is off until you
[turn flashing on](#turning-flashing-on). Identifying an ECU and reading its calibration take none: then Samson asks the
ECU's own software.

### Tune

Open a read and Samson shows what it found: the car the ECU was made for, whether the read
is good, and where every table is. A damaged read is explained: half of it missing because a
pin had no contact, blank parts, or a checksum that doesn't match.

Then select cells and type a value, or use Add, Change by %, Interpolate and Smooth.
Copy and paste works with spreadsheets. Your dump is never changed: a `.tune` file
holds only your edits, not the ECU's firmware.

| | Tables |
| --- | --- |
| **Fuel** | MAF sensor curve and correction, airflow and manifold pressure models, open-loop mixture, from when on the rear oxygen sensors count |
| **Full throttle** | mixture, and the throttle, delay and RPM at which it starts |
| **Spark** | main and idle timing, with their coolant and intake air corrections |
| **Limits** | rev limiter while driving and standing still, speed limiter |
| **Idle** | target speed by coolant temperature: in gear, with extra load, in Park or Neutral |
| **Injectors** | flow, and the corrections for battery voltage and short pulses |

Samson has no list of calibrations. It recognizes the code in your ECU that uses each
table, reads the address from it, and checks the table's size and scales. So it doesn't matter
where a calibration keeps them. What can't be proven in your ECU is not shown, and you see why.

All 27 were found in every good read so far: eight calibrations from 2001 to 2003 for the
Rodeo, Rodeo Sport, Trooper and Axiom, 3.2 and 3.5 liters, automatic and manual. No good read
from another year was available. The damaged one of a 2000 Rodeo has the software version of
the 2001 ones. If yours has a version that Samson hasn't seen before, it says so.

Not covered: cranking and after-start fuel, the fuel cut when coasting, knock control and the
transmission.

The limits on each table only catch typing mistakes. They are **not** safe-tune
limits.

**Build tuned files** makes files for other tools: a full 1 MB image for a bench
programmer and a 32 KB file for a cable flasher.

#### Only the calibration

An ECU hands out its calibration to anybody who asks, four bytes at a time. That is slow,
but it needs no key and no flash program, and works over any cable. The calibration has
all tables and trouble codes, so it is enough to tune an ECU and to build the 32 KB file.
It is not enough to flash with Samson, which wants a full read first.

The code that shows where the tables are is not in such a read. So here Samson has to know
the ECU's software version from a full read. It knows five: `SWI1A02D01`, `SWI15V05D4`,
`SWI2JV00F0`, `SWI15V09F0`, and the one that calls itself `90506365`. With another one it
can still read the calibration and check it.

### Codes

The list comes out of the ECU itself. These can be switched off:

* the 22 automatic-transmission codes that Isuzu's own manual-transmission
  calibration has off,
* cruise control switches and the traction control message,
* after you have confirmed that you answer for it: the 31 codes that watch the emission
  controls, which are catalysts, rear oxygen sensors, fuel vapor and EGR. Isuzu's own
  calibrations for outside the US have 23 of them off. **In many countries, the US among
  them, the law forbids this in a car that is used on public roads.** Finding out what
  applies to your car [is up to you](#regulatory-context).

All others stay on: the ECU's checks on itself, throttle and pedal protection, the
immobilizer, and whatever watches the engine. The ECU doesn't only light a lamp by those.
With the airflow sensor's codes off, for example, it would not notice that the sensor is
dead, and not change to its backup for it.

### Flash

The ECU gets every table and code as Samson shows it. Anything Samson doesn't show
stays as it is in the ECU at that moment, so what another tool put in survives.

Writing takes two steps:

1. **Prepare.** Samson backs up the calibration in the ECU, copies the new one to a
   spare part of the ECU's flash and has the ECU check it. What the ECU runs on is not
   touched, and you can still cancel.
2. **Write.** The ECU copies it over the calibration it runs on, checks it and
   restarts. This takes a few seconds.

The backup, the calibration that was written and a report are saved next to your dump.

#### Turning flashing on

Click **Turn on flashing…** in **Flash** or **Read**. Samson says what that means and asks you to accept it. After that it
can flash and read whole ECUs, also the next time you start it, until you click **Turn off** in **Flash**.

It is off at first because it uses [Samson's own flash program](engine/flash-program/README.md), which has only run in
simulated ECUs so far. If that fails in the wrong moment, the ECU is dead until its chip is written with a bench programmer.
So try it on a spare ECU first: [BENCH_TEST.md](engine/flash-program/BENCH_TEST.md) says how, step by step, and which of the
steps can do harm.

## Supported hardware

What is in the last two columns works once you have [turned flashing on](#turning-flashing-on).

| Cable | Identify, read the calibration | Read a whole ECU | Flash |
| --- | --- | --- | --- |
| **TOPDON RLink X3** | yes | yes | yes |
| **OBDLink** SX, EX, LX, MX+ (not CX) | yes | yes, in about 18 minutes | never |
| **ELM327** and its copies, USB or Bluetooth | yes | no | never |

* **Why not flash over all of them?** Samson only flashes at the high bus speed, 41.6 kbit/s.
  On this bus, OBDLink and ELM327 adapters only have the normal one, 10.4. The speed of the
  adapter's port, up to 921600 for some, is another thing: that is only between the adapter
  and your computer.
* **Why can't an ELM327 read a whole ECU?** That takes a small program that is loaded into the
  ECU, and an ELM327 can't send messages that long. Some cheap copies can't do this bus,
  J1850 VPW, at all, although they say so.
* **OBDLink and ELM327 are new and have not met a real ECU yet**, only simulated adapters that
  behave as their manuals say. An earlier tool of the author's did read a calibration with the
  same questions, over an OBDLink EX, and every byte was right. If you try one, please
  [send the report](#how-to-help).
* **Some ECUs may refuse.** All eight calibrations that Samson was tested on hand themselves
  out. One 2003 Rodeo has said no, to an earlier version that asked in another way.
* If Samson doesn't recognize your adapter, it lets you choose the port. Over Bluetooth, pair
  the adapter with the computer first. Adapters that only have Bluetooth LE don't work.
* Support for the OBDX Pro is planned.
* **Computer:** every release is installed and started on Windows, Mac and Linux, but without a
  cable. With a real cable Samson has only been used on a Mac with an Apple chip. Windows may have
  a driver for the TOPDON X3 that keeps Samson out.
* **Vehicles:** 2002–2004 Isuzu Rodeo / Rodeo Sport / Trooper / Axiom, Frontera, and
  GM siblings that use the J1850 VPW bus and the Delphi PCM32U ECU. If your vehicle
  uses CAN instead of J1850 VPW, this tool will not work.

## Quick start

1. Plug the cable into the vehicle and your computer, and connect a battery charger. Key on, engine
   **off**.
2. **Connect:** click **Test cable**. If Samson doesn't find your adapter, choose its port.
3. **Read:** click **Read calibration…**. If it is cut off, read it again: as long as Samson is open, it
   goes on where it was.
4. Click **Open it in Tune** and make your edits.
5. **Build tuned files** gives you the new calibration as a 32 KB file for another cable flasher.

If you have a bench programmer, read the whole ECU with that, and open this read in **Tune**. Then
you also get a 1 MB image to write back with it.

With a TOPDON X3, Samson can do all of it:

1. **Read:** click **Turn on flashing…** and [read what it says](#turning-flashing-on). You only do this once.
2. Click **Read ECU…**. This read is your way back, so keep a copy somewhere else. Samson won't flash
   an ECU without a good full read of it.
3. Click **Open it in Tune** and make your edits.
4. **Flash:** click **Prepare the flash**, read what it says, then **Write to the ECU**.
5. Key off for ten seconds, then start the engine.

To go back, choose **Put a calibration back…** in Flash and pick the
`.before.sa3.bin` file.

## Safety

What Samson does to keep a write from leaving the ECU dead:

* It won't flash without a full read of the same ECU that passes the ECU's own
  checksum. It compares ID, serial, VIN and software.
* The new calibration goes to a spare sector first. Only after the ECU has verified it
  there can it be written.
* It refuses to erase or write anything but the calibration and the spare sector. The
  program it runs in the ECU also refuses to erase the boot sector and the ECU's code.
* If a write is cut off, the ECU keeps running Samson's flash program and is not
  restarted. **Finish the write** picks it up again, even after the app or the cable
  was restarted.
* It keeps the computer awake and warns before you quit.

What it can't protect you from:

* **Losing power during the few seconds of the write.** An ECU that starts on half a
  calibration goes silent and needs a bench programmer.
* **A bad tune.** Samson checks that a calibration is intact, not that it is good for
  your engine.

## Privacy

* No telemetry, no cloud sync, no auto-upload. When it starts, Samson goes online for two things: a newer
  version of itself on GitHub, and its fonts from Google. It works without them too.
* Reports show only the last digits of the VIN and serial, and leave out file paths and
  the codes that unlock the ECU. Nothing leaves your computer unless you share it.

## How to help

Reports from ECUs other than the ones named above, from OBDLink and ELM327 adapters, and
from ECUs that don't hand out their calibration are the most useful. Email the saved
`.md` report to **cooltrainersamson@gmail.com**, with the vehicle's year, make and model
and any modifications (intake, exhaust, MT swap, etc.). Look through it before you
share it.

## Building from source

```
npm install
npm test             # unit tests of the app
npm run test:engine  # and of the engine
npm run typecheck    # TypeScript strict check
npm run dev          # launch in dev mode with hot reload
npm run dev:sim      # the same, with a simulated ECU instead of a car
npm run build        # production build (out/)
npm run build:engine # package the engine, and check that it is complete
npm run pack         # an app for your own use, with the flash program if you have it
npm run dist:mac     # the installer. dist:win and dist:linux do it on those systems
npm run try:installer # install it, start it and have it do some work
```

Requires Node 22+ and npm 10+. The work with dumps and the ECU is done by the Python
engine in [`engine/`](engine/README.md). Tuning a dump needs nothing but Python 3.9 or
later. For cables it needs two packages, and for the TOPDON X3 libusb as well:

```
python3 -m pip install -r engine/requirements.txt
brew install libusb     # or, on any system: python3 -m pip install libusb-package
```

The tests, the simulated ECU and packaging need `engine/requirements-dev.txt` instead.
Set `PCM_TUNER_PYTHON` to use another Python. The installers for all systems are made
on GitHub: [release.yml](.github/workflows/release.yml) says how.

The simulated ECU really runs the flash program, on an emulated processor. So with
`npm run dev:sim` you can try everything, flashing included. Put
`SIM_ADAPTER=obdlink` or `SIM_ADAPTER=elm327` in front to see what those adapters can do.

## Architecture

```
src/
  main/           Electron main process: windows, files, runs the engine
  preload/        contextBridge (typed window.samson API)
  renderer/       React 19 UI, one file per tab
  shared/
    ipc/          What the app and the engine say to each other
    tune/         Tune edits, undo, copy and paste, tune files
    pcm32u/       Names of the trouble codes

engine/
  pcm_tuner/      The engine
    bridge.py     Commands in, events out, reports
    image.py      Dumps: identify, check, build
    tabledefs.py  The calibration tables, and how each is verified
    dtc.py        The ECU's list of trouble codes
    layouts.py    Where known software keeps everything, for a read of only the calibration
    live.py       Sessions with the ECU: identify, read, flash, recover
    transport.py  Finds the cable that is plugged in
    serial_adapter.py  OBDLink and ELM327 adapters
    sim.py        The simulated cables and ECU
  topdon_x3/      The driver for the X3
  flash-program/  The programs that run in the ECU. Samson's own, still on trial, is included
  tests/
```

The rest of `shared/` (`elm327`, `kwp`, `scanner`, `seedkey`, `transport`,
`mock-ecu`, `report`, `orchestrator`) is the earlier ELM327 diagnostic. The app no
longer uses it; the scripts in `scripts/` do.

## Trademarks and affiliation

This project is not affiliated with, endorsed by, sponsored by, or otherwise
connected to General Motors, Isuzu, Delphi, Aptiv, Hitachi Astemo, or any
vehicle or powertrain manufacturer. References to third-party products,
services, protocols, and file names — including TIS2000, DllSecurity.dll,
PCM32U, I-TEC, KWP2000, J1850 VPW, OBDLink, and ELM327 — are used solely for
identification and interoperability purposes. All trademarks are the property
of their respective owners. See [NOTICE](NOTICE) for the full attribution
and non-affiliation statement.

## Regulatory context

**U.S. users:** Circumvention of technological protection measures on lawfully
acquired motor vehicles for the purposes of diagnosis, repair, and lawful
modification is the subject of temporary exemptions adopted by the Librarian
of Congress under 17 U.S.C. § 1201. These exemptions have been repeatedly
renewed, most recently in the Ninth Triennial Rulemaking, effective
October 28, 2024.

**Users outside the U.S.** are responsible for compliance with the laws of
their own jurisdiction.

**Emissions codes:** switching off the trouble codes of catalysts, oxygen
sensors, fuel vapor or EGR can be illegal in a vehicle that is used on public
roads. In the U.S. it is, under the Clean Air Act, and other countries have
similar rules. Samson asks you to confirm that you know the rules that apply to
your vehicle, and leaves the decision and the responsibility to you.

Regardless of jurisdiction, users are solely responsible for compliance with
all applicable emissions, warranty, safety, and vehicle-modification laws and
regulations. This software is provided "AS IS" — see [LICENSE](LICENSE) for
the full warranty disclaimer and limitation of liability. Nothing in this
README constitutes legal advice.

## License

MIT. See [LICENSE](LICENSE) for the full license text and [NOTICE](NOTICE)
for attribution and trademark information. Samson's own flash program is part of it.
The one based on PCM Hammer's has another license and is not included.
The license texts of everything else in an installed Samson are in its folder `licenses`.
