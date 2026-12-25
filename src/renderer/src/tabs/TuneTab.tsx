// Tune tab: open a dump, edit its calibration tables, and build tuned files from it.
// Nothing here talks to the ECU.
import {
  useEffect,
  useRef,
  useState,
  type ClipboardEvent,
  type CSSProperties,
  type JSX,
  type KeyboardEvent,
  type MouseEvent,
} from "react";
import { CurveGraph } from "../components/CurveGraph";
import { Findings } from "../components/Findings";
import { C, FONT_MONO, FONT_SANS, RADIUS } from "../tokens";
import { NO_TABLE, type FlashImage, type Tune } from "../useTune";
import { plural } from "@shared/text";
import { checks } from "@shared/tune/findings";
import {
  NO_EDITS,
  applyOp,
  cellKey,
  describeEdits,
  editCount,
  pasteTsv,
  originalAt,
  rectOf,
  toTsv,
  valueAt,
  type Cell,
  type Dump,
  type Edits,
  type Op,
  type Rect,
  type TuneTable,
} from "@shared/tune/tune";

type View = "tune" | "original" | "difference";

export function TuneTab({ tune, cableBusy }: {
  tune: Tune;
  /** The engine does one thing at a time, so opening and building wait for the cable. */
  cableBusy: boolean;
}): JSX.Element {
  const { dump, edits } = tune;
  const table = dump?.tables.find((t) => t.name === tune.table);

  const onKeyDown = (e: KeyboardEvent): void => {
    if (e.target instanceof HTMLInputElement) return; // the box has its own text undo
    const key = e.metaKey || e.ctrlKey ? e.key.toLowerCase() : "";
    if (key !== "z" && key !== "y") return;
    e.preventDefault();
    if (key === "y" || e.shiftKey) tune.redo();
    else tune.undo();
  };

  return (
    <div style={S.page} onKeyDown={onKeyDown}>
      <Toolbar tune={tune} cableBusy={cableBusy} />
      {tune.notice && (
        <div role="alert" style={{ ...S.notice, borderColor: tune.notice.kind === "error" ? C.red : C.tiffanyDim }}>
          <div style={{ flex: 1 }}>
            <div style={{ color: C.text }}>{tune.notice.text}</div>
            {tune.notice.hint && <div style={{ color: C.textMed, marginTop: 2 }}>{tune.notice.hint}</div>}
          </div>
          <button style={S.button} onClick={() => tune.setNotice(null)}>Dismiss</button>
        </div>
      )}
      {dump ? (
        <>
          <div style={{ display: "flex", flex: 1, minHeight: 0 }}>
            <TableList dump={dump} edits={edits} current={table?.name ?? NO_TABLE} onPick={tune.setTable} />
            {table
              ? <Editor key={`${dump.sha256}/${table.name}`} table={table} tune={tune} />
              : <Findings key={dump.sha256} dump={dump} onPick={tune.setTable} />}
          </div>
          <BuildBar dump={dump} tune={tune} cableBusy={cableBusy} hint={table ? "Select cells and type a value to start." : "Pick a table to start."} />
        </>
      ) : (
        <div style={S.empty}>
          <h2 style={{ margin: 0, fontSize: 22 }}>Open a dump to start tuning</h2>
          <p style={{ color: C.textMed, maxWidth: 520, lineHeight: 1.6, margin: "10px 0 20px" }}>
            Open a read of your ECU: all 1 MB of it, or only its calibration. Make one in the Read tab, or use one from a
            bench programmer. If the ECU was flashed after a full read, open a newer 32 KB backup right after it. Your
            files are never changed: edits are kept separately.
          </p>
          <button style={S.primary} disabled={tune.busy !== null || cableBusy} onClick={() => void tune.openDump()}>
            {tune.busy === "opening" ? "Opening…" : "Open dump…"}
          </button>
        </div>
      )}
    </div>
  );
}

