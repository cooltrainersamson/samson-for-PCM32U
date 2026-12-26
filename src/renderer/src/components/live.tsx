// Shared by the screens that work with the ECU: their look, the steps of a run as they happen,
// what went wrong, and the button that turns flashing on.
import { useId, useRef, useState, type CSSProperties, type JSX, type ReactNode } from "react";
import { sentence } from "@shared/text";
import { PHASE_LABELS, type PhaseId, type Reason } from "@shared/ipc/events";
import { C, FONT_SANS } from "../tokens";
import { reasonAgainst, type Run, type RunState } from "../useRun";
import { PhaseCard } from "./PhaseCard";
import { WireLog } from "./WireLog";

const button: CSSProperties = {
  fontFamily: FONT_SANS,
  fontSize: 13,
  padding: "10px 18px",
  borderRadius: 6,
  cursor: "pointer",
  whiteSpace: "nowrap",
};
export const ui = {
  primary: { ...button, background: C.tiffany, color: "#081210", border: "none", fontWeight: 700 },
  secondary: { ...button, background: "transparent", color: C.text, border: `1px solid ${C.borderActive}` },
  caution: { ...button, background: C.orangeLight, color: "#120800", border: "none", fontWeight: 700 },
  h2: { margin: 0, fontSize: 20, fontWeight: 700 },
  lead: { margin: "6px 0 18px", color: C.textMed, fontSize: 13, lineHeight: 1.6, maxWidth: 640 },
  card: {
    background: C.surface,
    border: `1px solid ${C.border}`,
    borderRadius: 8,
    padding: 16,
    marginBottom: 14,
  },
  facts: { display: "grid", gridTemplateColumns: "max-content 1fr", gap: "6px 18px", margin: 0, fontSize: 13 },
} satisfies Record<string, CSSProperties>;

/** What the screen is about on the left, the wire traffic of the current run on the right. */
export function LiveLayout({ run, children }: { run: Run; children: ReactNode }): JSX.Element {
  const { wire, warnings } = run.state;
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "minmax(420px, 1fr) minmax(320px, 420px)",
        gap: 24,
        height: "100%",
        padding: "24px 24px 0",
        overflow: "hidden",
        fontFamily: FONT_SANS,
      }}
    >
      <div style={{ overflowY: "auto", paddingRight: 6, paddingBottom: 24 }}>{children}</div>
      <div style={{ display: "flex", flexDirection: "column", gap: 12, overflow: "hidden", paddingBottom: 24 }}>
        <h3 style={{ margin: 0, fontSize: 12, fontWeight: 600, color: C.textMed }}>Wire traffic</h3>
        <WireLog entries={wire} maxHeight={520} />
        {warnings.map((w, i) => (
          <div key={i} role="status" style={{ color: C.yellow, fontSize: 12, lineHeight: 1.5 }}>{sentence(w)}</div>
        ))}
      </div>
    </div>
  );
}

/** The steps of the current or last run. While it runs, the ones still to come are shown too. */
export function LiveSteps({ state, phases }: { state: RunState; phases: readonly PhaseId[] }): JSX.Element {
  return (
    <div aria-live="polite">
      {phases
        .filter((id) => state.active || state.phases[id].status !== "idle")
        .map((id) => (
          <PhaseCard key={id} label={PHASE_LABELS[id]} phase={state.phases[id]} emphasis={state.phases[id].status === "running"} />
        ))}
    </div>
  );
}

export function Problems({ state }: { state: RunState }): JSX.Element | null {
  if (state.errors.length === 0) return null;
  return (
    <div role="alert" style={{ ...ui.card, borderColor: C.red }}>
      {state.errors.map((e, i) => (
        <div key={i} style={{ marginTop: i === 0 ? 0 : 10 }}>
          <Explained {...e} />
        </div>
      ))}
    </div>
  );
}

/** Where reading or writing would start: why that is not possible, if so. */
export function CantReachEcu({ what, state }: { what: "cant_read" | "cant_write"; state: RunState }): JSX.Element | null {
  const reason = reasonAgainst(what, state.results);
  if (!reason) return null;
  return (
    <div role="status" style={{ ...ui.card, borderColor: C.yellow }}>
      <Obstacle reason={reason} busy={state.active} />
      {state.results.cable_capability?.[what] && !reason.turn_on && (
        <div style={{ fontSize: 13, lineHeight: 1.6, color: C.textMed }}>If you plug in another cable, test it in Connect first.</div>
      )}
    </div>
  );
}

