// Tune editing: pure logic, no React and no Electron.
//
// The dump is never changed. A tune is a sparse map of edited cells on top of it, and the
// Python engine builds the flashable files from the dump plus that map. Values are in
// engineering units but always sit on what the ECU can store: a whole number of counts,
// where one count is `table.step`.

import { plural } from "../text";

export interface TuneTable {
  readonly name: string;
  readonly title: string;
  readonly group: string;
  readonly about: string;
  /** Flash address of the first value in this dump. */
  readonly addr: number;
  readonly rows: number;
  readonly cols: number;
  readonly unit: string;
  readonly decimals: number;
  readonly lo: number;
  readonly hi: number;
  readonly step: number;
  readonly row_label: string;
  readonly col_label: string;
  readonly row_axis: readonly string[];
  readonly col_axis: readonly string[];
  readonly cells: readonly (readonly number[])[];
}

/** The engine's answer to opening a dump. */
export interface Dump {
  readonly path: string;
  /** The flasher's 32 KB calibration backup used in place of the dump's own, or null. */
  readonly sa3_path: string | null;
  /** File name to show: both names when there is a backup on top. */
  readonly file: string;
  /** Hash of the content, the same whichever byte order the file is in. */
  readonly sha256: string;
  readonly order: "cpu" | "swapped";
  readonly ecu_id: string | null;
  readonly cal_text: string | null;
  /** What the calibration says it was made for, such as "2001 Isuzu Rodeo, automatic". */
  readonly vehicle: string | null;
  /** The options of that car, as the calibration spells them. */
  readonly options: string | null;
  readonly software: string | null;
  /** Whether Samson knows this software version from a good read; null if it does not say which it is. */
  readonly known: boolean | null;
  /** Whether it is set up for a manual transmission now; null if its code does not tell. */
  readonly manual: boolean | null;
  /** It holds the calibration and nothing else, as every cable can read it. Enough to tune, but not to flash. */
  readonly only_calibration: boolean;
  /** What is wrong with the read, or null if it passes the ECU's own checksum. */
  readonly damage: { readonly message: string; readonly why: string; readonly fix: string } | null;
  /** Why this dump can be viewed and edited but not built, or null. */
  readonly build_blocker: string | null;
  /** Tables that could not be proven in this ECU, and why. */
  readonly missing: readonly { readonly title: string; readonly why: string }[];
  readonly tables: readonly TuneTable[];
  /** Every trouble code this ECU knows; empty if its list could not be verified. */
  readonly codes: readonly TroubleCode[];
}

/** In a tune, a trouble code is a table of one cell named after it, holding 1 while it is on. */
export interface TroubleCode {
  /** Such as P0724. */
  readonly name: string;
  readonly on: boolean;
  /** Why it can't be switched off, or null if it can. */
  readonly lock: string | null;
  /** Off in Isuzu's own manual-transmission calibration. */
  readonly manual_swap: boolean;
  /** Which emission control it watches, or null. The law may forbid to switch these off. */
  readonly emissions: EmissionControl | null;
}

export type EmissionControl = "rear_o2" | "catalyst" | "evap" | "egr";

/** Edited cells only, keyed by cellKey(). Never mutated: every change makes a new object. */
export type Edits = Readonly<Record<string, number>>;

export interface Cell {
  readonly r: number;
  readonly c: number;
}

/** Inclusive on both ends, r0 <= r1 and c0 <= c1. */
export interface Rect {
  readonly r0: number;
  readonly c0: number;
  readonly r1: number;
  readonly c1: number;
}

/** A problem to show the user as is. */
export class TuneError extends Error {}

export const NO_EDITS: Edits = {};

export function cellKey(table: string, r: number, c: number): string {
  return `${table}:${r}:${c}`;
}

export function rectOf(a: Cell, b: Cell): Rect {
  return {
    r0: Math.min(a.r, b.r),
    c0: Math.min(a.c, b.c),
    r1: Math.max(a.r, b.r),
    c1: Math.max(a.c, b.c),
  };
}

