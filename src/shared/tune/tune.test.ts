import { describe, expect, it } from "vitest";
import {
  applyOp,
  applyTune,
  axisPositions,
  codeIsOn,
  commit,
  describeEdits,
  type Dump,
  editCount,
  editRows,
  emissionsOff,
  NEW_HISTORY,
  NO_EDITS,
  parseTune,
  pasteTsv,
  type Rect,
  redo,
  serializeTune,
  snap,
  switchCodes,
  switchControl,
  ticks,
  toTsv,
  TuneError,
  type TuneTable,
  undo,
  valueAt,
} from "./tune";

// Counts of 1/256. The row axis is unevenly spaced, like one of the ECU's throttle axes.
const spark: TuneTable = {
  name: "spark",
  title: "Main timing",
  group: "Spark",
  about: "",
  addr: 0xbf5c,
  rows: 3,
  cols: 4,
  unit: "deg BTDC",
  decimals: 2,
  lo: 0,
  hi: 50,
  step: 1 / 256,
  row_label: "Load %",
  col_label: "RPM %",
  row_axis: ["0", "25", "100"],
  col_axis: ["0", "10", "20", "30"],
  cells: [
    [10, 12, 14, 16],
    [20, 22, 24, 26],
    [30, 32, 34, 36],
  ],
};
// Python decodes a value as raw / 327.68, which is not bit-identical to raw * step here.
const air: TuneTable = {
  ...spark,
  name: "air",
  title: "Airflow model",
  hi: 150,
  step: 1 / 327.68,
  rows: 1,
  cols: 3,
  row_axis: ["0"],
  col_axis: ["0", "1", "2"],
  cells: [[25343 / 327.68, 21635 / 327.68, 17895 / 327.68]],
};
const dump: Dump = {
  path: "/x/dnyy.bin",
  sa3_path: null,
  file: "dnyy.bin",
  sha256: "abc",
  order: "cpu",
  ecu_id: "DNYY",
  cal_text: "02 UESUS AT",
  vehicle: "2002 Isuzu Rodeo Sport, automatic",
  options: "SWB STCL PP",
  software: "SWI15V05D4",
  known: true,
  manual: false,
  only_calibration: false,
  damage: null,
  build_blocker: null,
  missing: [],
  tables: [spark, air],
  codes: [
    { name: "P0724", on: true, lock: null, manual_swap: true, emissions: null },
    { name: "P1850", on: true, lock: null, manual_swap: true, emissions: null },
    { name: "P0601", on: true, lock: "the ECU's check on itself", manual_swap: false, emissions: null },
    { name: "P0410", on: false, lock: null, manual_swap: false, emissions: null },
  ],
};
const all: Rect = { r0: 0, c0: 0, r1: 2, c1: 3 };
const one = (r: number, c: number): Rect => ({ r0: r, c0: c, r1: r, c1: c });
const grid = (t: TuneTable, e: Record<string, number>): number[][] =>
  t.cells.map((row, r) => row.map((_, c) => Number(valueAt(t, e, r, c).toFixed(3))));

describe("operations", () => {
  it("sets, adds and changes by percent, on the selection only", () => {
    const sel: Rect = { r0: 0, c0: 0, r1: 1, c1: 0 };
    expect(grid(spark, applyOp(spark, NO_EDITS, sel, { kind: "set", value: 5 }))).toEqual([
      [5, 12, 14, 16],
      [5, 22, 24, 26],
      [30, 32, 34, 36],
    ]);
    const added = applyOp(spark, NO_EDITS, sel, { kind: "add", value: -2 });
    expect([valueAt(spark, added, 0, 0), valueAt(spark, added, 1, 0)]).toEqual([8, 18]);
    const pct = applyOp(spark, NO_EDITS, sel, { kind: "percent", value: 50 });
    expect([valueAt(spark, pct, 0, 0), valueAt(spark, pct, 1, 0)]).toEqual([15, 30]);
  });

  it("stores only what the ECU can hold, inside the table's limits", () => {
    expect(snap(spark, 20.123)).toBe(Math.round(20.123 * 256) / 256);
    expect(snap(spark, 999)).toBe(50);
    expect(snap(spark, -5)).toBe(0);
    expect(snap(air, 150)).toBeCloseTo(150, 9);
  });

  it("drops an edit that returns to the original, and reports no change as the same object", () => {
    const e = applyOp(air, NO_EDITS, one(0, 1), { kind: "add", value: 1 });
    expect(editCount(e, "air")).toBe(1);
    expect(applyOp(air, e, one(0, 1), { kind: "reset" })).toEqual({});
    expect(applyOp(air, NO_EDITS, one(0, 1), { kind: "add", value: 0 })).toBe(NO_EDITS);
    expect(applyOp(air, NO_EDITS, one(0, 1), { kind: "reset" })).toBe(NO_EDITS);
  });

  it("interpolates between the corners using the real axis spacing", () => {
    let e = applyOp(spark, NO_EDITS, one(2, 0), { kind: "set", value: 50 });
    e = applyOp(spark, e, { r0: 0, c0: 0, r1: 2, c1: 0 }, { kind: "interpolate" });
    // 10 at load 0 and 50 at load 100: load 25 is a quarter of the way, not half.
    expect([0, 1, 2].map((r) => valueAt(spark, e, r, 0))).toEqual([10, 20, 50]);
    expect(axisPositions(["a", "b", "c"])).toEqual([0, 1, 2]);
    expect(axisPositions(["100", "54", "-9"])).toEqual([100, 54, -9]);
    expect(axisPositions(["0", "5", "3"])).toEqual([0, 1, 2]);
  });

  it("smooths a spike toward its neighbours and leaves a flat area alone", () => {
    const flat = applyOp(spark, NO_EDITS, all, { kind: "set", value: 20 });
    expect(applyOp(spark, flat, all, { kind: "smooth" })).toBe(flat);
    const spike = applyOp(spark, flat, one(1, 1), { kind: "set", value: 36 });
    expect(valueAt(spark, applyOp(spark, spike, one(1, 1), { kind: "smooth" }), 1, 1)).toBe(24);
  });
});