/** Why something can't be done, next to the button that changes that, if there is one. */
export function Obstacle({ reason, busy }: { reason: Reason; busy: boolean }): JSX.Element {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
      <div style={{ flex: 1 }}><Explained {...reason} /></div>
      {reason.turn_on && <TurnOnFlashing disabled={busy} />}
    </div>
  );
}

const BENCH_TEST = "https://github.com/cooltrainersamson/samson-for-PCM32U/blob/main/engine/flash-program/BENCH_TEST.md";

/** No real ECU has run Samson's own flash program yet. So before it is turned on, somebody has to accept what that means. */
function TurnOnFlashing({ disabled }: { disabled: boolean }): JSX.Element {
  const dialog = useRef<HTMLDialogElement>(null);
  const [accepted, setAccepted] = useState(false);
  const title = useId();
  const ask = (): void => {
    setAccepted(false);
    dialog.current?.showModal();
  };
  const turnOn = (): void => {
    dialog.current?.close();
    void window.samson.allowFlashing(true);
  };
  return (
    <>
      <button style={ui.secondary} disabled={disabled} onClick={ask}>Turn on flashing…</button>
      <dialog
        ref={dialog}
        aria-labelledby={title}
        style={{ width: 520, padding: 24, background: C.surface, color: C.text, border: `1px solid ${C.borderActive}`, borderRadius: 10, fontSize: 14, lineHeight: 1.6 }}
      >
        <h2 id={title} style={ui.h2}>Turn on flashing?</h2>
        <p style={{ margin: "10px 0" }}>
          Samson can then write to an ECU, and read all of one. Both take a small program that runs inside the ECU. So far
          only simulated ECUs have run Samson’s, no real one.
        </p>
        <ul style={{ margin: 0, paddingLeft: 20, color: C.textMed }}>
          <li>
            <strong style={{ color: C.orangeLight }}>It can leave an ECU dead.</strong> Then only a bench programmer can bring
            it back.
          </li>
          <li>
            <strong style={{ color: C.text }}>Try it on a spare ECU first</strong>, on the bench.{" "}
            <a href={BENCH_TEST} target="_blank" rel="noreferrer" style={{ color: C.tiffany }}>This is how, step by step</a>
          </li>
          <li>Writing takes a TOPDON X3. Over an OBDLink Samson only reads.</li>
        </ul>
        <label style={{ display: "flex", gap: 10, margin: "16px 0 20px", cursor: "pointer" }}>
          <input type="checkbox" checked={accepted} onChange={(e) => setAccepted(e.target.checked)} />
          I know that this can ruin an ECU, and I take that risk.
        </label>
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 10 }}>
          <button style={ui.secondary} onClick={() => dialog.current?.close()}>Cancel</button>
          <button style={ui.caution} disabled={!accepted} onClick={turnOn}>Turn on flashing</button>
        </div>
      </dialog>
    </>
  );
}

function Explained({ message, why, fix }: Reason): JSX.Element {
  return (
    <div style={{ fontSize: 13, lineHeight: 1.6 }}>
      <strong style={{ color: C.text }}>{sentence(message)}</strong>
      {why && <div style={{ color: C.textMed }}>{sentence(why)}</div>}
      {fix && <div style={{ color: C.tiffany }}>{sentence(fix)}</div>}
    </div>
  );
}

/** Below this, a battery may not hold up through a flash. */
export const LOW_BATTERY = 12;

export function Battery({ volts }: { volts: number | null }): JSX.Element {
  if (volts === null) return <span style={{ color: C.textMed }}>The cable did not report it</span>;
  const low = volts < LOW_BATTERY;
  return (
    <span style={{ color: low ? C.yellow : C.text }}>
      {volts.toFixed(1)} V{low && ". That is low: connect a charger before you flash"}
    </span>
  );
}

export function Facts({ rows }: { rows: readonly (readonly [string, ReactNode] | false)[] }): JSX.Element {
  return (
    <dl style={ui.facts}>
      {rows.map((row) =>
        row ? (
          <div key={row[0]} style={{ display: "contents" }}>
            <dt style={{ color: C.textMed }}>{row[0]}</dt>
            <dd style={{ margin: 0, color: C.text, userSelect: "text" }}>{row[1]}</dd>
          </div>
        ) : null,
      )}
    </dl>
  );
}