function cellsIn(sel: Rect): Cell[] {
  const out: Cell[] = [];
  for (let r = sel.r0; r <= sel.r1; r++) {
    for (let c = sel.c0; c <= sel.c1; c++) out.push({ r, c });
  }
  return out;
}

export function originalAt(t: TuneTable, r: number, c: number): number {
  const v = t.cells[r]?.[c];
  if (v === undefined) throw new RangeError(`${t.name} has no cell ${r},${c}`);
  return v;
}

export function valueAt(t: TuneTable, edits: Edits, r: number, c: number): number {
  return edits[cellKey(t.name, r, c)] ?? originalAt(t, r, c);
}

function counts(t: TuneTable, value: number): number {
  return Math.round(value / t.step);
}

/** The nearest value the ECU can store that is inside the table's limits. */
export function snap(t: TuneTable, value: number): number {
  const lo = Math.ceil(t.lo / t.step - 1e-6) + 0; // + 0 turns -0 into 0
  const hi = Math.floor(t.hi / t.step + 1e-6);
  return Math.min(hi, Math.max(lo, counts(t, value))) * t.step;
}

/** Write values into cells. A value equal to the original removes the edit. */
function write(
  t: TuneTable,
  edits: Edits,
  values: readonly (readonly [Cell, number])[],
): Edits {
  const next: Record<string, number> = { ...edits };
  let changed = false;
  for (const [{ r, c }, raw] of values) {
    const key = cellKey(t.name, r, c);
    const value = snap(t, raw);
    if (counts(t, value) === counts(t, valueAt(t, edits, r, c))) continue;
    changed = true;
    if (counts(t, value) === counts(t, originalAt(t, r, c))) delete next[key];
    else next[key] = value;
  }
  return changed ? next : edits;
}

export type Op =
  | { readonly kind: "set" | "add" | "percent"; readonly value: number }
  | { readonly kind: "interpolate" | "smooth" | "reset" };

/** About five round numbers that reach at least from lo to hi. A flat curve gets some room around it. */
export function ticks(lo: number, hi: number): number[] {
  if (lo === hi) {
    const room = Math.abs(lo) * 0.1 || 1;
    return ticks(lo - room, hi + room);
  }
  const rough = (hi - lo) / 5;
  const size = 10 ** Math.floor(Math.log10(rough));
  const step = size * ([1, 2, 5].find((m) => m * size >= rough) ?? 10);
  const out: number[] = [];
  for (let k = Math.floor(lo / step); k <= Math.ceil(hi / step); k++) out.push(k * step);
  return out;
}

/** Axis positions for interpolation: the real breakpoints when the labels are numbers in
 *  order, otherwise evenly spaced. One throttle axis jumps from 25 to 50, so spacing matters. */
export function axisPositions(labels: readonly string[]): number[] {
  const n = labels.map(Number);
  const rising = n.every((v, i) => i === 0 || v > (n[i - 1] ?? NaN));
  const falling = n.every((v, i) => i === 0 || v < (n[i - 1] ?? NaN));
  return n.every(Number.isFinite) && (rising || falling) ? n : labels.map((_, i) => i);
}

function interpolate(t: TuneTable, edits: Edits, s: Rect): [Cell, number][] {
  const at = (r: number, c: number): number => valueAt(t, edits, r, c);
  const fraction = (axis: number[], i: number, from: number, to: number): number => {
    const a = axis[from] ?? 0;
    const b = axis[to] ?? 0;
    return a === b ? 0 : ((axis[i] ?? a) - a) / (b - a);
  };
  const rows = axisPositions(t.row_axis);
  const cols = axisPositions(t.col_axis);
  return cellsIn(s).map((cell) => {
    const y = fraction(rows, cell.r, s.r0, s.r1);
    const x = fraction(cols, cell.c, s.c0, s.c1);
    const top = at(s.r0, s.c0) * (1 - x) + at(s.r0, s.c1) * x;
    const bottom = at(s.r1, s.c0) * (1 - x) + at(s.r1, s.c1) * x;
    return [cell, top * (1 - y) + bottom * y];
  });
}

