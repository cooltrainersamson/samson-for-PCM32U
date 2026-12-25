// State of what is being done with the ECU: one command at a time, with its phases, wire
// traffic, problems and results. The events come from the engine through the main process.
import { useCallback, useEffect, useMemo, useReducer, useRef } from "react";
import type {
  Command,
  EcuInfo,
  Flashed,
  PhaseId,
  RunEvent,
  SavedFile,
  SessionState,
  Staged,
} from "@shared/ipc/events";
import type { UserSummary } from "@shared/report/summary";

export type PhaseStatus =
  | "idle"
  | "running"
  | "ok"
  | "warn"
  | "error"
  | "skipped";

export interface PhaseState {
  readonly status: PhaseStatus;
  readonly message: string;
  readonly detail?: string;
  readonly progress?: { done: number; total: number; label?: string };
  readonly narration: readonly string[];
}

export interface WireEntry {
  readonly direction: "tx" | "rx" | "info";
  readonly payload: string;
  readonly ts: number;
}

export interface Capability {
  readonly tier: "VPW_4X" | "VPW_1X" | "NONE";
  readonly battery: number | null;
}

/** What the engine reported, by key. */
export interface Results {
  readonly session?: SessionState;
  readonly ecu?: EcuInfo;
  readonly cable_capability?: Capability;
  readonly dump_saved?: SavedFile;
  readonly backup_saved?: SavedFile;
  readonly staged?: Staged;
  readonly flashed?: Flashed;
  readonly readback?: { readonly same: boolean; readonly file: string };
}

export interface RunState {
  readonly active: boolean;
  /** What is running, or ran last. */
  readonly command: Command["cmd"] | null;
  /** How the last run ended; null while one is running. */
  readonly succeeded: boolean | null;
  readonly phases: Record<PhaseId, PhaseState>;
  readonly wire: readonly WireEntry[];
  readonly warnings: readonly string[];
  readonly errors: readonly { message: string; why?: string; fix?: string }[];
  readonly results: Results;
  readonly reportMarkdown: string | null;
  readonly suggestedFilename: string | null;
  readonly userSummary: UserSummary | null;
}

// MUST list every PhaseId — initialState() seeds the phase map from this, and the
// reducer indexes state.phases[ev.phase] on every phase/narrate event.
export const PHASE_ORDER: PhaseId[] = [
  "connect",
  "unlock",
  "init",
  "ping",
  "identify",
  "broadcast",
  "backup",
  "locate",
  "dtc",
  "dump",
  "edit",
  "stage",
  "commit",
  "verify",
  "report",
];

function initialState(): RunState {
  const idle: PhaseState = { status: "idle", message: "", narration: [] };
  return {
    active: false,
    command: null,
    succeeded: null,
    phases: Object.fromEntries(PHASE_ORDER.map((p) => [p, idle])) as Record<PhaseId, PhaseState>,
    wire: [],
    warnings: [],
    errors: [],
    results: {},
    reportMarkdown: null,
    suggestedFilename: null,
    userSummary: null,
  };
}

type Action =
  | { kind: "start"; cmd: Command["cmd"] }
  | { kind: "event"; ev: RunEvent }
  | { kind: "finished"; ok: boolean }
  | { kind: "dismiss" };

export function reducer(state: RunState, action: Action): RunState {
  switch (action.kind) {
    case "start": {
      const { session, ecu, cable_capability, staged } = state.results;
      return {
        ...initialState(),
        active: true,
        command: action.cmd,
        // What stays true from one command to the next. The rest belongs to the run that made it.
        results: { session, ecu, cable_capability, ...(session?.staged ? { staged } : {}) },
      };
    }
    case "finished":
      return { ...state, active: false, succeeded: action.ok };
    case "dismiss":
      return { ...state, results: { ...state.results, flashed: undefined, staged: undefined } };
    case "event": {
      const ev = action.ev;
      const phase = (id: PhaseId, change: Partial<PhaseState>): RunState => ({
        ...state,
        phases: { ...state.phases, [id]: { ...state.phases[id], ...change } },
      });
      switch (ev.type) {
        case "phase":
          return phase(ev.phase, { status: ev.status, message: ev.message, detail: ev.detail });
        case "progress":
          return phase(ev.phase, { progress: { done: ev.done, total: ev.total, label: ev.label } });
        case "narrate":
          return phase(ev.phase, {
            narration: [...state.phases[ev.phase].narration, ev.message].slice(-40),
          });
        case "wire":
          return {
            ...state,
            wire: [
              ...state.wire,
              { direction: ev.direction, payload: ev.payload, ts: ev.ts },
            ].slice(-500),
          };
        case "warning":
          return { ...state, warnings: [...state.warnings, ev.message] };
        case "error":
          return {
            ...state,
            errors: [...state.errors, { message: ev.message, why: ev.why, fix: ev.fix }],
          };
        case "result":
          return { ...state, results: { ...state.results, [ev.key]: ev.value } };
        case "done":
          return {
            ...state,
            reportMarkdown: ev.reportMarkdown,
            suggestedFilename: ev.suggestedFilename,
            userSummary: ev.userSummary,
          };
      }
      return state;
    }
  }
}

let lastId = 0;

export function useRun() {
  const [state, dispatch] = useReducer(reducer, undefined, initialState);
  const waiting = useRef<{ id: string; done: (ok: boolean) => void } | null>(null);

  useEffect(
    () =>
      window.samson.onEvent((ev) => {
        if (ev.type === "ack") {
          if (ev.id !== waiting.current?.id) return;
          const { done } = waiting.current;
          waiting.current = null;
          dispatch({ kind: "finished", ok: ev.ok });
          done(ev.ok);
          return;
        }
        // The Tune tab reports its own: opening a dump ("locate") and building files ("edit").
        if ("phase" in ev && (ev.phase === "locate" || ev.phase === "edit")) return;
        dispatch({ kind: "event", ev });
      }),
    [],
  );

  /** Run a command to its end. Only one runs at a time; a second one is not started. */
  const runCommand = useCallback(async (cmd: Command): Promise<boolean> => {
    if (waiting.current) return false;
    const id = `run-${++lastId}`;
    const ended = new Promise<boolean>((done) => (waiting.current = { id, done }));
    dispatch({ kind: "start", cmd: cmd.cmd });
    window.samson.sendCommand({ ...cmd, id }).catch((err: unknown) => {
      const failed = waiting.current;
      waiting.current = null;
      dispatch({
        kind: "event",
        ev: {
          type: "error",
          phase: null,
          message: err instanceof Error ? err.message : String(err),
          ts: Date.now(),
        },
      });
      dispatch({ kind: "finished", ok: false });
      failed?.done(false);
    });
    return ended;
  }, []);

  const cancel = useCallback(() => window.samson.cancelRun(), []);
  /** The user has seen how the flash went. */
  const dismiss = useCallback(() => dispatch({ kind: "dismiss" }), []);

  const currentPhase = useMemo(
    () => PHASE_ORDER.find((p) => state.phases[p].status === "running") ?? null,
    [state],
  );

  return { state, runCommand, cancel, dismiss, currentPhase };
}

export type Run = ReturnType<typeof useRun>;
