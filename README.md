# Samson for PCM32U

Open-source tuning tool for the Delphi 68332-based PCM32U ECU in Isuzu and GM
vehicles (2002–2004 Rodeo/Trooper/Axiom and siblings). It reads the ECU through
the OBD-II port, edits its fuel and spark tables, and writes the result back.

> **Not released yet.** The builds on the
> [Releases page](https://github.com/cooltrainersamson/samson-for-PCM32U/releases),
> up to v0.1.0-alpha.5, are the earlier read-only ELM327 diagnostic. What is
> described here has to be [built from source](#building-from-source), and that
> needs an engine that is not in this repository yet.
>
> **It has not written to a car yet.** Its way of writing was used on one car from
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

Samson started out read-only. It can now also write a calibration to the ECU;
[Safety](#safety) says how it keeps a write from leaving an ECU dead, and what it
can't protect you from.

## Download

| Platform | File | Notes |
| --- | --- | --- |
| **macOS (Apple Silicon)** | `Samson-for-PCM32U-*-arm64.dmg` | M1/M2/M3/M4. Right-click → Open on first launch. |
| **macOS (Intel)** | `Samson-for-PCM32U-*.dmg` | (the one *without* `arm64`). Right-click → Open on first launch. |
| **Windows** | `Samson-for-PCM32U-Setup-*.exe` | Click "More info" → "Run anyway" on SmartScreen. |
| **Linux** | `Samson-for-PCM32U-*.AppImage` | `chmod +x` then run. If the serial port can't be opened: `sudo usermod -a -G dialout $USER`, then log out and back in. |

Binaries are **unsigned** in this alpha. Your OS will warn you the first time
you open the app — this is expected and safe to bypass.

## What it does

1. **Connect** tests the cable, the ECU and the high speed that everything else needs.
2. **Read** shows which ECU it is, saves all 1 MB of it (about 6 minutes) or backs
   up only the 32 KB calibration (under a minute). Reading changes nothing.
3. **Tune** edits the calibration tables of a saved read.
4. **Codes** switches trouble codes off, for example after a manual swap.
5. **Flash** writes the tune to the ECU, or puts an earlier calibration back.
6. **Report** has the steps and the wire log of the last run, to save or share.

### Tune

Open a read and Samson shows what it found: the car the ECU was made for, whether the read
is good, and where every table is. A damaged read is explained: half of it missing because a
pin had no contact, blank parts, or a checksum that doesn't match.

Then select cells and type a value, or use Add, Change by %, Interpolate and Smooth.
Copy and paste works with spreadsheets. Your dump is never changed: a `.tune` file
holds only your edits, not the ECU's firmware.

| | Tables |
| --- | --- |
| **Fuel** | MAF sensor curve and correction, airflow and manifold pressure models, open-loop mixture |
| **Full throttle** | mixture, and the throttle, delay and RPM at which it starts |
| **Spark** | main and idle timing, with their coolant and intake air corrections |
| **Limits** | rev limiter while driving and standing still, speed limiter |
| **Idle** | target speed by coolant temperature: in gear, with extra load, in Park or Neutral |
| **Injectors** | flow, and the corrections for battery voltage and short pulses |

Samson has no list of calibrations. It recognizes the code in your ECU that uses each
table, reads the address from it, and checks the table's size and scales. So it doesn't matter
where a calibration keeps them. What can't be proven in your ECU is not shown, and you see why.

All 26 were found in every good read so far: eight calibrations from 2001 to 2003 for the
Rodeo, Rodeo Sport, Trooper and Axiom, 3.2 and 3.5 liters, automatic and manual. No good read
from another year was available. The damaged one of a 2000 Rodeo has the software version of
the 2001 ones. If yours has a version that Samson hasn't seen before, it says so.

Not covered: cranking and after-start fuel, the fuel cut when coasting, knock control and the
transmission.

The limits on each table only catch typing mistakes. They are **not** safe-tune
limits.

**Build tuned files** makes files for other tools: a full 1 MB image for a bench
programmer and a 32 KB file for a cable flasher.

### Codes

The list comes out of the ECU's own software. Only these can be switched off:

* the 22 automatic-transmission codes that Isuzu's own manual-transmission
  calibration has off,
* cruise control switches and the traction control message.

The ECU's checks on itself, throttle and pedal protection, and engine and emissions
monitoring stay on.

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

## Supported hardware

* **Cable:** TOPDON RLink X3. Support for the OBDX Pro is planned. ELM327 adapters are
  no longer used.
* **Computer:** a Mac with Apple silicon. The cable driver has not been tried on
  Windows, Linux or Intel Macs.
* **Vehicles:** 2002–2004 Isuzu Rodeo / Rodeo Sport / Trooper / Axiom, Frontera, and
  GM siblings that use the J1850 VPW bus and the Delphi PCM32U ECU. If your vehicle
  uses CAN instead of J1850 VPW, this tool will not work.

## Quick start

1. Plug the X3 into the vehicle and your computer. Key on, engine **off**.
2. **Connect:** click **Test cable**.
3. **Read:** click **Read ECU…**. This read is your way back, so keep a copy somewhere
   else. Samson won't flash an ECU without a good full read of it.
4. Click **Open it in Tune** and make your edits.
5. **Flash:** connect a battery charger, click **Prepare the flash**, read what it says,
   then **Write to the ECU**.
6. Key off for ten seconds, then start the engine.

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

* No telemetry, no cloud sync, no auto-upload.
* Reports show only the last digits of the VIN and serial, and leave out file paths and
  the codes that unlock the ECU. Nothing leaves your computer unless you share it.

## How to help

Reports from ECUs other than the ones named above are the most useful. Email the saved
`.md` report to **cooltrainersamson@gmail.com**, with the vehicle's year, make and model
and any modifications (intake, exhaust, MT swap, etc.). Look through it before you
share it.

## Building from source

```
npm install
npm test             # unit tests
npm run typecheck    # TypeScript strict check
npm run dev          # launch in dev mode with hot reload
npm run dev:sim      # the same, with a simulated ECU instead of a car
npm run build        # production build (out/)
npm run build:engine # package the engine, and check that it is complete
npm run dist:mac     # .dmg for macOS, with the engine inside
```

Requires Node 22+ and npm 10+. The work with dumps and the ECU is done by a Python
engine, which the app starts from the folder `../rodeoecu`. For the cable it needs
libusb and two packages:

```
brew install libusb
python3 -m pip install pyusb numpy
```

Set `PCM_TUNER_CORE` or `PCM_TUNER_PYTHON` to use another folder or Python.

The simulated ECU runs the real flash program on an emulated processor, so you can try
everything, flashing included. It also needs `python3 -m pip install unicorn`.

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

../rodeoecu/pcm_tuner/      the engine
  bridge.py       Commands in, events out, reports
  image.py        Dumps: identify, check, build
  tabledefs.py    The calibration tables, and how each is verified
  dtc.py          The ECU's list of trouble codes
  live.py         Sessions with the ECU: read, flash, recover
  sim.py          The simulated cable and ECU for the tests
```

The rest of `shared/` (`elm327`, `kwp`, `scanner`, `seedkey`, `transport`,
`mock-ecu`, `report`, `orchestrator`) is the earlier ELM327 diagnostic. The app no
longer uses it; the scripts in `scripts/` do.

## Trademarks and affiliation

This project is not affiliated with, endorsed by, sponsored by, or otherwise
connected to General Motors, Isuzu, Delphi, Aptiv, Hitachi Astemo, or any
vehicle or powertrain manufacturer. References to third-party products,
services, protocols, and file names — including TIS2000, DllSecurity.dll,
PCM32U, I-TEC, KWP2000, J1850 VPW, and ELM327 — are used solely for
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

Regardless of jurisdiction, users are solely responsible for compliance with
all applicable emissions, warranty, safety, and vehicle-modification laws and
regulations. This software is provided "AS IS" — see [LICENSE](LICENSE) for
the full warranty disclaimer and limitation of liability. Nothing in this
README constitutes legal advice.

## License

MIT. See [LICENSE](LICENSE) for the full license text and [NOTICE](NOTICE)
for attribution and trademark information.
