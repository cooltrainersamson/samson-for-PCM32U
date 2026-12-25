// Trouble codes of the open dump. Switching one off is an edit of the tune like any other.
import type { CSSProperties, JSX } from "react";
import { DTC_DB } from "@shared/pcm32u/dtcs";
import { codeIsOn, switchCodes, type TroubleCode } from "@shared/tune/tune";
import { sentence } from "@shared/text";
import { ui } from "../components/live";
import { C, FONT_MONO, FONT_SANS } from "../tokens";
import type { Tune } from "../useTune";

const NAMES = new Map(DTC_DB.map((d) => [d.code, d.desc]));

export function CodesTab({ tune, onOpenDump }: { tune: Tune; onOpenDump: () => void }): JSX.Element {
  const { dump, edits } = tune;
  if (!dump) {
    return (
      <div style={{ ...S.page, textAlign: "center", paddingTop: 120 }}>
        <h2 style={ui.h2}>Open a dump to see its trouble codes</h2>
        <p style={{ ...ui.lead, margin: "8px auto 18px" }}>
          The list comes out of the ECU’s own software, so it needs a full read of the ECU.
        </p>
        <button style={ui.primary} onClick={onOpenDump}>Open dump…</button>
      </div>
    );
  }
  const on = dump.codes.filter((c) => c.on);
  const swap = on.filter((c) => c.manual_swap);
  const others = on.filter((c) => c.lock === null && !c.manual_swap);
  const locked = [...new Set(on.flatMap((c) => c.lock ?? []))];
  const set = (codes: readonly TroubleCode[], value: boolean): void => tune.edit((now) => switchCodes(now, codes, value));
  const swapOff = swap.every((c) => !codeIsOn(c, edits));

  return (
    <div style={S.page}>
      <h2 style={ui.h2}>Trouble codes</h2>
      <p style={ui.lead}>
        A code that is off is never set, so the ECU no longer reacts to that fault and nobody is told about it. It does
        not repair anything. Switched codes are part of your tune: they are saved, built and flashed with it.
      </p>
      {dump.codes.length === 0 && (
        <p style={{ ...ui.lead, color: C.yellow }}>The list of codes could not be verified in this dump, so it is not shown.</p>
      )}
      {swap.length > 0 && (
        <Section
          title="Automatic transmission"
          text={`Only switch these off if the automatic is gone. They are the ${swap.length} codes that Isuzu’s own manual-transmission calibration has off.`}
          action={
            <button style={swapOff ? ui.secondary : ui.primary} onClick={() => set(swap, swapOff)}>
              {swapOff ? "Switch all back on" : "Switch all off"}
            </button>
          }
        >
          {swap.map((c) => <Code key={c.name} code={c} on={codeIsOn(c, edits)} onSet={(v) => set([c], v)} />)}
        </Section>
      )}
      {others.length > 0 && (
        <Section title="Cruise and traction control" text="For cars where these are not fitted.">
          {others.map((c) => <Code key={c.name} code={c} on={codeIsOn(c, edits)} onSet={(v) => set([c], v)} />)}
        </Section>
      )}
      {locked.length > 0 && (
        <details style={ui.card}>
          <summary style={{ cursor: "pointer", fontWeight: 700, fontSize: 14 }}>
            {on.filter((c) => c.lock !== null).length} codes that stay on
          </summary>
          {locked.map((why) => (
            <div key={why}>
              <h4 style={{ margin: "16px 0 4px", fontSize: 13, color: C.textMed, fontWeight: 600 }}>{sentence(why).slice(0, -1)}</h4>
              <ul style={{ ...S.list, columns: 2 }}>
                {on.filter((c) => c.lock === why).map((c) => (
                  <li key={c.name} style={{ ...S.row, breakInside: "avoid" }}>
                    <span style={S.code}>{c.name}</span> <span style={{ color: C.textMed }}>{NAMES.get(c.name)}</span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </details>
      )}
    </div>
  );
}

function Section({ title, text, action, children }: {
  title: string;
  text: string;
  action?: JSX.Element;
  children: JSX.Element[];
}): JSX.Element {
  return (
    <section style={ui.card} aria-label={title}>
      <div style={{ display: "flex", alignItems: "center", gap: 16, marginBottom: 8 }}>
        <div style={{ flex: 1 }}>
          <h3 style={{ margin: 0, fontSize: 14 }}>{title}</h3>
          <div style={{ color: C.textMed, fontSize: 13, marginTop: 2, lineHeight: 1.5 }}>{text}</div>
        </div>
        {action}
      </div>
      <ul style={S.list}>{children}</ul>
    </section>
  );
}

function Code({ code, on, onSet }: { code: TroubleCode; on: boolean; onSet: (on: boolean) => void }): JSX.Element {
  const name = NAMES.get(code.name);
  return (
    <li style={S.row}>
      <button role="switch" aria-checked={on} aria-label={`${code.name} ${name ?? ""}`} onClick={() => onSet(!on)} style={S.switch}>
        <span style={{ ...S.track, background: on ? C.tiffanyDim : C.borderActive }}>
          <span style={{ ...S.knob, transform: `translateX(${on ? 14 : 0}px)` }} />
        </span>
        <span style={{ width: 24, color: on ? C.textMed : C.orangeLight }}>{on ? "On" : "Off"}</span>
        <span style={S.code}>{code.name}</span>
        <span style={{ color: on ? C.text : C.textMed }}>{name}</span>
      </button>
    </li>
  );
}

const S = {
  page: { height: "100%", overflowY: "auto", padding: "24px 32px", fontFamily: FONT_SANS },
  list: { listStyle: "none", margin: 0, padding: 0 },
  row: { fontSize: 13, lineHeight: 1.9 },
  code: { fontFamily: FONT_MONO, fontWeight: 600, color: C.text },
  switch: {
    display: "flex",
    alignItems: "center",
    gap: 12,
    width: "100%",
    padding: "4px 0",
    background: "transparent",
    border: "none",
    color: C.text,
    font: "inherit",
    textAlign: "left",
    cursor: "pointer",
  },
  track: { width: 32, height: 18, borderRadius: 9, padding: 2, flexShrink: 0, transition: "background 120ms" },
  knob: { display: "block", width: 14, height: 14, borderRadius: 7, background: C.text, transition: "transform 120ms" },
} satisfies Record<string, CSSProperties>;
