// Trouble codes of the open dump. Switching one off is an edit of the tune like any other.
import type { CSSProperties, JSX } from "react";
import { DTC_DB } from "@shared/pcm32u/dtcs";
import { codeIsOn, switchCodes, switchControl, type EmissionControl, type TroubleCode } from "@shared/tune/tune";
import { sentence } from "@shared/text";
import { ui } from "../components/live";
import { C, FONT_MONO, FONT_SANS } from "../tokens";
import type { Tune } from "../useTune";

const NAMES = new Map(DTC_DB.map((d) => [d.code, d.desc]));

const CONTROLS: readonly { id: EmissionControl; title: string; text: string }[] = [
  {
    id: "rear_o2",
    title: "Rear oxygen sensors",
    text: "The ones behind the catalysts. “Switch all off” also stops the ECU from correcting the mixture by them (in Tune: “Rear oxygen sensors: used from”). Isuzu’s own calibrations for outside the US have both.",
  },
  { id: "catalyst", title: "Catalysts", text: "Isuzu’s own calibrations for outside the US have these off." },
  {
    id: "evap",
    title: "Fuel vapor and fuel level",
    text: "The charcoal canister, its valves and the leak test. Isuzu’s own calibrations for outside the US have most of these off.",
  },
  {
    id: "egr",
    title: "Exhaust gas recirculation (EGR)",
    text: "Only if the valve is gone. With these off, the ECU keeps using a valve that sticks or leaks.",
  },
];

export function CodesTab({ tune, onOpenDump }: { tune: Tune; onOpenDump: () => void }): JSX.Element {
  const { dump, edits } = tune;
  if (!dump) {
    return (
      <div style={{ ...S.page, textAlign: "center", paddingTop: 120 }}>
        <h2 style={ui.h2}>Open a dump to see its trouble codes</h2>
        <p style={{ ...ui.lead, margin: "8px auto 18px" }}>
          The list comes out of the ECU itself, so it needs a read of it: all of it, or its calibration.
        </p>
        <button style={ui.primary} onClick={onOpenDump}>Open dump…</button>
      </div>
    );
  }
  const on = dump.codes.filter((c) => c.on);
  const swap = on.filter((c) => c.manual_swap);
  const others = on.filter((c) => c.lock === null && !c.manual_swap && c.emissions === null);
  const emissions = CONTROLS.map((control) => ({ ...control, codes: on.filter((c) => c.emissions === control.id) })).filter((c) => c.codes.length > 0);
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
      {emissions.length > 0 && (
        <section style={ui.card} aria-label="Emissions">
          <h3 style={{ margin: 0, fontSize: 14 }}>Emissions</h3>
          <div role="note" style={{ ...S.warning, borderColor: tune.unanswered ? C.red : C.orangeLight }}>
            <strong style={{ color: C.orangeLight }}>Check the law first.</strong> In many countries, the US among them,
            these may not be switched off in a car that is used on public roads, and a car can fail its inspection over
            them. Samson does not know the rules where you live. Finding out what applies to your car is your own
            responsibility, and so is everything that comes of switching them off.
            <label style={{ display: "flex", gap: 10, marginTop: 10, cursor: "pointer", color: C.text }}>
              <input type="checkbox" checked={tune.responsible} onChange={(e) => tune.setResponsible(e.target.checked)} />
              I know the rules that apply to my car, and I take responsibility for this.
            </label>
          </div>
          {emissions.map(({ id, title, text, codes }) => {
            const allOff = codes.every((c) => !codeIsOn(c, edits));
            return (
              <Group
                key={id}
                title={title}
                text={text}
                action={
                  <button
                    style={ui.secondary}
                    disabled={!allOff && !tune.responsible}
                    onClick={() => tune.edit((now) => switchControl(dump, now, id, allOff))}
                  >
                    {allOff ? "Switch all back on" : "Switch all off"}
                  </button>
                }
              >
                {codes.map((c) => {
                  const isOn = codeIsOn(c, edits);
                  return <Code key={c.name} code={c} on={isOn} disabled={isOn && !tune.responsible} onSet={(v) => set([c], v)} />;
                })}
              </Group>
            );
          })}
        </section>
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

interface Part {
  readonly title: string;
  readonly text: string;
  readonly action?: JSX.Element;
  readonly children: JSX.Element[];
}

function Section(part: Part): JSX.Element {
  return (
    <section style={ui.card} aria-label={part.title}>
      <Head {...part} level="h3" />
      <ul style={S.list}>{part.children}</ul>
    </section>
  );
}

/** One of several in a section. */
function Group(part: Part): JSX.Element {
  return (
    <div role="group" aria-label={part.title} style={{ borderTop: `1px solid ${C.border}`, paddingTop: 14, marginTop: 14 }}>
      <Head {...part} level="h4" />
      <ul style={S.list}>{part.children}</ul>
    </div>
  );
}

function Head({ title, text, action, level: H }: Part & { level: "h3" | "h4" }): JSX.Element {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 16, marginBottom: 8 }}>
      <div style={{ flex: 1 }}>
        <H style={{ margin: 0, fontSize: H === "h3" ? 14 : 13 }}>{title}</H>
        <div style={{ color: C.textMed, fontSize: 13, marginTop: 2, lineHeight: 1.5 }}>{text}</div>
      </div>
      {action}
    </div>
  );
}

function Code({ code, on, disabled = false, onSet }: {
  code: TroubleCode;
  on: boolean;
  disabled?: boolean;
  onSet: (on: boolean) => void;
}): JSX.Element {
  const name = NAMES.get(code.name);
  return (
    <li style={S.row}>
      <button
        role="switch"
        aria-checked={on}
        aria-label={`${code.name} ${name ?? ""}`}
        disabled={disabled}
        onClick={() => onSet(!on)}
        style={{ ...S.switch, ...(disabled ? { cursor: "default", opacity: 0.55 } : {}) }}
      >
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
  warning: { border: "1px solid", borderRadius: 6, padding: "10px 14px", margin: "8px 0 0", fontSize: 13, lineHeight: 1.6, color: C.textMed },
  track: { width: 32, height: 18, borderRadius: 9, padding: 2, flexShrink: 0, transition: "background 120ms" },
  knob: { display: "block", width: 14, height: 14, borderRadius: 7, background: C.text, transition: "transform 120ms" },
} satisfies Record<string, CSSProperties>;
