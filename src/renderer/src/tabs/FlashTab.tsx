// Writing a tune to the ECU, in two steps. Preparing backs up the ECU's calibration and puts the
// new one in a spare part of its flash, where the ECU verifies it; nothing it runs on changes.
// Only the second step does, and only after the user has read what it will do.
import { useState, type JSX, type ReactNode } from "react";
import type { Staged } from "@shared/ipc/events";
import { plural } from "@shared/text";
import { describeEdits, editRows, type Edits } from "@shared/tune/tune";
import { Battery, CantReachEcu, Facts, LiveLayout, LiveSteps, LOW_BATTERY, Problems, ui } from "../components/live";
import { C, FONT_MONO } from "../tokens";
import { reasonAgainst, type Run } from "../useRun";
import type { Tune } from "../useTune";

export function FlashTab({ run, tune, prepared, onPrepare, onCodes }: {
  run: Run;
  tune: Tune;
  /** Go to the Codes tab. */
  onCodes: () => void;
  /** The edits that were prepared, to notice when the tune has changed since. */
  prepared: Edits | null;
  onPrepare: (edits: Edits) => void;
}): JSX.Element {
  const { active, command, results } = run.state;
  const { session, staged, flashed } = results;
  const onTrial = results.engine?.own_program ?? false;
  const { dump, edits } = tune;

  const prepare = async (image?: string): Promise<void> => {
    if (!dump) return;
    onPrepare(edits);
    await run.runCommand({
      cmd: "flash-stage",
      args: {
        path: dump.path,
        sa3_path: dump.sa3_path,
        sha256: dump.sha256,
        ...(image ? { image } : { edits: editRows(dump, edits), responsible: tune.responsible }),
      },
    });
  };
  const pick = async (then: (path: string) => Promise<unknown>): Promise<void> => {
    const path = await window.samson.pickDump();
    if (path) await then(path);
  };

  let view: JSX.Element;
  if (active && (command === "flash-commit" || command === "recover")) {
    view = (
      <>
        <h2 style={ui.h2}>Writing to the ECU</h2>
        <p style={{ ...ui.lead, color: C.orangeLight }}>Don’t touch the key, the cable or this computer.</p>
        <LiveSteps state={run.state} phases={command === "recover" ? ["connect", "identify", "stage", "commit", "verify"] : ["commit", "verify"]} />
      </>
    );
  } else if (session?.unfinished) {
    view = (
      <>
        <h2 style={{ ...ui.h2, color: C.red }}>The ECU’s calibration is not complete</h2>
        <p style={{ ...ui.lead, color: C.text }}>
          It can’t start on it, but it is still running Samson’s flash program, so this can be put right as long as it
          keeps power.
        </p>
        <ol style={{ margin: "0 0 18px", paddingLeft: 20, fontSize: 14, lineHeight: 1.9 }}>
          <li>Leave the key on and the battery connected.</li>
          <li>Check both ends of the cable. You can unplug it and plug it back in.</li>
          <li>Choose <strong>Finish the write</strong>.</li>
        </ol>
        <div style={{ display: "flex", gap: 10, marginBottom: 18 }}>
          <button style={ui.primary} disabled={active} onClick={() => void run.runCommand({ cmd: "recover" })}>Finish the write</button>
          <button
            style={ui.secondary}
            disabled={active}
            title="Only if finishing says the copy in the ECU can't be used"
            onClick={() => void pick((image) => run.runCommand({ cmd: "recover", args: { image } }))}
          >
            Use a backup file…
          </button>
        </div>
        {command === "recover" && <Problems state={run.state} />}
      </>
    );
  } else if (session?.staged && staged && !active) {
    view = (
      <Review
        staged={staged}
        outdated={staged.restoring === null && prepared !== edits}
        what={staged.restoring ? `Put back ${staged.restoring}` : dump ? describeEdits(dump, prepared ?? edits) : "Your tune"}
        onTrial={onTrial}
        problems={<Problems state={run.state} />}
        onWrite={() => void run.runCommand({ cmd: "flash-commit", args: { crc: staged.crc } })}
        onCancel={() => void run.runCommand({ cmd: "disconnect" })}
      />
    );
  } else if (flashed && !active) {
    view = (
      <>
        <h2 style={{ ...ui.h2, color: C.green }}>The new calibration is in the ECU</h2>
        <p style={{ ...ui.lead, color: C.text }}>
          {flashed.restarted
            ? "The ECU verified it, restarted and answers normally. Turn the key off, wait ten seconds, then start the engine."
            : "The ECU verified it, but has not answered since it restarted. Turn the key off, wait ten seconds, turn it on and choose Identify in the Read tab."}
        </p>
        <div style={ui.card}>
          <Facts
            rows={[
              ["ECU", flashed.name],
              flashed.crc !== null && ["CRC", <code style={{ fontFamily: FONT_MONO }}>{flashed.crc}</code>],
              staged !== undefined && ["What it had before", <File name={staged.backup} />],
              staged !== undefined && ["What it has now", <File name={staged.file} />],
              staged !== undefined && ["Both are in", staged.folder],
            ]}
          />
        </div>
        <p style={ui.lead}>To go back, choose “Put a calibration back” here and pick the file it had before.</p>
        <button style={ui.secondary} onClick={run.dismiss}>Done</button>
      </>
    );
  } else if (active && command === "flash-stage") {
    view = (
      <>
        <h2 style={ui.h2}>Preparing</h2>
        <p style={ui.lead}>Nothing the ECU runs on is changed yet. You can stop at any time.</p>
        <LiveSteps state={run.state} phases={["connect", "unlock", "init", "identify", "backup", "stage"]} />
        <button style={ui.secondary} onClick={() => void run.cancel()}>Stop</button>
      </>
    );
  } else {
    const changes = dump ? describeEdits(dump, edits) : "";
    const blocked = !dump || dump.only_calibration || dump.build_blocker !== null || reasonAgainst("cant_write", results) !== null;
    view = (
      <>
        <h2 style={ui.h2}>Write to the ECU</h2>
        <p style={ui.lead}>
          The ECU gets every table and code as Samson shows it. First Samson backs up the calibration in the ECU and
          copies the new one to a spare part of its flash, where the ECU checks it. The calibration it runs on stays as
          it is until you confirm the second step.
        </p>
        <CantReachEcu what="cant_write" state={run.state} />
        {onTrial && (
          <div role="note" style={{ ...ui.card, borderColor: C.orangeLight, display: "flex", alignItems: "center", gap: 16 }}>
            <div style={{ flex: 1, fontSize: 13, lineHeight: 1.6, color: C.textMed }}>
              <strong style={{ color: C.orangeLight }}>Flashing is on.</strong> It uses Samson’s own flash program, which no
              real ECU has run yet. Try it on a spare one first.
            </div>
            <button style={ui.secondary} disabled={active} onClick={() => void window.samson.allowFlashing(false)}>Turn off</button>
          </div>
        )}
        {command === "flash-stage" && <Problems state={run.state} />}
        {!dump && (
          <div style={ui.card}>
            <div style={{ fontWeight: 700, fontSize: 14 }}>Open the full dump of this ECU first</div>
            <p style={{ ...ui.lead, margin: "4px 0 14px" }}>
              It tells Samson where everything is, and it is your way back. If you don’t have one, read the ECU.
            </p>
            <button style={ui.primary} disabled={active || tune.busy !== null} onClick={() => void tune.openDump()}>Open dump…</button>
          </div>
        )}
        {dump && (
          <div style={ui.card}>
            <Facts rows={[["Dump", dump.file], ["Your tune", changes || "No edits yet"]]} />
            {dump.build_blocker && <p style={{ margin: "12px 0 0", fontSize: 13, color: C.orangeLight }}>{dump.build_blocker}</p>}
            {dump.only_calibration && (
              <p style={{ margin: "12px 0 0", fontSize: 13, color: C.orangeLight, lineHeight: 1.6 }}>
                This file has only the calibration of the ECU. That is enough to tune it and to build the file for another
                tool, but before Samson flashes an ECU it needs a full read of it. Your tune fits there too: save it, open
                the full read, then open the tune.
              </p>
            )}
            {tune.unanswered && (
              <div role="alert" style={{ display: "flex", alignItems: "center", gap: 16, marginTop: 12, fontSize: 13, color: C.orangeLight, lineHeight: 1.6 }}>
                <span style={{ flex: 1 }}>This tune switches emissions codes off. First confirm in Codes that you may do that.</span>
                <button style={ui.secondary} onClick={onCodes}>Open Codes</button>
              </div>
            )}
          </div>
        )}
        <div style={{ display: "flex", gap: 10 }}>
          <button style={ui.primary} disabled={active || blocked || changes === "" || tune.unanswered} onClick={() => void prepare()}>Prepare the flash</button>
          <button style={ui.secondary} disabled={active || blocked} onClick={() => void pick(prepare)}>Put a calibration back…</button>
        </div>
      </>
    );
  }
  return <LiveLayout run={run}>{view}</LiveLayout>;
}