describe("graph ticks", () => {
  it("reach from the lowest to the highest value", () => {
    const t = ticks(0.59, 242.05);
    expect([t[0], t.at(-1)]).toEqual([0, 250]);
  });

  it("leave room around a flat curve, whatever its value", () => {
    for (const v of [10, 1, 0, -3, 0.996, 1300]) {
      const t = ticks(v, v);
      expect(t.length).toBeGreaterThan(1);
      expect(t[0]).toBeLessThan(v);
      expect(t.at(-1)).toBeGreaterThan(v);
    }
  });
});

describe("history", () => {
  it("undoes and redoes, and a new edit clears redo", () => {
    const a = applyOp(spark, NO_EDITS, one(0, 0), { kind: "set", value: 1 });
    const b = applyOp(spark, a, one(0, 0), { kind: "set", value: 2 });
    const h = commit(commit(NEW_HISTORY, a), b);
    expect(undo(h).now).toBe(a);
    expect(redo(undo(h)).now).toBe(b);
    expect(undo(undo(undo(h))).now).toBe(NO_EDITS);
    expect(commit(undo(h), NO_EDITS).future).toEqual([]);
    expect(commit(h, b)).toBe(h);
  });
});

describe("copy and paste", () => {
  it("round-trips a block and selects what was pasted", () => {
    const text = toTsv(spark, NO_EDITS, { r0: 0, c0: 0, r1: 1, c1: 1 });
    expect(text).toBe("10\t12\n20\t22");
    const out = pasteTsv(spark, NO_EDITS, one(1, 2), text + "\r\n");
    expect(grid(spark, out.edits).slice(1)).toEqual([
      [20, 22, 10, 12],
      [30, 32, 20, 22],
    ]);
    expect(out.sel).toEqual({ r0: 1, c0: 2, r1: 2, c1: 3 });
  });

  it("fills the selection with a single value", () => {
    const out = pasteTsv(spark, NO_EDITS, all, "15");
    expect(new Set(grid(spark, out.edits).flat())).toEqual(new Set([15]));
  });

  it("refuses text, gaps and blocks that do not fit", () => {
    for (const bad of ["hello", "1\t\t2", "1\t2\n3", ""]) {
      expect(() => pasteTsv(spark, NO_EDITS, one(0, 0), bad), bad).toThrow(TuneError);
    }
    expect(() => pasteTsv(spark, NO_EDITS, one(0, 3), "1\t2")).toThrow(/does not fit/);
  });
});