function Toolbar({ tune, cableBusy }: { tune: Tune; cableBusy: boolean }): JSX.Element {
  const { dump, busy } = tune;
  return (
    <div style={S.toolbar} onMouseDown={keepFocus}>
      <button style={S.button} disabled={busy !== null || cableBusy} onClick={() => void tune.openDump()}>Open dump…</button>
      <button style={S.button} disabled={busy !== null} onClick={() => void tune.openTune()}>Open tune…</button>
      <button style={S.button} disabled={!dump || !tune.dirty} onClick={() => void tune.saveTune()}>Save tune…</button>
      <span style={S.divider} />
      <button style={S.button} disabled={!tune.canUndo} onClick={tune.undo}>Undo</button>
      <button style={S.button} disabled={!tune.canRedo} onClick={tune.redo}>Redo</button>
      <span style={{ flex: 1 }} />
      {dump && (
        <span style={{ color: C.textMed, fontSize: 12, textAlign: "right" }}>
          {dump.ecu_id && <strong style={{ color: C.text }}>{dump.ecu_id} </strong>}
          {dump.cal_text && `${dump.cal_text} · `}
          {dump.file}
          {tune.tunePath && ` · ${tune.tunePath.split(/[/\\]/).pop()}`}
          {tune.dirty && <span style={{ color: C.orangeLight }}> · Unsaved edits</span>}
        </span>
      )}
    </div>
  );
}

function TableList({ dump, edits, current, onPick }: {
  dump: Dump;
  edits: Edits;
  current: string;
  onPick: (name: string) => void;
}): JSX.Element {
  const groups = [...new Set(dump.tables.map((t) => t.group))];
  const pick = (name: string, text: string, badge: JSX.Element | false): JSX.Element => (
    <button
      key={name}
      aria-current={name === current}
      onClick={() => onPick(name)}
      style={{
        ...S.tableButton,
        background: name === current ? C.surfaceHi : "transparent",
        color: name === current ? C.text : C.textMed,
        boxShadow: name === current ? `inset 2px 0 0 ${C.tiffany}` : undefined,
      }}
    >
      <span style={{ flex: 1 }}>{text}</span>
      {badge}
    </button>
  );
  return (
    <nav aria-label="Calibration tables" style={S.sidebar}>
      {pick(NO_TABLE, "This ECU", checks(dump).some((c) => c.state !== "good") && <span style={S.badge} aria-label="has a remark">!</span>)}
      {groups.map((g) => (
        <div key={g}>
          <div style={S.group}>{g}</div>
          {dump.tables.filter((t) => t.group === g).map((t) => {
            const n = editCount(edits, t.name);
            return pick(t.name, t.title, n > 0 && <span style={S.badge} aria-label={`${n} edited`}>{n}</span>);
          })}
        </div>
      ))}
    </nav>
  );
}

