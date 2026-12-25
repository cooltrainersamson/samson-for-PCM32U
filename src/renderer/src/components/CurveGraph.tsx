// Graph of a one-dimensional table. A kink is obvious here and easy to miss in a column of
// numbers. It shares the grid's selection, and the grid next to it holds every value.
import { useLayoutEffect, useRef, useState, type JSX, type MouseEvent } from "react";
import { C, FONT_MONO } from "../tokens";
import {
  axisPositions,
  originalAt,
  ticks,
  valueAt,
  type Cell,
  type Edits,
  type Rect,
  type TuneTable,
} from "@shared/tune/tune";

/** Space around the plot, for the axis numbers and the axis title. */
const PAD = { left: 52, right: 14, top: 12, bottom: 44 };

export function CurveGraph({ t, edits, sel, head, onSelect }: {
  t: TuneTable;
  edits: Edits;
  sel: Rect;
  head: Cell;
  onSelect: (cell: Cell, extend: boolean) => void;
}): JSX.Element {
  const [hover, setHover] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const [{ w, h }, setSize] = useState({ w: 0, h: 0 });
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const watch = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }));
    watch.observe(el);
    return () => watch.disconnect();
  }, []);

  const down = t.cols === 1; // the curve runs down the rows, otherwise along the columns
  const labels = down ? t.row_axis : t.col_axis;
  const at = axisPositions(labels);
  const values = at.map((_, i) => {
    const cell = down ? { r: i, c: 0 } : { r: 0, c: i };
    return { cell, now: valueAt(t, edits, cell.r, cell.c), original: originalAt(t, cell.r, cell.c) };
  });
  const edited = values.some((v) => v.now !== v.original);

  const all = values.flatMap((v) => [v.now, v.original]);
  const yTicks = ticks(Math.min(...all), Math.max(...all));
  const [yLo = 0, yHi = 1] = [yTicks[0], yTicks.at(-1)];
  const [xLo = 0, xHi = 1] = [at[0], at.at(-1)];
  const right = Math.max(PAD.left, w - PAD.right);
  const bottom = Math.max(PAD.top, h - PAD.bottom);
  const px = (v: number): number => PAD.left + ((v - xLo) / (xHi - xLo)) * (right - PAD.left);
  const py = (v: number): number => bottom - ((v - yLo) / (yHi - yLo)) * (bottom - PAD.top);
  const points = values.map((v, i) => ({ ...v, i, x: px(at[i] ?? 0) }));
  const line = (of: "now" | "original"): string => points.map((p) => `${p.x},${py(p[of])}`).join(" ");

  const nearest = (e: MouseEvent<SVGSVGElement>): (typeof points)[number] | undefined => {
    const x = e.clientX - e.currentTarget.getBoundingClientRect().left;
    return [...points].sort((a, b) => Math.abs(a.x - x) - Math.abs(b.x - x))[0];
  };
  const pick = (e: MouseEvent<SVGSVGElement>, extend: boolean): void => {
    const p = nearest(e);
    if (p) onSelect(p.cell, extend);
  };

  const pointed = hover === null ? undefined : points[hover];
  const active = points[down ? head.r : head.c];
  const from = points[down ? sel.r0 : sel.c0]?.x ?? PAD.left;
  const to = points[down ? sel.r1 : sel.c1]?.x ?? PAD.left;
  const readout = (color: string, name: string, value: number | undefined): JSX.Element => (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
      <span style={{ width: 14, height: 2, background: color }} />
      {value !== undefined && <strong style={{ color: C.text, fontFamily: FONT_MONO }}>{value.toFixed(t.decimals)}</strong>}
      {name}
    </span>
  );

  return (
    <figure style={{ margin: 0, flex: 1, minWidth: 0, minHeight: 0, maxWidth: 900, maxHeight: 480, display: "flex", flexDirection: "column" }}>
      <figcaption
        style={{ display: "flex", flex: "none", alignItems: "center", gap: 18, height: 22, fontSize: 12, color: C.textMed, paddingLeft: PAD.left }}
      >
        {pointed && <span>{t.row_label || t.col_label} <strong style={{ color: C.text }}>{labels[pointed.i]}</strong></span>}
        {edited && readout(C.orangeLight, "Tune", pointed?.now)}
        {(edited || pointed) && readout(C.textMed, "Original", pointed?.original)}
      </figcaption>
      <div ref={box} style={{ flex: 1, minHeight: 0, overflow: "hidden" }}>
        <svg
          width={w}
          height={h}
          role="img"
          aria-label={`${t.title} graph`}
          style={{ display: "block", cursor: "crosshair", fontFamily: FONT_MONO, fontSize: 11 }}
          onMouseDown={(e) => {
            if (e.button !== 0) return;
            e.preventDefault();
            pick(e, e.shiftKey);
          }}
          onMouseMove={(e) => {
            setHover(nearest(e)?.i ?? null);
            if (e.buttons === 1) pick(e, true);
          }}
          onMouseLeave={() => setHover(null)}
        >
          {yTicks.map((v) => (
            <g key={v}>
              <line x1={PAD.left} x2={right} y1={py(v)} y2={py(v)} stroke={C.border} />
              <text x={PAD.left - 8} y={py(v) + 4} textAnchor="end" fill={C.textMed}>{v.toLocaleString("en-US")}</text>
            </g>
          ))}
          {ticks(xLo, xHi).filter((v) => v >= xLo && v <= xHi).map((v) => (
            <text key={v} x={px(v)} y={bottom + 18} textAnchor="middle" fill={C.textMed}>{v.toLocaleString("en-US")}</text>
          ))}
          <text x={(PAD.left + right) / 2} y={h - 6} textAnchor="middle" fill={C.textMed}>{t.row_label || t.col_label}</text>
          <rect x={from - 1} y={PAD.top} width={to - from + 2} height={bottom - PAD.top} fill={C.tiffany} opacity={0.14} />
          {pointed && <line x1={pointed.x} x2={pointed.x} y1={PAD.top} y2={bottom} stroke={C.textDim} />}
          <polyline points={line("original")} fill="none" stroke={C.textMed} strokeWidth={2} strokeLinejoin="round" />
          {edited && (
            <polyline points={line("now")} fill="none" stroke={C.orangeLight} strokeWidth={2} strokeLinejoin="round" />
          )}
          {active && <circle cx={active.x} cy={py(active.now)} r={5} fill={C.tiffany} stroke={C.bg} strokeWidth={2} />}
        </svg>
      </div>
    </figure>
  );
}
