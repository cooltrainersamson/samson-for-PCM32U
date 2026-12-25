import type { JSX } from "react";
import { Battery, Facts, LiveLayout, LiveSteps, Problems, ui } from "../components/live";
import { C } from "../tokens";
import type { Run } from "../useRun";

export function ConnectTab({ run, onContinue }: { run: Run; onContinue: () => void }): JSX.Element {
  const { active, command, results, succeeded } = run.state;
  const mine = command === "probe-cable";
  const cap = mine && !active && succeeded ? results.cable_capability : undefined;
  const yes = (ok: boolean): JSX.Element => <span style={{ color: ok ? C.green : C.yellow }}>{ok ? "Yes" : "No"}</span>;
  return (
    <LiveLayout run={run}>
      <h2 style={ui.h2}>Connect to the ECU</h2>
      <p style={ui.lead}>
        Plug the TOPDON X3 into this computer and into the car’s OBD-II port, then turn the key on. Leave the engine
        off. The X3 is the only cable Samson can use so far.
      </p>
      <div style={ui.card}>
        <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
          <div style={{ flex: 1 }}>
            <div style={{ fontWeight: 700, fontSize: 14 }}>Test the cable</div>
            <div style={{ fontSize: 13, color: C.textMed, marginTop: 2, lineHeight: 1.5 }}>
              Checks that the ECU answers, and that it does so at the high speed reading and flashing need. It changes
              nothing.
            </div>
          </div>
          <button style={ui.primary} disabled={active} onClick={() => void run.runCommand({ cmd: "probe-cable" })}>
            {active && mine ? "Testing…" : "Test cable"}
          </button>
        </div>
      </div>
      {mine && active && <LiveSteps state={run.state} phases={["connect", "unlock"]} />}
      {mine && <Problems state={run.state} />}
      {cap && (
        <div style={ui.card} role="status">
          <Facts
            rows={[
              ["Cable found", yes(true)],
              ["ECU answers", yes(cap.tier !== "NONE")],
              ["High speed", yes(cap.tier === "VPW_4X")],
              ["Battery", <Battery volts={cap.battery} />],
            ]}
          />
          {cap.tier === "NONE" && (
            <p style={{ margin: "12px 0 0", fontSize: 13, color: C.textMed, lineHeight: 1.6 }}>
              Check that the key is on and that the cable sits firmly in the OBD-II port.
            </p>
          )}
        </div>
      )}
      {cap?.tier === "VPW_4X" && (
        <button style={ui.primary} onClick={onContinue}>Continue to Read</button>
      )}
    </LiveLayout>
  );
}
