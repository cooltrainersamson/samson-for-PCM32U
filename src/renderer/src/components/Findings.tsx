// The first thing to see of an opened dump: whose ECU it is, whether the read is good, and where
// everything is in it.
import type { CSSProperties, JSX } from "react";
import { checks, tableSize, transmission, type Check } from "@shared/tune/findings";
import type { Dump } from "@shared/tune/tune";
import { C, FONT_MONO, FONT_SANS } from "../tokens";
import { Facts, ui } from "./live";

const MARK: Record<Check["state"], { sign: string; color: string }> = {
  good: { sign: "✓", color: C.green },
  look: { sign: "!", color: C.yellow },
  bad: { sign: "✕", color: C.red },
};

export function Findings({ dump, onPick }: { dump: Dump; onPick: (table: string) => void }): JSX.Element {
  const { tables, missing, software } = dump;
  const setUpFor = transmission(dump);
  return (
    <section aria-label="This ECU" style={S.page}>
      <h2 style={ui.h2}>{dump.vehicle ?? dump.ecu_id ?? "Unknown ECU"}</h2>
      <p style={ui.lead}>What Samson found in {dump.file}</p>
      <ul style={S.checks}>
        {checks(dump).map((c) => (
          <li key={c.title} style={S.check}>
            <span aria-hidden style={{ color: MARK[c.state].color, fontWeight: 700, textAlign: "center" }}>{MARK[c.state].sign}</span>
            <div>
              <strong>{c.title}</strong>
              <div style={{ color: C.textMed }}>{c.text}</div>
            </div>
          </li>
        ))}
      </ul>
      <div style={ui.card}>
        <Facts
          rows={[
            ["ECU", <strong>{dump.ecu_id ?? "No name in it"}</strong>],
            dump.cal_text !== null && ["Calibration", dump.cal_text.replace(/^calibration /, "")],
            dump.options !== null && ["Options", dump.options],
            software !== null && ["Software", dump.known ? `${software}, known to Samson` : software],
            setUpFor !== null && ["Set up for", setUpFor],
          ]}
        />
      </div>
      {missing.length > 0 && tables.length > 0 && (
        <>
          <h3 style={S.h3}>Not found</h3>
          <table style={S.table}>
            <tbody>
              {missing.map((m) => (
                <tr key={m.title}>
                  <th scope="row" style={S.name}>{m.title}</th>
                  <td style={{ ...S.td, color: C.textMed }}>{m.why}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {tables.length > 0 && (
        <>
          <h3 style={S.h3}>Where everything is</h3>
          <table style={S.table}>
            <thead>
              <tr>
                {["Table", "Size", "Address"].map((x) => <th key={x} scope="col" style={{ ...S.td, color: C.textMed, fontWeight: 500 }}>{x}</th>)}
              </tr>
            </thead>
            {[...new Set(tables.map((t) => t.group))].map((g) => (
              <tbody key={g}>
                <tr><th scope="rowgroup" colSpan={3} style={S.group}>{g}</th></tr>
                {tables.filter((t) => t.group === g).map((t) => (
                  <tr key={t.name}>
                    <th scope="row" style={S.name}>
                      <button style={S.link} onClick={() => onPick(t.name)}>{t.title}</button>
                    </th>
                    <td style={S.td}>{tableSize(t)}</td>
                    <td style={{ ...S.td, fontFamily: FONT_MONO, userSelect: "text" }}>0x{t.addr.toString(16).toUpperCase()}</td>
                  </tr>
                ))}
              </tbody>
            ))}
          </table>
        </>
      )}
    </section>
  );
}

const cell: CSSProperties = { padding: "4px 24px 4px 0", textAlign: "left", verticalAlign: "top" };
const S = {
  page: { flex: 1, minWidth: 0, overflow: "auto", padding: "20px 24px 24px" },
  checks: { listStyle: "none", margin: "0 0 18px", padding: 0, display: "grid", gap: 10, maxWidth: 760, fontSize: 13, lineHeight: 1.5 },
  check: { display: "grid", gridTemplateColumns: "18px 1fr", gap: 10 },
  h3: { margin: "22px 0 6px", fontSize: 14 },
  table: { borderCollapse: "collapse", fontSize: 13 },
  td: cell,
  name: { ...cell, fontWeight: 400 },
  group: { ...cell, paddingTop: 12, color: C.textMed, fontSize: 12, fontWeight: 600 },
  link: { fontFamily: FONT_SANS, fontSize: 13, padding: 0, border: "none", background: "none", color: C.tiffany, cursor: "pointer", textAlign: "left" },
} satisfies Record<string, CSSProperties>;