function smooth(t: TuneTable, edits: Edits, s: Rect): [Cell, number][] {
  return cellsIn(s).map((cell) => {
    let sum = 0;
    let weight = 0;
    for (let dr = -1; dr <= 1; dr++) {
      for (let dc = -1; dc <= 1; dc++) {
        const r = cell.r + dr;
        const c = cell.c + dc;
        if (r < 0 || c < 0 || r >= t.rows || c >= t.cols) continue;
        const w = (dr === 0 ? 2 : 1) * (dc === 0 ? 2 : 1);
        sum += w * valueAt(t, edits, r, c);
        weight += w;
      }
    }
    return [cell, sum / weight];
  });
}

/** Apply an operation to a selection. Returns the same object when nothing changed. */
export function applyOp(t: TuneTable, edits: Edits, sel: Rect, op: Op): Edits {
  const each = (f: (now: number, cell: Cell) => number): [Cell, number][] =>
    cellsIn(sel).map((cell) => [cell, f(valueAt(t, edits, cell.r, cell.c), cell)]);
  switch (op.kind) {
    case "set":
      return write(t, edits, each(() => op.value));
    case "add":
      return write(t, edits, each((now) => now + op.value));
    case "percent":
      return write(t, edits, each((now) => now * (1 + op.value / 100)));
    case "reset":
      return write(t, edits, each((_, cell) => originalAt(t, cell.r, cell.c)));
    case "interpolate":
      return write(t, edits, interpolate(t, edits, sel));
    case "smooth":
      return write(t, edits, smooth(t, edits, sel));
  }
}

export function editCount(edits: Edits, table: string): number {
  const prefix = `${table}:`;
  return Object.keys(edits).filter((k) => k.startsWith(prefix)).length;
}

export interface EditRow {
  readonly table: string;
  readonly row: number;
  readonly col: number;
  readonly original: number;
  readonly value: number;
}

export function codeIsOn(code: TroubleCode, edits: Edits): boolean {
  return (edits[cellKey(code.name, 0, 0)] ?? Number(code.on)) === 1;
}

/** Switch codes off or back on. Ones that are locked, or off in the original, stay as they are. */
export function switchCodes(edits: Edits, codes: readonly TroubleCode[], on: boolean): Edits {
  const next: Record<string, number> = { ...edits };
  let changed = false;
  for (const code of codes) {
    if (!code.on || code.lock !== null || codeIsOn(code, edits) === on) continue;
    changed = true;
    const key = cellKey(code.name, 0, 0);
    if (on) delete next[key];
    else next[key] = 0;
  }
  return changed ? next : edits;
}

/** The same for all codes of one emission control. Isuzu's calibrations that have the codes of the rear oxygen sensors
 *  off also have the mixture correction by these sensors off: it starts at 200 °C, the highest value of its table. So
 *  this does both. Otherwise the ECU would go on correcting by sensors that may be gone. */
export function switchControl(dump: Dump, edits: Edits, control: EmissionControl, on: boolean): Edits {
  const next = switchCodes(edits, dump.codes.filter((c) => c.emissions === control), on);
  const correction = control === "rear_o2" && dump.tables.find((t) => t.name === "rear_o2");
  if (!correction) return next;
  return applyOp(correction, next, { r0: 0, c0: 0, r1: 0, c1: 0 }, on ? { kind: "reset" } : { kind: "set", value: correction.hi });
}

/** The emissions codes that a tune switches off. Somebody has to answer for that before it is built or flashed. */
export function emissionsOff(dump: Dump, edits: Edits): string[] {
  return dump.codes.filter((c) => c.emissions !== null && c.on && !codeIsOn(c, edits)).map((c) => c.name);
}

