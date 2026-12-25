// Reading the ECU: who it is, all of it, or just the calibration. Nothing here writes to it.
import type { JSX, ReactNode } from "react";
import type { PhaseId } from "@shared/ipc/events";
import { Battery, CantReachEcu, Facts, LiveLayout, LiveSteps, Problems, ui } from "../components/live";
import { C, FONT_MONO } from "../tokens";
import { reasonAgainst, type Run } from "../useRun";

type Read = "identify" | "dump" | "backup";
const START: readonly PhaseId[] = ["connect", "unlock", "init", "identify"];
/** Without the flash program the ECU's own software is asked. Nothing is unlocked or loaded for that. */
const JUST_ASK: readonly PhaseId[] = ["connect", "identify"];

export function IdentifyTab({ run, onOpen, canOpenBackup }: {
  run: Run;
  /** Open a file that was just read in the Tune tab. */
  onOpen: (path: string) => void;
  canOpenBackup: boolean;
}): JSX.Element {
  const { active, command, results } = run.state;
  const mine = command === "identify" || command === "dump" || command === "backup";
  const { ecu, dump_saved: dump, backup_saved: backup } = results;
  const unable = reasonAgainst("cant_read", results) !== null;
  const slow = !unable && results.cable_capability?.tier === "VPW_1X";

  const read = async (what: Read): Promise<void> => {
    if (what === "identify") return void (await run.runCommand({ cmd: what }));
    const name = `${ecu?.ecu_id ?? "ecu"}-${new Date().toLocaleDateString("sv")}${what === "backup" ? ".sa3" : ""}.bin`;
    const path = await window.samson.pickSavePath(what === "dump" ? "Save the full read" : "Save the calibration backup", name);
    if (path) await run.runCommand({ cmd: what, args: { path } });
  };
  const choice = (what: Read, title: string, label: string, primary: boolean, text: ReactNode): JSX.Element => (
    <div style={{ ...ui.card, display: "flex", alignItems: "center", gap: 16 }}>
      <div style={{ flex: 1 }}>
        <div style={{ fontWeight: 700, fontSize: 14 }}>{title}</div>
        <div style={{ fontSize: 13, color: C.textMed, marginTop: 2, lineHeight: 1.5 }}>{text}</div>
      </div>
      <button
        style={primary ? ui.primary : ui.secondary}
        disabled={active || (unable && what !== "identify")}
        onClick={() => void read(what)}
      >
        {label}
      </button>
    </div>
  );

  return (
    <LiveLayout run={run}>
      <h2 style={ui.h2}>Read the ECU</h2>
      <p style={ui.lead}>
        Key on, engine off. Reading changes nothing in the ECU, but the engine can’t start until it is done.
      </p>
      {active && mine ? (
        <>
          <LiveSteps state={run.state} phases={command === "identify" ? (unable ? JUST_ASK : START) : [...START, command]} />
          <button style={ui.secondary} onClick={() => void run.cancel()}>Stop</button>
        </>
      ) : (
        <>
          <CantReachEcu what="cant_read" results={results} />
          {mine && <Problems state={run.state} />}
          {dump && (
            <Saved file={dump.file} ok={dump.checksum_ok} action={<button style={ui.primary} onClick={() => onOpen(dump.path)}>Open it in Tune</button>}>
              This is your way back if anything goes wrong. Keep a copy somewhere else too.
            </Saved>
          )}
          {backup && (
            <Saved
              file={backup.file}
              ok={backup.checksum_ok}
              action={canOpenBackup && <button style={ui.secondary} onClick={() => onOpen(backup.path)}>Open it on top of the dump</button>}
            >
              {canOpenBackup ? "" : "To look at it in Tune, open the full dump of this ECU first."}
            </Saved>
          )}
          {ecu && (
            <div style={ui.card}>
              <Facts
                rows={[
                  [ecu.told ? "Calibration" : "ECU", <strong>{ecu.name}</strong>],
                  ecu.vehicle !== null && ["Made for", ecu.vehicle],
                  ecu.serial !== null && ["Serial", ecu.serial],
                  ecu.vin !== null && ["VIN", ecu.vin],
                  ["Battery", <Battery volts={ecu.battery} />],
                ]}
              />
              {ecu.told && (
                <p style={{ margin: "12px 0 0", fontSize: 13, color: C.textMed, lineHeight: 1.6 }}>
                  This is what the ECU says about itself. The four letters on its label can be different from its
                  calibration’s.
                </p>
              )}
            </div>
          )}
          {choice("dump", "Read the whole ECU", "Read ECU…", !dump && !unable, `All 1,024 KB, about ${slow ? "18 minutes over this adapter" : "6 minutes"}. Samson needs one good full read of an ECU before it will flash it.`)}
          {choice("backup", "Back up the calibration", "Back up…", false, `The 32 KB that a tune changes, in ${slow ? "about two minutes" : "under a minute"}.`)}
          {choice("identify", "Identify", "Identify", unable, "Which ECU this is and which calibration it runs.")}
        </>
      )}
    </LiveLayout>
  );
}

function Saved({ file, ok, action, children }: { file: string; ok: boolean; action: ReactNode; children: ReactNode }): JSX.Element {
  return (
    <div role="status" style={{ ...ui.card, borderColor: ok ? C.green : C.yellow, display: "flex", alignItems: "center", gap: 16 }}>
      <div style={{ flex: 1, fontSize: 13, lineHeight: 1.6 }}>
        <div>
          <strong>Saved</strong> <span style={{ fontFamily: FONT_MONO, userSelect: "text" }}>{file}</span>
        </div>
        <div style={{ color: C.textMed }}>
          {ok ? "It passes the ECU’s own checksum. " : "It does not pass the ECU’s own checksum, so don’t build on it. "}
          {children}
        </div>
      </div>
      {action}
    </div>
  );
}