function Review({ staged, outdated, what, onTrial, problems, onWrite, onCancel }: {
  staged: Staged;
  outdated: boolean;
  what: string;
  /** With a flash program that has not written to a real ECU yet. */
  onTrial: boolean;
  problems: ReactNode;
  onWrite: () => void;
  onCancel: () => void;
}): JSX.Element {
  const [ready, setReady] = useState<readonly boolean[]>([false, false, false]);
  const checks = [
    "The key is on, the engine is off, and nobody will touch either.",
    staged.battery !== null && staged.battery < LOW_BATTERY
      ? "The battery is low. A charger is connected and running."
      : "The battery is in good shape, or a charger is connected.",
    "This computer is plugged in and the cable can’t come loose.",
  ];
  return (
    <>
      <h2 style={ui.h2}>Ready to write</h2>
      <p style={ui.lead}>
        The new calibration is in the spare part of the ECU’s flash and the ECU has verified it. Writing it takes a few
        seconds. If the ECU loses power during those seconds, it needs a bench programmer.
      </p>
      {onTrial && (
        <p style={{ ...ui.lead, color: C.orangeLight }}>
          Samson’s own flash program has not written to a real ECU yet. Go on only if you could bring this one back with a
          bench programmer.
        </p>
      )}
      <div style={ui.card}>
        <Facts
          rows={[
            ["ECU", <strong>{staged.name}</strong>],
            ["Change", what],
            staged.emissions_off.length > 0 && ["Emissions codes off", staged.emissions_off.join(", ")],
            ["Bytes that change", staged.changed_bytes.toLocaleString("en-US")],
            ["Backup of what it has now", <File name={staged.backup} />],
            ["Battery", <Battery volts={staged.battery} />],
            ["CRC", <code style={{ fontFamily: FONT_MONO }}>{staged.crc}</code>],
          ]}
        />
        {staged.reset_cells > 0 && (
          <p style={{ margin: "12px 0 0", fontSize: 13, color: C.orangeLight, lineHeight: 1.6 }}>
            {plural(staged.reset_cells, "value")} you did not edit {staged.reset_cells === 1 ? "is" : "are"} different in the
            ECU, in {staged.reset_in.join(", ")}. They go back to what Samson shows.
          </p>
        )}
        {staged.kept_bytes > 0 && (
          <p style={{ margin: "12px 0 0", fontSize: 13, color: C.textMed, lineHeight: 1.6 }}>
            The ECU was flashed after your dump was read. {plural(staged.kept_bytes, "byte")} that Samson does not show stay as
            they are in the ECU.
          </p>
        )}
      </div>
      {problems}
      {outdated ? (
        <p role="alert" style={{ ...ui.lead, color: C.orangeLight }}>
          You have changed the tune since this was prepared. Cancel and prepare it again.
        </p>
      ) : (
        <div style={{ ...ui.card, fontSize: 14 }}>
          {checks.map((text, i) => (
            <label key={i} style={{ display: "flex", gap: 10, padding: "5px 0", cursor: "pointer", lineHeight: 1.5 }}>
              <input
                type="checkbox"
                checked={ready[i] ?? false}
                onChange={(e) => setReady(ready.map((v, j) => (j === i ? e.target.checked : v)))}
              />
              {text}
            </label>
          ))}
        </div>
      )}
      <div style={{ display: "flex", gap: 10 }}>
        <button style={ui.caution} disabled={outdated || !ready.every(Boolean)} onClick={onWrite}>Write to the ECU</button>
        <button style={ui.secondary} onClick={onCancel}>Cancel</button>
      </div>
    </>
  );
}

function File({ name }: { name: string }): JSX.Element {
  return <span style={{ fontFamily: FONT_MONO, fontSize: 12, overflowWrap: "anywhere" }}>{name}</span>;
}