describe("tune files", () => {
  let edits = applyOp(spark, NO_EDITS, one(1, 1), { kind: "add", value: 1.5 });
  edits = applyOp(air, edits, one(0, 2), { kind: "percent", value: -3 });

  it("round-trips exactly", () => {
    expect(applyTune(dump, parseTune(serializeTune(dump, edits)))).toEqual(edits);
    expect(editRows(dump, edits).map((e) => [e.table, e.row, e.col])).toEqual([
      ["spark", 1, 1],
      ["air", 0, 2],
    ]);
  });

  it("fits another dump only when the cells it edits hold the same original values", () => {
    const tune = parseTune(serializeTune(dump, edits));
    const elsewhere = { ...spark, cells: [[99, 12, 14, 16], ...spark.cells.slice(1)] };
    expect(applyTune({ ...dump, sha256: "other", tables: [elsewhere, air] }, tune)).toEqual(edits);
    const conflicting = { ...spark, cells: spark.cells.map((r) => r.map((v) => v + 1)) };
    expect(() => applyTune({ ...dump, tables: [conflicting, air] }, tune)).toThrow(
      /different calibration.*row 2, column 2 was 22\.00 there and is 23\.00/,
    );
    expect(() => applyTune({ ...dump, tables: [air] }, tune)).toThrow(/does not have/);
  });

  it("rejects files that are not tunes, are damaged, or hold impossible values", () => {
    expect(() => parseTune("not json")).toThrow(/not a Samson tune/);
    expect(() => parseTune('{"format":"other"}')).toThrow(/not a Samson tune/);
    const good = JSON.parse(serializeTune(dump, edits));
    expect(() => parseTune(JSON.stringify({ ...good, version: 2 }))).toThrow(/different version/);
    expect(() => parseTune(JSON.stringify({ ...good, edits: [{ table: "air" }] }))).toThrow(/damaged/);
    good.edits[0].value = 400;
    expect(() => applyTune(dump, parseTune(JSON.stringify(good)))).toThrow(/can't hold/);
  });
});

const cell = (r: number, c: number): Rect => ({ r0: r, c0: c, r1: r, c1: c });

describe("emissions codes", () => {
  const rear: TuneTable = { ...air, name: "rear_o2", title: "Rear oxygen sensors: used from", lo: -40, hi: 200, step: 1 / 128, cols: 1, col_axis: [""], cells: [[50]] };
  const code = (name: string, emissions: "rear_o2" | "catalyst" | null) => ({ name, on: true, lock: null, manual_swap: false, emissions });
  const us: Dump = { ...dump, tables: [spark, rear], codes: [...dump.codes, code("P0137", "rear_o2"), code("P0140", "rear_o2"), code("P0420", "catalyst")] };

  it("go off together with the correction by the rear sensors, as Isuzu does it", () => {
    const off = switchControl(us, NO_EDITS, "rear_o2", false);
    expect(off).toEqual({ "P0137:0:0": 0, "P0140:0:0": 0, "rear_o2:0:0": 200 });
    expect(switchControl(us, off, "rear_o2", true)).toEqual({});
    expect(switchControl(us, NO_EDITS, "catalyst", false)).toEqual({ "P0420:0:0": 0 });
    expect(switchControl({ ...us, tables: [] }, NO_EDITS, "rear_o2", false)).toEqual({ "P0137:0:0": 0, "P0140:0:0": 0 });
  });

  it("are counted, so that somebody can answer for them", () => {
    const edits = switchControl(us, switchCodes(NO_EDITS, dump.codes, false), "rear_o2", false);
    expect(emissionsOff(us, edits)).toEqual(["P0137", "P0140"]);
    expect(describeEdits(us, edits)).toBe("1 cell in 1 table, 4 trouble codes off, 2 of them for emissions");
    expect(describeEdits(us, switchControl(us, NO_EDITS, "catalyst", false))).toBe("1 trouble code off, all for emissions");
    expect(emissionsOff(us, NO_EDITS)).toEqual([]);
    const offAlready = { ...us, codes: us.codes.map((c) => ({ ...c, on: false })) };
    expect(emissionsOff(offAlready, NO_EDITS)).toEqual([]);
  });

  it("travel in a tune file, which does not say that anybody answered for them", () => {
    const text = serializeTune(us, switchControl(us, NO_EDITS, "catalyst", false));
    expect(text).not.toMatch(/responsib/i);
    expect(emissionsOff(us, applyTune(us, parseTune(text)))).toEqual(["P0420"]);
  });
});

describe("trouble codes", () => {
  it("switches codes off and back on, but not locked ones or ones that were off", () => {
    const off = switchCodes(NO_EDITS, dump.codes, false);
    expect(dump.codes.map((c) => codeIsOn(c, off))).toEqual([false, false, true, false]);
    expect(switchCodes(off, dump.codes, false)).toBe(off);
    expect(switchCodes(off, dump.codes, true)).toEqual({});
  });

  it("travels in a tune file next to table edits", () => {
    const edits = applyOp(spark, switchCodes(NO_EDITS, dump.codes, false), cell(1, 1), { kind: "set", value: 30 });
    expect(describeEdits(dump, edits)).toBe("1 cell in 1 table, 2 trouble codes off");
    expect(applyTune(dump, parseTune(serializeTune(dump, edits)))).toEqual(edits);
  });

  it("is refused where the dump does not allow it", () => {
    const tune = (table: string, original: number) => ({
      baselineFile: "x.bin",
      baselineSha256: "",
      edits: [{ table, row: 0, col: 0, original, value: 0 }],
    });
    expect(() => applyTune(dump, tune("P0601", 1))).toThrow("P0601");
    expect(() => applyTune(dump, tune("P0410", 1))).toThrow("P0410");
    expect(applyTune(dump, tune("P0724", 1))).toEqual({ "P0724:0:0": 0 });
  });
});