/** What a tune changes, in words: "3 cells in 1 table, 24 trouble codes off, 2 of them for emissions". */
export function describeEdits(dump: Dump, edits: Edits): string {
  const tables = dump.tables.filter((t) => editCount(edits, t.name) > 0);
  const cells = tables.reduce((n, t) => n + editCount(edits, t.name), 0);
  const off = dump.codes.filter((c) => c.on && !codeIsOn(c, edits)).length;
  const emissions = emissionsOff(dump, edits).length;
  return [
    cells > 0 && `${plural(cells, "cell")} in ${plural(tables.length, "table")}`,
    off > 0 && `${plural(off, "trouble code")} off`,
    emissions > 0 && `${emissions === off ? "all" : `${emissions} of them`} for emissions`,
  ]
    .filter(Boolean)
    .join(", ");
}

/** Edits in table order, the form both the engine and tune files take. */
export function editRows(dump: Dump, edits: Edits): EditRow[] {
  const out: EditRow[] = [];
  for (const t of dump.tables) {
    for (const { r, c } of cellsIn({ r0: 0, c0: 0, r1: t.rows - 1, c1: t.cols - 1 })) {
      const value = edits[cellKey(t.name, r, c)];
      if (value !== undefined) {
        out.push({ table: t.name, row: r, col: c, original: originalAt(t, r, c), value });
      }
    }
  }
  for (const code of dump.codes) {
    const value = edits[cellKey(code.name, 0, 0)];
    if (value !== undefined) out.push({ table: code.name, row: 0, col: 0, original: Number(code.on), value });
  }
  return out;
}

// ── Undo history ────────────────────────────────────────────────────────────

export interface History {
  readonly past: readonly Edits[];
  readonly now: Edits;
  readonly future: readonly Edits[];
}

export const NEW_HISTORY: History = { past: [], now: NO_EDITS, future: [] };
const MAX_UNDO = 500;

export function commit(h: History, next: Edits): History {
  if (next === h.now) return h;
  return { past: [...h.past, h.now].slice(-MAX_UNDO), now: next, future: [] };
}

export function undo(h: History): History {
  const prev = h.past.at(-1);
  if (!prev) return h;
  return { past: h.past.slice(0, -1), now: prev, future: [h.now, ...h.future] };
}

export function redo(h: History): History {
  const next = h.future[0];
  if (!next) return h;
  return { past: [...h.past, h.now], now: next, future: h.future.slice(1) };
}

// ── Copy and paste (tab-separated, so it works with Excel, Numbers and Sheets) ──

export function toTsv(t: TuneTable, edits: Edits, sel: Rect): string {
  const lines: string[] = [];
  for (let r = sel.r0; r <= sel.r1; r++) {
    const line: string[] = [];
    for (let c = sel.c0; c <= sel.c1; c++) {
      line.push(String(Number(valueAt(t, edits, r, c).toFixed(6))));
    }
    lines.push(line.join("\t"));
  }
  return lines.join("\n");
}

/** Paste at the selection's top-left. One copied value fills the whole selection. */
export function pasteTsv(
  t: TuneTable,
  edits: Edits,
  sel: Rect,
  text: string,
): { edits: Edits; sel: Rect } {
  const grid = text
    .replace(/\r/g, "")
    .replace(/\n+$/, "")
    .split("\n")
    .map((line) => line.split("\t").map((s) => (s.trim() === "" ? NaN : Number(s))));
  const width = grid[0]?.length ?? 0;
  if (grid.some((line) => line.length !== width || !line.every(Number.isFinite))) {
    throw new TuneError("The clipboard is not a block of numbers, so nothing was pasted.");
  }
  const only = grid[0]?.[0];
  if (grid.length === 1 && width === 1 && only !== undefined) {
    return { edits: applyOp(t, edits, sel, { kind: "set", value: only }), sel };
  }
  const target: Rect = {
    r0: sel.r0,
    c0: sel.c0,
    r1: sel.r0 + grid.length - 1,
    c1: sel.c0 + width - 1,
  };
  if (target.r1 >= t.rows || target.c1 >= t.cols) {
    throw new TuneError(
      `The copied block is ${grid.length} × ${width} and does not fit from the selected cell.`,
    );
  }
  const values = cellsIn(target).map(
    ({ r, c }): [Cell, number] => [{ r, c }, grid[r - target.r0]?.[c - target.c0] ?? NaN],
  );
  return { edits: write(t, edits, values), sel: target };
}

