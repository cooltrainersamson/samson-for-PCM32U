# Changelog

## v0.1.0-alpha.7 — 2026-12-25

**There is a button to turn flashing on.** It is in Flash, in Read, and in what the cable test says. Before, that took a
terminal. Samson can then write to an ECU, and read all of one, until you turn it off again.

It is off at first because no real ECU has run Samson's flash program yet, only simulated ones. **It can leave an ECU dead
until its chip is written with a bench programmer**, so Samson asks you to accept that. Please try it on a spare ECU first:
[how to do that, step by step](https://github.com/cooltrainersamson/samson-for-PCM32U/blob/main/engine/flash-program/BENCH_TEST.md).

- Writing still takes a TOPDON X3. Over an OBDLink Samson can read a whole ECU, but never writes to it.
- If the flash program can't be loaded into your ECU, Read offers the slow read of the calibration again, which doesn't need it.

## v0.1.0-alpha.6 — 2026-12-25

Samson is now a tuning tool, and you can install it on Windows, Mac and Linux without building anything.
[How to open it the first time](https://github.com/cooltrainersamson/samson-for-PCM32U#download)

It can identify the ECU, read its calibration over any cable, tune it, switch trouble codes, and build files for a
bench programmer or another cable tool. **Writing to an ECU and reading a whole one are in it too, but switched
off**, because no real ECU has run Samson's flash program yet.
[How to switch it on](https://github.com/cooltrainersamson/samson-for-PCM32U/tree/main/engine/flash-program#samsons-own),
for those with a spare ECU to try it on.

This replaces the read-only ELM327 diagnostic of the earlier versions. On Windows and Linux, alpha.4 and
alpha.5 update themselves to it.

- **Installers** with everything in them, for Windows, Linux, and Macs with an Apple chip or an Intel processor.
- **Read:** identify the ECU and read its calibration, or all of it with the flash program.
- **Other cables:** an OBDLink or an ELM327 adapter can identify the ECU and read its calibration, which
  is enough to tune it. An OBDLink can also read a whole ECU with Samson's own flash program. Samson never
  flashes over them: that needs the high bus speed. So far this has only been
  tested with simulated adapters.
- **Without a flash program** Samson asks the ECU's own software, over any cable: who it is, and for its
  calibration, four bytes at a time. That takes 15 to 45 minutes, and goes on where it was if it is cut off.
- **Tune:** edit 27 tables for fuel, full throttle, spark, limits, idle and injectors. Each is
  recognized by the code in your ECU that uses it, so they are found wherever a calibration
  keeps them, also in one Samson has never seen.
- Opening a read shows what was found: the car the ECU was made for, whether the read is good
  or what is wrong with it, and where every table is.
- **Codes:** switch off transmission codes after a manual swap, and cruise and
  traction control codes. The codes of the emission controls too, if you confirm that you know the
  rules that apply to your car and answer for it.
- **Flash**, over a TOPDON X3 and with the flash program: write a tune in two steps, put an earlier calibration
  back, and finish a write that was cut off.
- **The flash program** is what runs inside the ECU to read all of it or to write. The one that has written a car is
  based on PCM Hammer's, whose license doesn't allow passing it on. So Samson has its own now.
- The engine that does the work is in this repository too, in `engine/`.
- An ECU that refuses its key is no longer taken for unlocked, and one that is locked for the moment is
  recognized. Both answers were misread before.
- P1271 to P1299 were named after transmission solenoids and fueling. They are the
  accelerator pedal and throttle checks, and now say so.

## v0.1.0-alpha.5 — 2026-05-08

Fourth alpha release. Headline: **the tool now identifies ECUs that
don't expose Mode 0x23**, automatically falling back to KWP2000
identification services and logging exactly which (service, identifier)
pairs the ECU answered to.

### What's new

- **Identification fallback ladder.** Some PCM32U variants don't
  implement Mode 0x23 at all — they answer NRC 0x11
  (serviceNotSupported) regardless of unlock state or session. First
  observed in the wild on a 2003 Rodeo 6VE1 in a 2026-05-08 report.
  Without Mode 0x23 the previous tool just gave up. Now, when a Mode
  0x23 broadcast probe fails specifically with NRC 0x11, the tool
  automatically runs an 11-step ladder of Mode 0x12
  (readDataByLocalIdentifier) and Mode 0x1A (readEcuIdentification)
  probes after unlock. Every (service, identifier) attempt is recorded
  in the report — outcome, NRC name (if rejected), or returned bytes
  with ASCII rendering and any 4-letter ASCII candidates that look
  like a broadcast code.

  Auto-detection-first as always: zero user input. The ladder runs
  the moment the conditions are met. It also stops early on the first
  known-broadcast match — but every probe attempted before the match
  is still recorded, so the project owner can see exactly which
  (service, identifier) pair surfaces the broadcast on this ECU
  variant.

  Both the markdown report and the user-summary panel reflect the
  new fallback. The markdown gets a new "## 4b. Identification
  fallback probes" section with a per-probe table. The summary panel
  adds a finding row that escalates appropriately: green check
  + vehicle name when a known broadcast was matched, ★ "new
  candidates surfaced" when probes answer with strings we don't
  recognize, or ✕ "neither Mode 0x23 nor identification fallbacks
  worked" when nothing answers.

  Both Mode 0x12 and Mode 0x1A are read-only KWP services and were
  already not on the destructive-SID blocklist, so the safety rail
  required no changes — the safety.ts allowed-SID comment was
  updated to reflect that they're intentionally allowed.

### Behaviour changes & migration notes

- Existing 0.1.0-alpha.4 users: this release will arrive automatically
  via the auto-update path — Linux/Windows silently, macOS as a
  notify-only banner with a download CTA. First release where the
  auto-update flow actually does something for end users.
- Users on alpha.3 or earlier have no autoUpdater wired in and still
  need a one-time manual re-download.
- Tests: 63 pass (was 56; +7 for the identification module).
- For ECUs that already work via Mode 0x23: zero behavioural change,
  the fallback only runs when Mode 0x23 specifically returns NRC 0x11.

## v0.1.0-alpha.4 — 2026-05-07

Third alpha release. Headline: **the tool now updates itself, and
finished runs render a plain-English summary** above the technical
report.

### What's new

- **Auto-update via electron-updater.** The app now checks GitHub
  Releases on launch and surfaces a banner above the tab strip when
  a new version exists. Linux (AppImage) and Windows (NSIS) get the
  full flow: silent download in the background, "restart and install"
  CTA when the new build is ready. macOS is capped at notify-only —
  the silent install requires a notarized signed binary, which this
  open-source project doesn't ship, so the macOS banner offers an
  "Open download page" CTA that takes the user to the GitHub release.
  Once the project gets an Apple Developer ID and notarization, the
  macOS branch flips a single boolean and full auto-install starts
  working without other code changes.

  The check is gated on `app.isPackaged`, so dev builds skip it
  silently (no spurious "Application is not packaged" errors). New
  IPC events: `samson:update` (state stream) and the `onUpdate` /
  `installUpdate` / `checkForUpdates` methods on the
  `window.samson` API.

- **User summary panel on the report tab.** Above the raw markdown
  view, the report tab now renders a section that translates the
  run's auto-detected facts into plain English. Four parts: a one-
  line verdict ("Your ECU is fully recognized" vs. "Your ECU has data
  the tool hasn't seen before"), a findings list with colored icons
  (✓ ok, ! warn, ★ new, ✕ fail), a "What you're helping with"
  bullet list when the run uncovered novel data, and a single
  next-step sentence — escalating to "email the report" only when
  there's something genuinely worth sharing.

  Auto-detection-first by design: the panel is derived purely from
  the same `ReportInput` the markdown report uses, never asks the
  user to select an ECU type. New module: `shared/report/summary.ts`
  with 6 unit tests covering all major branches (clean recognized
  run, unknown variant, init failure, ping failure, unknown DTCs,
  warning surfacing). The `done` IPC event now carries
  `userSummary: UserSummary | null`.

### Behaviour changes & migration notes

- Existing 0.1.0-alpha.3 users: this is the first build with auto-
  update infrastructure, so the existing installed copies will not
  detect 0.1.0-alpha.4 — those users still need to re-download once.
  **From this release onward, future updates are automatic** on
  Linux/Windows and one-click-to-download on macOS.
- The previously-hardcoded `TOOL_VERSION = "0.0.1"` mistake in main
  is gone: version now reads from `app.getVersion()` so it can never
  drift from the release tag.
- DNYY / DRDX / all existing variants: zero behavioural change to
  the diagnostic flow.
- Tests: 56 pass (was 50; +6 for the summary module).

## v0.1.0-alpha.3 — 2026-04-19

Second alpha release. Headline: **first PCM32U variant beyond DNYY now
works end-to-end** — the Isuzu Axiom 3.5L AT (broadcast `DRDX`) was
captured live on 2026-04-18 and every layer of the stack got the
changes needed to handle it.

### What's new

- **Mode 0x23 dialect auto-detection.** The Axiom firmware speaks a
  GM-extended variant of ReadMemoryByAddress — size > 1 is rejected
  with NRC 0x12, the positive response echoes only the low two bytes
  of the address (no AH), and the ECU always returns 4 sequential
  bytes regardless of the size byte. The driver now probes once per
  session: tries the legacy DNYY format (size = 4) first, falls back
  to the Axiom format (size = 1) on NRC 0x12, and caches the result
  per-driver. DNYY users see no change; Axiom users see one extra
  round-trip on the first read of a session.

- **GM-extended negative-response parsing.** The same GM dialect
  returns negative responses with the rejected request's parameters
  echoed between the SID and the NRC: `7F 23 <echo> NRC` instead of
  the standard `7F 23 NRC`. The NRC parser now reads the trailing
  data byte, which collapses to the standard layout for normal-format
  responses. Before this fix, every Mode 0x23 NRC on the Axiom
  surfaced as `unknown_0x01` or `unknown_0x00` — the first echoed
  byte. Now we get the real NRC (0x12 in our case → properly named
  `subFunctionNotSupported` in the report).

- **DRDX broadcast added** to KNOWN_BROADCASTS and BROADCAST_ALGO.
  Identified live as a 2002 Isuzu Axiom 3.5L AT, calibration string
  `025UPSUS AT NLEV STCL CRUZ RC1 SWI15V05D4CLZAD4SE18`. Seed-key
  algo 0x31 table 1 (same as the rest of the PCM32U family).
  configBase 0x018280, dtcBase 0x00f948 (family default — the live
  DTC scan worked at this address, but it's marked as such pending
  comparison against more variants).

- **DTC_DB extended from 18 → 157 entries.** Decoded the entire
  Axiom DTC enable region (0x00F900..0x00FD00) from a live capture
  and back-filled the database with: 108 enabled new candidates
  covering the full 6VE1 sensor surface (ECT, MAP, MAF, IAT, CKP,
  CMP, knock, misfire, B1+B2 O2 sensors, fuel trim, EGR, EVAP, idle
  speed, PCM self-test, 5V refs, output drivers, TCC variants,
  pedal/TPS, cruise switches, system voltage, fuel level, fuel tank
  pressure, IMRC) plus 31 "0x60-suppressed" entries (canonical OBD-II
  monitors the calibration deliberately turns off without dropping
  the slot — catalyst, ignition coils, per-cylinder injectors, EVAP
  system tests, knock counters, PCM ROM). All 18 prior DNYY-derived
  defaults were verified against the live Axiom; every one matches.

- **CLI tooling under `scripts/`** for live-ECU work: `npm run diag`
  (CLI orchestrator), `npm run probe:rmba` (Mode 0x23 format probe),
  `npm run probe:rmba-size` (size-limit characterization),
  `npm run probe:dtc-status` (DTC reporting service probe), and
  `npm run catalog:dtcs` (post-process a saved diagnostic into a
  per-slot DTC catalogue). All read-only, all guarded by the
  existing destructive-SID safety rail.

- **Live diagnostic archive** under `Broadcast-codes/DRDX/` —
  the 2026-04-19 diagnostic markdown plus the decoded DTC catalogue.
  Shipped in-tree so the project owner has a permanent reference
  point when reviewing what the second-known PCM32U variant looks
  like.

### Behaviour changes & migration notes

- The "Method: known" label in the unlock section of the report now
  reflects whether the algo came from the BROADCAST_ALGO lookup OR
  from the family-default fallback; the orchestrator wording was
  already correct, but for the Axiom this means the report now reads
  "Unlocked via broadcast-derived algo" instead of the
  family-fallback path.
- DNYY and any other pre-existing variant: zero behavioural change.
  The dialect probe is conservative (DNYY format first, fallback
  only on NRC 0x12).
- Tests: 50 pass (was 47). The "scanDtcTables reports all known
  DTCs" test no longer hard-codes 18 — it walks `DTC_DB.length` so
  the database can grow without test churn. Two unknown-DTC injection
  tests moved their sentinel address from 0x00FCB0 (now P1870 in the
  expanded DB) to 0x00FCDC (a non-DB slot the live Axiom carries
  with the unusual 0x28 enable byte).

### Still on the list

- 0x60 enable byte semantics is currently inferred from the bit
  pattern (`0110_0000` reads as MIL+bit5 staged, master enable
  cleared) and the topical clustering of codes (all canonical OBD-II
  monitors). Live confirmation via Mode 0x18 is queued — the script
  is in `scripts/probe-dtc-status.ts`, just needs to be run against
  the Axiom next time the adapter is connected.
- dtcBase for DRDX is currently the family default (0x00f948). A
  side-by-side comparison with the live DTC scan output will confirm
  or revise it.

## v0.1.0-alpha.1 — 2026-04-15

First alpha release for guinea-pig testing.

**This is a read-only diagnostic tool.** It cannot write to, tune, or modify
your ECU in any way. The worst case is a failed read — never a brick.

### What works
- Connect to any ELM327-compatible adapter over USB serial (J1850 VPW)
- Unlock the ECU via the reverse-engineered TIS2000 seed-key algorithm
  (algo 0x31 table 1, live-verified on DNYY)
- Read and identify the 4-letter broadcast code from flash
- Scan the DTC enable region and report known + unknown candidates
- Read the DTC descriptor table at 0x67358
- Full flash dump (very slow — hardware bus speed limitation)
- Generate a Markdown diagnostic report with full wire traffic log
- Save the report locally

### What doesn't work yet
- No tuning, no flash writing, no DTC toggling — deliberately disabled
- No kernel uploads — the tool only uses safe KWP2000 services
- No auto-baud detection — pick baud manually (OBDLink SX = 115200)
- No CAN bus support — J1850 VPW only
- Unsigned binaries — macOS will ask "are you sure?" on first launch

### How to help
1. Plug in your OBDLink / ELM327 adapter
2. Turn key to RUN, engine OFF
3. Run the diagnostic
4. Email the saved `.md` report to cooltrainersamson@gmail.com
5. Include: vehicle year/make/model, last 6 of VIN (optional), any mods

Unknown broadcasts and unknown DTC candidates in your report are the
most valuable data — that's what extends the compatibility table.