function Editor({ table: t, tune }: { table: TuneTable; tune: Tune }): JSX.Element {
  const { edits } = tune;
  const [anchor, setAnchor] = useState<Cell>({ r: 0, c: 0 });
  const [head, setHead] = useState<Cell>({ r: 0, c: 0 });
  const [view, setView] = useState<View>("tune");
  const [draft, setDraft] = useState("");
  const grid = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLInputElement>(null);
  const sel = rectOf(anchor, head);
  const editing = view === "tune";
  const amount = draft.trim() === "" ? NaN : Number(draft);

  useEffect(() => {
    grid.current
      ?.querySelector(`[data-cell="${head.r}:${head.c}"]`)
      ?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [head]);

  const select = (cell: Cell, extend: boolean): void => {
    setHead(cell);
    if (!extend) setAnchor(cell);
  };
  const run = (op: Op): void => {
    tune.edit((now) => applyOp(t, now, sel, op));
    grid.current?.focus();
  };

  const onKeyDown = (e: KeyboardEvent): void => {
    const move = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[e.key];
    if (move) {
      e.preventDefault();
      const [dr = 0, dc = 0] = move;
      select(
        {
          r: Math.min(t.rows - 1, Math.max(0, head.r + dr)),
          c: Math.min(t.cols - 1, Math.max(0, head.c + dc)),
        },
        e.shiftKey,
      );
    } else if (e.metaKey || e.ctrlKey) {
      if (e.key.toLowerCase() === "a") {
        e.preventDefault();
        setAnchor({ r: 0, c: 0 });
        setHead({ r: t.rows - 1, c: t.cols - 1 });
      }
    } else if (editing && /^[-0-9.]$/.test(e.key)) {
      e.preventDefault(); // start typing a value for the selection
      setDraft(e.key);
      box.current?.focus();
    } else if (editing && (e.key === "Delete" || e.key === "Backspace")) {
      e.preventDefault();
      run({ kind: "reset" });
    }
  };
  const onCopy = (e: ClipboardEvent): void => {
    if (view === "difference") return;
    e.preventDefault();
    e.clipboardData.setData("text/plain", toTsv(t, editing ? edits : NO_EDITS, sel));
  };
  const onPaste = (e: ClipboardEvent): void => {
    if (!editing) return;
    e.preventDefault();
    try {
      const out = pasteTsv(t, edits, sel, e.clipboardData.getData("text/plain"));
      tune.edit(() => out.edits);
      setAnchor({ r: out.sel.r0, c: out.sel.c0 });
      setHead({ r: out.sel.r1, c: out.sel.c1 });
    } catch (err) {
      tune.setNotice({ kind: "error", text: err instanceof Error ? err.message : String(err) });
    }
  };

  const canInterpolate = sel.r1 - sel.r0 > 1 || sel.c1 - sel.c0 > 1;
  return (
    <section aria-label={t.title} style={S.editor}>
      <div style={{ display: "flex", alignItems: "flex-start", gap: 16 }}>
        <div style={{ flex: 1 }}>
          <h2 style={{ margin: 0, fontSize: 18 }}>
            {t.title} <span style={{ color: C.textMed, fontWeight: 400, fontSize: 13 }}>{t.unit}</span>
            <span title="Flash address of the first value in this dump" style={S.address}>
              0x{t.addr.toString(16).toUpperCase()}
            </span>
          </h2>
          <p style={{ margin: "4px 0 0", color: C.textMed, fontSize: 13 }}>{t.about}</p>
        </div>
        <div role="group" aria-label="View" style={{ display: "flex" }} onMouseDown={keepFocus}>
          {(["tune", "original", "difference"] as const).map((v) => (
            <button
              key={v}
              aria-pressed={view === v}
              onClick={() => setView(v)}
              style={{ ...S.button, borderRadius: 0, background: view === v ? C.borderActive : "transparent" }}
            >
              {{ tune: "Tune", original: "Original", difference: "Difference" }[v]}
            </button>
          ))}
        </div>
      </div>

      <div style={S.ops}>
        <input
          ref={box}
          aria-label="Amount"
          placeholder="Amount"
          inputMode="decimal"
          value={draft}
          disabled={!editing}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && Number.isFinite(amount)) run({ kind: "set", value: amount });
            else if (e.key === "Escape") grid.current?.focus();
          }}
          style={S.amount}
        />
        {([["set", "Set"], ["add", "Add"], ["percent", "Change by %"]] as const).map(([kind, label]) => (
          <button
            key={kind}
            style={S.button}
            disabled={!editing || !Number.isFinite(amount)}
            onClick={() => run({ kind, value: amount })}
          >
            {label}
          </button>
        ))}
        <span style={S.divider} />
        <button
          style={S.button}
          disabled={!editing || !canInterpolate}
          title="Fill the selection evenly between its corner cells"
          onClick={() => run({ kind: "interpolate" })}
        >
          Interpolate
        </button>
        <button
          style={S.button}
          disabled={!editing}
          title="Blend each selected cell with its neighbours"
          onClick={() => run({ kind: "smooth" })}
        >
          Smooth
        </button>
        <button style={S.button} disabled={!editing} onClick={() => run({ kind: "reset" })}>Reset to original</button>
        <span style={{ flex: 1 }} />
        <SelectionInfo t={t} edits={edits} sel={sel} />
      </div>

      <div style={{ ...S.body, flexDirection: t.rows === 1 ? "column" : "row" }}>
        <Grid
          t={t}
          edits={edits}
          view={view}
          sel={sel}
          head={head}
          refTo={grid}
          onSelect={select}
          onKeyDown={onKeyDown}
          onCopy={onCopy}
          onPaste={onPaste}
        />
        {isCurve(t) && (
          <CurveGraph
            t={t}
            edits={edits}
            sel={sel}
            head={head}
            onSelect={(cell, extend) => {
              grid.current?.focus();
              select(cell, extend);
            }}
          />
        )}
      </div>
    </section>
  );
}