// ── Tune files ──────────────────────────────────────────────────────────────

const FORMAT = "samson-tune";
const VERSION = 1;

/** A tune file holds the edits and the original value under each one, never the ECU's
 *  firmware, so it can be shared and checked against another dump. */
export function serializeTune(dump: Dump, edits: Edits): string {
  return (
    JSON.stringify(
      {
        format: FORMAT,
        version: VERSION,
        baseline: { file: dump.file, sha256: dump.sha256, ecu_id: dump.ecu_id },
        edits: editRows(dump, edits),
      },
      null,
      2,
    ) + "\n"
  );
}

function isObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

export interface TuneFile {
  readonly baselineFile: string;
  readonly baselineSha256: string;
  readonly edits: readonly EditRow[];
}

export function parseTune(text: string): TuneFile {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    data = null;
  }
  if (!isObject(data) || data["format"] !== FORMAT) {
    throw new TuneError("This is not a Samson tune file.");
  }
  if (data["version"] !== VERSION) {
    throw new TuneError("This tune was saved by a different version of Samson.");
  }
  const { baseline, edits } = data;
  if (
    !isObject(baseline) ||
    typeof baseline["file"] !== "string" ||
    typeof baseline["sha256"] !== "string" ||
    !Array.isArray(edits)
  ) {
    throw new TuneError("This tune file is damaged.");
  }
  return {
    baselineFile: baseline["file"],
    baselineSha256: baseline["sha256"],
    edits: edits.map((e: unknown): EditRow => {
      if (
        !isObject(e) ||
        typeof e["table"] !== "string" ||
        !Number.isInteger(e["row"]) ||
        !Number.isInteger(e["col"]) ||
        !Number.isFinite(e["original"]) ||
        !Number.isFinite(e["value"])
      ) {
        throw new TuneError("This tune file is damaged.");
      }
      return e as unknown as EditRow;
    }),
  };
}

/** Put a tune on a dump. It fits when every cell it edits holds the original value the tune
 *  was made from, which is what makes the edits mean the same thing. */
export function applyTune(dump: Dump, tune: TuneFile): Edits {
  const next: Record<string, number> = {};
  for (const e of tune.edits) {
    const code = dump.codes.find((x) => x.name === e.table);
    if (code) {
      if (!code.on || code.lock !== null || e.original !== 1 || e.value !== 0) {
        throw new TuneError(`This tune switches ${code.name} off, which this dump does not allow.`);
      }
      next[cellKey(code.name, 0, 0)] = 0;
      continue;
    }
    const t = dump.tables.find((x) => x.name === e.table);
    if (!t || e.row < 0 || e.col < 0 || e.row >= t.rows || e.col >= t.cols) {
      throw new TuneError(`This tune edits a table this dump does not have (${e.table}).`);
    }
    const here = originalAt(t, e.row, e.col);
    if (counts(t, here) !== counts(t, e.original)) {
      throw new TuneError(
        `This tune was made for a different calibration. ${t.title}, row ${e.row + 1}, ` +
          `column ${e.col + 1} was ${e.original.toFixed(t.decimals)} there and is ` +
          `${here.toFixed(t.decimals)} in this dump.`,
      );
    }
    const value = snap(t, e.value);
    if (Math.abs(value - e.value) > t.step) {
      throw new TuneError(`This tune has a value ${t.title} can't hold: ${e.value}.`);
    }
    if (counts(t, value) !== counts(t, here)) next[cellKey(t.name, e.row, e.col)] = value;
  }
  return next;
}
