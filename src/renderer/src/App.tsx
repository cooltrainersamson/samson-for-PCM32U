import { useEffect, useState, type JSX } from "react";
import { PHASE_LABELS, type PhaseId } from "@shared/ipc/events";
import { plural } from "@shared/text";
import type { Edits } from "@shared/tune/tune";
import { ui } from "./components/live";
import { C, FONT_SANS } from "./tokens";
import { CodesTab } from "./tabs/CodesTab";
import { ConnectTab } from "./tabs/ConnectTab";
import { FlashTab } from "./tabs/FlashTab";
import { IdentifyTab } from "./tabs/IdentifyTab";
import { ReportTab } from "./tabs/ReportTab";
import { TuneTab } from "./tabs/TuneTab";
import { UpdateBanner } from "./components/UpdateBanner";
import { useRun } from "./useRun";
import { useTune } from "./useTune";
import { useUpdates } from "./useUpdates";

type TabId = "connect" | "identify" | "tune" | "codes" | "flash" | "report";

const TABS: { id: TabId; label: string; hint: string }[] = [
  { id: "connect", label: "Connect", hint: "Test the cable" },
  { id: "identify", label: "Read", hint: "Identify and back up" },
  { id: "tune", label: "Tune", hint: "Edit calibration tables" },
  { id: "codes", label: "Codes", hint: "Switch trouble codes" },
  { id: "flash", label: "Flash", hint: "Write to the ECU" },
  { id: "report", label: "Report", hint: "Review and save" },
];

export function App(): JSX.Element {
  const [tab, setTab] = useState<TabId>("connect");
  const [version, setVersion] = useState<string>("");
  const [prepared, setPrepared] = useState<Edits | null>(null);
  const run = useRun();
  const tune = useTune();
  const updates = useUpdates();
  const unfinished = run.state.results.session?.unfinished ?? false;

  useEffect(() => {
    void window.samson.getVersion().then(setVersion);
  }, []);

  const openInTune = (path?: string): void => {
    setTab("tune");
    void tune.openDump(path);
  };

  return (
    <div
      style={{
        height: "100vh",
        display: "flex",
        flexDirection: "column",
        background: C.bg,
        color: C.text,
        fontFamily: FONT_SANS,
      }}
    >
      <TitleBar version={version} run={run.state} />
      <UpdateBanner state={updates.state} onInstall={updates.install} />
      {unfinished && tab !== "flash" && (
        <div role="alert" style={{ display: "flex", alignItems: "center", gap: 16, padding: "10px 24px", background: C.red, color: "#1a0005", fontSize: 14 }}>
          <span style={{ flex: 1 }}>
            <strong>The ECU’s calibration is not complete.</strong> Leave the key on and the battery connected.
          </span>
          <button style={{ ...ui.primary, background: "#1a0005", color: C.text }} onClick={() => setTab("flash")}>Finish it</button>
        </div>
      )}
      <TabStrip tabs={TABS} current={tab} onChange={setTab} />
      <div style={{ flex: 1, overflow: "hidden" }}>
        {tab === "connect" && <ConnectTab run={run} onContinue={() => setTab("identify")} />}
        {tab === "identify" && <IdentifyTab run={run} onOpen={openInTune} canOpenBackup={tune.dump !== null} />}
        {tab === "tune" && <TuneTab tune={tune} cableBusy={run.state.active} />}
        {tab === "codes" && <CodesTab tune={tune} onOpenDump={() => openInTune()} />}
        {tab === "flash" && <FlashTab run={run} tune={tune} prepared={prepared} onPrepare={setPrepared} onCodes={() => setTab("codes")} />}
        {tab === "report" && <ReportTab run={run} />}
      </div>
      <StatusBar run={run.state} currentPhase={run.currentPhase} />
    </div>
  );
}

function TitleBar({
  version,
  run,
}: {
  version: string;
  run: ReturnType<typeof useRun>["state"];
}): JSX.Element {
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        padding: "14px 24px 14px 80px",
        borderBottom: `1px solid ${C.border}`,
        background: C.surface,
        WebkitAppRegion: "drag",
      } as React.CSSProperties}
    >
      <span style={{ fontSize: 18, fontWeight: 700, letterSpacing: "-0.01em" }}>
        <span style={{ color: C.tiffany }}>⬡</span>{" "}
        Samson for PCM32U
      </span>
      <span style={{ color: C.textDim, marginLeft: 10, fontSize: 12 }}>
        v{version || "0.0.1"}
      </span>
      <span style={{ flex: 1 }} />
      {run.active && (
        <span style={{ color: C.tiffany, fontSize: 12 }}>● working with the ECU…</span>
      )}
    </div>
  );
}

function TabStrip({
  tabs,
  current,
  onChange,
}: {
  tabs: { id: TabId; label: string; hint: string }[];
  current: TabId;
  onChange: (id: TabId) => void;
}): JSX.Element {
  return (
    <div
      style={{
        display: "flex",
        borderBottom: `1px solid ${C.border}`,
        background: C.surface,
      }}
    >
      {tabs.map((t) => {
        const active = t.id === current;
        return (
          <button
            key={t.id}
            onClick={() => onChange(t.id)}
            style={{
              background: active ? C.surfaceHi : "transparent",
              border: "none",
              borderBottom: active
                ? `2px solid ${C.tiffany}`
                : "2px solid transparent",
              color: active ? C.text : C.textMed,
              padding: "14px 20px",
              cursor: "pointer",
              fontFamily: FONT_SANS,
              fontSize: 14,
              fontWeight: 600,
              transition: "all 120ms",
            }}
          >
            {t.label}
            <span
              style={{
                display: "block",
                fontSize: 11,
                fontWeight: 400,
                color: C.textDim,
                marginTop: 2,
              }}
            >
              {t.hint}
            </span>
          </button>
        );
      })}
    </div>
  );
}

function StatusBar({
  run,
  currentPhase,
}: {
  run: ReturnType<typeof useRun>["state"];
  currentPhase: PhaseId | null;
}): JSX.Element {
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        padding: "8px 24px",
        borderTop: `1px solid ${C.border}`,
        background: C.surface,
        fontSize: 11,
        color: C.textDim,
      }}
    >
      <span>
        {run.active
          ? `Running: ${currentPhase ? PHASE_LABELS[currentPhase] : "…"}`
          : run.succeeded === true
            ? "Idle · last run succeeded"
            : run.succeeded === false
              ? "Idle · last run did not finish (its report is in the Report tab)"
              : "Idle"}
      </span>
      <span style={{ flex: 1 }} />
      <span>
        {plural(run.wire.length, "wire event")} · {plural(run.warnings.length, "warning")} ·{" "}
        {plural(run.errors.length, "error")}
      </span>
    </div>
  );
}
