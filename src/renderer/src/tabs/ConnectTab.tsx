// Which cable is there, whether the ECU answers over it, and what Samson can do with it.
import type { JSX } from "react";
import type { Reason, SerialPort } from "@shared/ipc/events";
import { Battery, Facts, LiveLayout, LiveSteps, Obstacle, Problems, ui } from "../components/live";
import { C, FONT_MONO } from "../tokens";
import type { Run } from "../useRun";

export function ConnectTab({ run, onContinue }: { run: Run; onContinue: () => void }): JSX.Element {
  const { active, command, results, succeeded } = run.state;
  const mine = command === "probe-cable";
  const cap = mine && !active && succeeded ? results.cable_capability : undefined;
  const yes = (ok: boolean): JSX.Element => <span style={{ color: ok ? C.green : C.yellow }}>{ok ? "Yes" : "No"}</span>;
  const test = (port?: string): void => void run.runCommand({ cmd: "probe-cable", args: port ? { port } : {} });
  // If neither works it can be for the same reason.
  const reasons = [cap?.cant_read, cap?.cant_write].filter((r, i, all): r is Reason => !!r && all.findIndex((x) => x?.message === r.message) === i);
  return (
    <LiveLayout run={run}>
      <h2 style={ui.h2}>Connect to the ECU</h2>
      <p style={ui.lead}>
        Plug the cable into this computer and into the car’s OBD-II port, then turn the key on. Leave the engine off. A
        TOPDON X3 can do everything. Over an OBDLink or an ELM327 adapter Samson can identify the ECU and read at least
        its calibration, which is enough to tune it. It never flashes over them: they don’t have the high bus speed.
      </p>
      <div style={ui.card}>
        <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
          <div style={{ flex: 1 }}>
            <div style={{ fontWeight: 700, fontSize: 14 }}>Test the cable</div>
            <div style={{ fontSize: 13, color: C.textMed, marginTop: 2, lineHeight: 1.5 }}>
              Checks that the ECU answers, and what Samson can do over this cable. It changes nothing.
            </div>
          </div>
          <button style={ui.primary} disabled={active} onClick={() => test()}>
            {active && mine ? "Testing…" : "Test cable"}
          </button>
        </div>
      </div>
      {mine && active && <LiveSteps state={run.state} phases={["connect", "unlock"]} />}
      {mine && <Problems state={run.state} />}
      {mine && !active && results.ports && results.ports.length > 0 && <Ports ports={results.ports} onChoose={test} />}
      {cap && (
        <div style={ui.card} role="status">
          <Facts
            rows={[
              ["Cable", <strong>{cap.cable}</strong>],
              ["ECU answers", yes(cap.tier !== "NONE")],
              ["High speed", yes(cap.tier === "VPW_4X")],
              ["Battery", <Battery volts={cap.battery} />],
              ["Can read an ECU", cap.cant_read ? <span style={{ color: C.yellow }}>Only its calibration, slowly</span> : yes(true)],
              ["Can flash an ECU", yes(!cap.cant_write)],
            ]}
          />
          {cap.tier === "NONE" && (
            <p style={{ margin: "12px 0 0", fontSize: 13, color: C.textMed, lineHeight: 1.6 }}>
              Check that the key is on and that the cable sits firmly in the OBD-II port.
              {cap.cable.startsWith("ELM") && " Some copies of the ELM327 also say they can do this bus, J1850 VPW, and can’t."}
            </p>
          )}
          {reasons.map((reason) => (
            <div key={reason.message} style={{ marginTop: 12 }}><Obstacle reason={reason} busy={active} /></div>
          ))}
        </div>
      )}
      {cap && cap.tier !== "NONE" && (
        <button style={ui.primary} onClick={onContinue}>Continue to Read</button>
      )}
    </LiveLayout>
  );
}

/** No cable was found, but an adapter on one of these would not have been recognized. */
function Ports({ ports, onChoose }: { ports: readonly SerialPort[]; onChoose: (port: string) => void }): JSX.Element {
  return (
    <div style={ui.card}>
      <div style={{ fontWeight: 700, fontSize: 14 }}>Is your adapter one of these?</div>
      <p style={{ ...ui.lead, margin: "2px 0 12px", lineHeight: 1.5 }}>
        Samson can’t tell what is on these ports. Choose one only if it is your OBD adapter: something else, such as a 3D
        printer, may restart when Samson talks to it.
      </p>
      <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", gap: 8 }}>
        {ports.map(({ port, name }) => (
          <button key={port} style={ui.secondary} onClick={() => onChoose(port)}>
            {name && name !== "n/a" && <>{name} </>}
            <span style={{ fontFamily: FONT_MONO, color: C.textMed }}>{port}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
