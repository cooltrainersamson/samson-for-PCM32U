import { describe, expect, it } from "vitest";
import { checks, tableSize, transmission } from "./findings";
import type { Dump, TuneTable } from "./tune";

const table = (rows: number, cols: number): TuneTable => ({
  name: `t${rows}x${cols}`, title: "T", group: "G", about: "", addr: 0xbf5c, rows, cols, unit: "", decimals: 0, lo: 0, hi: 1, step: 1,
  row_label: "", col_label: "", row_axis: [], col_axis: [], cells: [],
});
const good: Dump = {
  path: "/x/a.bin", sa3_path: null, file: "a.bin", sha256: "abc", order: "cpu",
  ecu_id: "DJTF", cal_text: "calibration DSRM 01 UESUS AT", vehicle: "2001 Isuzu Rodeo, automatic", options: "LWB NLEV CRUZ FF",
  software: "SWI1A02D01", known: true, manual: false, only_calibration: false, damage: null, build_blocker: null, missing: [],
  tables: [table(27, 18), table(73, 1)],
  codes: [
    { name: "P0724", on: true, lock: null, manual_swap: true, emissions: null },
    { name: "P0601", on: true, lock: "the ECU's check on itself", manual_swap: false, emissions: null },
    { name: "P0410", on: false, lock: null, manual_swap: false, emissions: null },
  ],
};
const missing = [{ title: "Main timing", why: "it has another scale here" }];
const damage = { message: "half of this read is missing", why: "every second block repeats", fix: "read the ECU again" };
const seen = (d: Dump): string[] => checks(d).map((c) => `${c.state}: ${c.title}`);

describe("what an opened dump turned out to be", () => {
  it("is good news when everything is there", () => {
    expect(seen(good)).toEqual(["good: Good read", "good: All 2 tables found", "good: 3 trouble codes found", "good: Ready to tune"]);
    expect(checks(good)[2]?.text).toBe("The Codes tab can switch 1 of them off.");
  });

  it("says what is missing and still lets you tune the rest", () => {
    expect(seen({ ...good, missing, codes: [] })).toEqual([
      "good: Good read", "look: 2 of 3 tables found", "look: Trouble codes not found", "good: Ready to tune",
    ]);
  });

  it("explains a damaged read", () => {
    const bad = { ...good, damage, build_blocker: "Half of this read is missing.", tables: [], missing, codes: [] };
    expect(seen(bad)).toEqual([
      "bad: Half of this read is missing", "bad: None of the 1 tables found", "look: Trouble codes not found", "bad: Not ready to tune",
    ]);
    expect(checks(bad)[0]?.text).toBe("Every second block repeats. Read the ECU again.");
  });

  it("does not call a good read of an unknown ECU damaged", () => {
    const strange = { ...good, tables: [], missing, build_blocker: "No proven-safe place for the checksum correction was found in this ECU." };
    expect(checks(strange)[1]?.text).toBe("This ECU works in another way than the ones Samson knows.");
    expect(checks(strange)[3]).toEqual({ state: "bad", title: "Not ready to tune", text: strange.build_blocker });
  });

  it("says what a read of only the calibration is good for", () => {
    const known = { ...good, only_calibration: true };
    expect(seen(known)).toEqual(["good: Good read of the calibration", "good: All 2 tables found", "good: 3 trouble codes found", "good: Ready to tune"]);
    expect(checks(known)[1]?.text).toContain("knows this software version");
    expect(checks(known)[3]?.text).toContain("a full read of the ECU is needed");
    const strange = { ...known, known: false, software: "SWI16V00A1", tables: [], missing, codes: [], build_blocker: "Samson has not seen it yet." };
    expect(seen(strange)).toEqual([
      "good: Good read of the calibration", "bad: None of the 1 tables found", "look: Trouble codes not found", "bad: Not ready to tune",
    ]);
    expect(checks(strange)[1]?.text).toContain("Samson has not seen this version yet");
  });

  it("points out a software version it has not seen before", () => {
    expect(seen({ ...good, software: "SWI16V00A1", known: false })).toContain("look: New software version");
    expect(seen({ ...good, software: null, known: null })).toHaveLength(4);
  });

  it("notices a transmission that was changed", () => {
    expect(transmission(good)).toBe("Automatic transmission");
    expect(transmission({ ...good, manual: true })).toBe("Manual transmission. It was made for an automatic, so this was changed");
    expect(transmission({ ...good, vehicle: "2003 Isuzu Rodeo, manual" })).toBe("Automatic transmission. It was made for a manual, so this was changed");
    expect(transmission({ ...good, vehicle: null, manual: true })).toBe("Manual transmission");
    expect(transmission({ ...good, manual: null })).toBeNull();
  });

  it("gives sizes in plain words", () => {
    expect([table(27, 18), table(73, 1), table(1, 17), table(1, 1)].map(tableSize)).toEqual(["27 × 18", "73 values", "17 values", "1 value"]);
  });
});