function SelectionInfo({ t, edits, sel }: { t: TuneTable; edits: Edits; sel: Rect }): JSX.Element {
  const fmt = (v: number): string => v.toFixed(t.decimals);
  const values: number[] = [];
  for (let r = sel.r0; r <= sel.r1; r++) {
    for (let c = sel.c0; c <= sel.c1; c++) values.push(valueAt(t, edits, r, c));
  }
  let text: string;
  if (values.length === 1) {
    const now = fmt(valueAt(t, edits, sel.r0, sel.c0));
    const was = fmt(originalAt(t, sel.r0, sel.c0));
    text = now === was ? now : `${now} (was ${was})`;
  } else {
    const mean = values.reduce((a, b) => a + b, 0) / values.length;
    text = `${values.length} cells: ${fmt(Math.min(...values))} to ${fmt(Math.max(...values))}, average ${fmt(mean)}`;
  }
  return <span aria-live="polite" style={{ color: C.textMed, fontSize: 12, fontFamily: FONT_MONO }}>{text}</span>;
}

function Grid({ t, edits, view, sel, head, refTo, onSelect, onKeyDown, onCopy, onPaste }: {
  t: TuneTable;
  edits: Edits;
  view: View;
  sel: Rect;
  head: Cell;
  refTo: React.RefObject<HTMLDivElement | null>;
  onSelect: (cell: Cell, extend: boolean) => void;
  onKeyDown: (e: KeyboardEvent) => void;
  onCopy: (e: ClipboardEvent) => void;
  onPaste: (e: ClipboardEvent) => void;
}): JSX.Element {
  const shown = t.cells.map((row, r) =>
    row.map((original, c) => {
      if (view === "original") return original;
      const now = valueAt(t, edits, r, c);
      return view === "tune" ? now : now - original;
    }),
  );
  const flat = shown.flat();
  const lo = Math.min(...flat);
  const hi = Math.max(...flat);
  const reach = Math.max(Math.abs(lo), Math.abs(hi));

  const color = (v: number): string => {
    if (view === "difference") {
      if (v === 0) return "transparent";
      const strength = 0.25 + 0.5 * (Math.abs(v) / reach);
      return v > 0 ? `rgba(212,112,10,${strength})` : `rgba(64,128,220,${strength})`;
    }
    const x = hi > lo ? (v - lo) / (hi - lo) : 0;
    return `hsl(${210 - 210 * x}, 55%, 28%)`;
  };
  const text = (v: number): string => {
    if (view !== "difference") return v.toFixed(t.decimals);
    return v === 0 ? "·" : `${v > 0 ? "+" : ""}${v.toFixed(t.decimals)}`;
  };

  return (
    <div
      ref={refTo}
      role="grid"
      aria-label={`${t.title} values`}
      aria-multiselectable
      tabIndex={0}
      onKeyDown={onKeyDown}
      onCopy={onCopy}
      onPaste={onPaste}
      style={{ ...S.grid, flex: isCurve(t) ? "none" : 1 }}
    >
      <table style={{ borderCollapse: "separate", borderSpacing: 0, fontFamily: FONT_MONO, fontSize: 12 }}>
        <thead style={{ position: "sticky", top: 0, zIndex: 2, background: C.bg }}>
          {t.col_label && (
            <tr>
              <th style={S.axis} />
              <th colSpan={t.cols} style={{ ...S.axis, textAlign: "left" }}>{t.col_label}</th>
            </tr>
          )}
          <tr>
            <th style={{ ...S.axis, ...S.stickLeft, textAlign: "left" }}>{t.row_label}</th>
            {t.col_axis.map((label, c) => (
              <th key={c} scope="col" style={{ ...S.axis, color: c >= sel.c0 && c <= sel.c1 ? C.tiffany : C.textMed }}>
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((row, r) => (
            <tr key={r}>
              <th
                scope="row"
                style={{ ...S.axis, ...S.stickLeft, color: r >= sel.r0 && r <= sel.r1 ? C.tiffany : C.textMed }}
              >
                {t.row_label ? t.row_axis[r] : ""}
              </th>
              {row.map((v, c) => {
                const selected = r >= sel.r0 && r <= sel.r1 && c >= sel.c0 && c <= sel.c1;
                const edited = view === "tune" && cellKey(t.name, r, c) in edits;
                const isHead = r === head.r && c === head.c;
                return (
                  <td
                    key={c}
                    data-cell={`${r}:${c}`}
                    aria-selected={selected}
                    title={edited ? `Was ${originalAt(t, r, c).toFixed(t.decimals)}` : undefined}
                    onMouseDown={(e) => {
                      if (e.button !== 0) return;
                      e.preventDefault(); // no text selection while dragging
                      refTo.current?.focus();
                      onSelect({ r, c }, e.shiftKey);
                    }}
                    onMouseEnter={(e) => {
                      if (e.buttons === 1) onSelect({ r, c }, true);
                    }}
                    style={{
                      ...S.cell,
                      backgroundColor: color(v),
                      backgroundImage: selected
                        ? "linear-gradient(rgba(129,216,208,0.32), rgba(129,216,208,0.32))"
                        : undefined,
                      boxShadow: isHead
                        ? `inset 0 0 0 2px ${C.tiffany}`
                        : edited
                          ? `inset 0 0 0 1px ${C.orangeLight}`
                          : undefined,
                      fontWeight: edited ? 700 : 400,
                      color: edited ? "#ffd9a0" : C.text,
                    }}
                  >
                    {text(v)}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function BuildBar({ dump, tune, cableBusy, hint }: { dump: Dump; tune: Tune; cableBusy: boolean; hint: string }): JSX.Element {
  const { edits, image, busy } = tune;
  const changes = describeEdits(dump, edits);
  let status = hint;
  if (dump.build_blocker) status = dump.tables.length > 0 ? `${dump.build_blocker} You can look around and edit, but not build.` : dump.build_blocker;
  else if (tune.unanswered) status = `Edited: ${changes}. Before you build this, confirm in Codes that you may switch emissions codes off.`;
  else if (changes) status = `Edited: ${changes}.`;
  return (
    <div style={S.buildBar}>
      <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
        <span style={{ flex: 1, color: dump.build_blocker || tune.unanswered ? C.orangeLight : C.textMed, fontSize: 13 }}>{status}</span>
        <button
          style={S.primary}
          disabled={changes === "" || busy !== null || cableBusy || dump.build_blocker !== null || tune.unanswered}
          onClick={() => void tune.build()}
        >
          {busy === "building" ? "Building…" : "Build tuned files"}
        </button>
      </div>
      {image && <Built image={image} hasBackup={dump.sa3_path !== null} />}
    </div>
  );
}

function Built({ image, hasBackup }: { image: FlashImage; hasBackup: boolean }): JSX.Element {
  return (
    <div role="status" style={S.built}>
      <div style={{ color: C.green, fontWeight: 600 }}>
        Built and checked: {plural(image.changed_bytes, "byte")} changed, ECU checksum clean.
      </div>
      <dl style={S.files}>
        {image.sa3 && (
          <>
            <dt>For the cable flasher</dt>
            <dd style={S.file}>{image.sa3.file} <span style={{ color: C.textMed }}>CRC {image.sa3.crc}</span></dd>
          </>
        )}
        {image.full && (
          <>
            <dt>Full 1 MB image</dt>
            <dd style={S.file}>
              {image.full.file}{" "}
              <span style={{ color: C.textMed }}>
                {image.full.order === "swapped" ? "bench byte order, like your dump" : "ECU byte order, like your dump"}
              </span>
            </dd>
          </>
        )}
      </dl>
      <div style={{ color: C.textMed }}>
        {image.full
          ? "Saved next to your dump. You don’t need these files to flash with Samson: the Flash tab builds on what is in the ECU at that moment."
          : "Saved next to your dump: the 32 KB from 0x8000 on, for a tool that writes just those. There is no full image, because the ECU’s software was not read."}
      </div>
      {image.sa3 && !hasBackup && (
        <p style={{ margin: "6px 0 0", maxWidth: 820 }}>
          If you use the cable file with another flasher: it replaces the ECU’s whole calibration, not just
          your edits. If the ECU was flashed after this dump was read, that would undo it. Save your tune, open
          the newer 32 KB backup on top of this dump, then open the tune and build again.
        </p>
      )}
    </div>
  );
}

/** Clicking a toolbar button leaves the keyboard with the grid. */
function keepFocus(e: MouseEvent): void {
  e.preventDefault();
}

/** One-dimensional, and long enough for a graph to say something. */
function isCurve(t: TuneTable): boolean {
  return (t.rows === 1 || t.cols === 1) && t.rows * t.cols > 2;
}

const buttonBase: CSSProperties = {
  fontFamily: FONT_SANS,
  fontSize: 13,
  padding: "6px 12px",
  borderRadius: RADIUS.sm,
  cursor: "pointer",
};
const S = {
  page: { display: "flex", flexDirection: "column", height: "100%", fontFamily: FONT_SANS },
  toolbar: {
    display: "flex",
    alignItems: "center",
    gap: 8,
    padding: "10px 16px",
    borderBottom: `1px solid ${C.border}`,
    background: C.surface,
  },
  button: { ...buttonBase, background: "transparent", color: C.text, border: `1px solid ${C.borderActive}` },
  primary: { ...buttonBase, background: C.tiffany, color: "#081210", border: "none", fontWeight: 700, padding: "9px 18px" },
  divider: { width: 1, height: 20, background: C.borderActive, margin: "0 4px" },
  notice: {
    display: "flex",
    alignItems: "center",
    gap: 16,
    margin: "12px 16px 0",
    padding: "10px 14px",
    border: "1px solid",
    borderRadius: RADIUS.md,
    background: C.surface,
    fontSize: 13,
    lineHeight: 1.5,
  },
  empty: {
    flex: 1,
    display: "flex",
    flexDirection: "column",
    alignItems: "center",
    justifyContent: "center",
    textAlign: "center",
    padding: 32,
  },
  sidebar: { width: 250, flexShrink: 0, overflow: "auto", borderRight: `1px solid ${C.border}`, paddingTop: 4 },
  group: { padding: "12px 14px 4px", fontSize: 12, fontWeight: 600, color: C.textMed },
  tableButton: {
    display: "flex",
    alignItems: "center",
    gap: 8,
    width: "100%",
    padding: "7px 14px",
    border: "none",
    fontFamily: FONT_SANS,
    fontSize: 13,
    textAlign: "left",
    cursor: "pointer",
  },
  badge: { background: C.orangeLight, color: "#081210", borderRadius: 8, padding: "0 7px", fontSize: 11, fontWeight: 700 },
  editor: { flex: 1, minWidth: 0, display: "flex", flexDirection: "column", padding: "16px 20px 0" },
  ops: { display: "flex", alignItems: "center", flexWrap: "wrap", gap: 8, margin: "14px 0 12px" },
  amount: {
    width: 96,
    padding: "6px 10px",
    fontFamily: FONT_MONO,
    fontSize: 13,
    color: C.text,
    background: C.bg,
    border: `1px solid ${C.borderActive}`,
    borderRadius: RADIUS.sm,
  },
  address: { marginLeft: 12, color: C.textMed, fontFamily: FONT_MONO, fontWeight: 400, fontSize: 12 },
  body: { flex: 1, minHeight: 0, display: "flex", gap: 24, paddingBottom: 12 },
  // Without a reserved gutter, a narrow grid is sized as if its scrollbar took no room.
  grid: { minHeight: 0, maxWidth: "100%", overflow: "auto", scrollbarGutter: "stable", userSelect: "none" },
  axis: { padding: "4px 5px", textAlign: "right", fontWeight: 500, color: C.textMed, whiteSpace: "nowrap" },
  stickLeft: { position: "sticky", left: 0, zIndex: 1, background: C.bg, paddingRight: 10 },
  cell: {
    padding: "4px 5px",
    minWidth: 46,
    scrollMargin: "52px 0 0 100px", // keep the active cell clear of the fixed headers
    textAlign: "right",
    whiteSpace: "nowrap",
    borderRight: `1px solid ${C.bg}`,
    borderBottom: `1px solid ${C.bg}`,
    cursor: "cell",
  },
  buildBar: { borderTop: `1px solid ${C.border}`, background: C.surface, padding: "12px 20px" },
  built: { marginTop: 10, paddingTop: 10, borderTop: `1px solid ${C.border}`, fontSize: 13, lineHeight: 1.6 },
  files: { display: "grid", gridTemplateColumns: "max-content 1fr", gap: "2px 16px", margin: "4px 0", color: C.textMed },
  file: { margin: 0, fontFamily: FONT_MONO, fontSize: 12, color: C.text, alignSelf: "center", userSelect: "text" },
} satisfies Record<string, CSSProperties>;
