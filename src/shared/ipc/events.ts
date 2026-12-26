// Event protocol streamed from the main-process orchestrator to the
// renderer. The goal is that the UI can render a live, step-by-step
// narration of exactly what the tool is doing on the wire — every AT
// command, every KWP request, every parsed frame, every decision.
//
// Designed for UX, not for machines: messages include human-readable
// copy that goes directly into the step log. `why` and `fix` fields
// mirror the TransportError / KwpNegativeError shape so failures
// always carry the explanatory context.

export type PhaseId =
  | "connect"
  | "init"
  | "ping"
  | "unlock"
  | "broadcast"
  | "dtc"
  | "dump"
  | "report"
  // tuner phases (Python engine, converted from the read-only diagnostic set)
  | "identify"
  | "backup"
  | "locate"
  | "edit"
  | "stage"
  | "commit"
  | "verify";

export const PHASE_LABELS: Record<PhaseId, string> = {
  connect: "Connecting",
  init: "Loading the flash program",
  ping: "Pinging ECU",
  unlock: "Unlocking",
  broadcast: "Reading broadcast code",
  dtc: "Scanning DTCs",
  dump: "Reading the ECU",
  report: "Generating report",
  identify: "Identifying",
  backup: "Backing up the calibration",
  locate: "Locating calibration tables",
  edit: "Building tuned image",
  stage: "Copying to the spare sector",
  commit: "Writing the calibration",
  verify: "Checking the ECU",
};

export type RunEvent =
  /** A phase started, progressed, or resolved. */
  | {
      type: "phase";
      phase: PhaseId;
      status: "running" | "ok" | "warn" | "error" | "skipped";
      message: string;
      detail?: string;
      ts: number;
    }
  /** Byte-accurate progress inside a phase (for scan/dump progress bars). */
  | {
      type: "progress";
      phase: PhaseId;
      done: number;
      total: number;
      label?: string;
      ts: number;
    }
  /** Free-form narration — one-line user-facing commentary on what's happening. */
  | {
      type: "narrate";
      phase: PhaseId;
      message: string;
      ts: number;
    }
  /** Low-level wire log entry (TX, RX, or adapter info line). */
  | {
      type: "wire";
      direction: "tx" | "rx" | "info";
      payload: string;
      ts: number;
    }
  /** A warning surfaced anywhere in the flow. */
  | {
      type: "warning";
      phase: PhaseId | null;
      message: string;
      ts: number;
    }
  /** A fatal error with full WHY/FIX context. */
  | {
      type: "error";
      phase: PhaseId | null;
      message: string;
      why?: string;
      fix?: string;
      ts: number;
    }
  /** A structured datum produced by a phase — the orchestrator's outputs. */
  | {
      type: "result";
      phase: PhaseId;
      key: string;
      value: unknown;
      ts: number;
    }
  /** A run with the ECU has ended, successfully or not, and this is its report. The `ack` follows. */
  | {
      type: "done";
      success: boolean;
      reportMarkdown: string;
      suggestedFilename: string;
      userSummary: import("../report/summary").UserSummary | null;
      ts: number;
    }
  /** A command has finished. */
  | {
      type: "ack";
      id: number | string | null;
      ok: boolean;
      ts: number;
    };

/**
 * A command sent TO the persistent Python engine worker (stdin, JSON-lines).
 * The worker replies with a stream of RunEvents and a terminal `ack`.
 */
export interface Command {
  readonly id?: number | string;
  readonly cmd:
    | "ping"
    | "allow-flashing"
    | "probe-cable"
    | "identify"
    | "dump"
    | "read-calibration"
    | "backup"
    | "locate"
    | "build-image"
    | "flash-stage"
    | "flash-commit"
    | "recover"
    | "readback"
    | "disconnect"
    | "abort";
  readonly args?: Record<string, unknown>;
}

/** Why something can't be done, and what to do about it. */
export interface Reason {
  readonly message: string;
  readonly why?: string | null;
  readonly fix?: string | null;
  /** Turning flashing on is all it takes. */
  readonly turn_on?: boolean;
}

/** Result "engine", the answer to "ping" and "allow-flashing". */
export interface EngineInfo {
  /** Why this copy of Samson can only identify an ECU and read its calibration, or null if it can do everything. */
  readonly flash_program_problem: Reason | null;
  /** Somebody turned flashing on: Samson uses its own flash program, which no real ECU has run yet. */
  readonly own_program: boolean;
}

/** Result "cable_capability": what the cable that was tested last can do. */
export interface Capability {
  /** The ECU answers at high speed, only at the normal speed, or not at all. */
  readonly tier: "VPW_4X" | "VPW_1X" | "NONE";
  readonly battery: number | null;
  /** What it calls itself, such as "TOPDON X3" or "ELM327 v1.5". */
  readonly cable: string;
  /** Why this copy of Samson can't read a whole ECU over it, or null if it can. The same for flashing. The calibration
   *  alone can be read over any cable, slowly. */
  readonly cant_read: Reason | null;
  readonly cant_write: Reason | null;
}

/** Result "ports", when no cable was found: where an adapter could be. */
export interface SerialPort {
  readonly port: string;
  readonly name: string;
  /** Samson tried it already. */
  readonly likely: boolean;
}

/** Result "session": whether the cable is in use, and what the ECU is waiting for. */
export interface SessionState {
  readonly busy: boolean;
  /** Its calibration is incomplete. It must keep power and must not restart until that is fixed. */
  readonly unfinished: boolean;
  /** A new calibration is in the spare sector, verified, waiting to be written. */
  readonly staged: boolean;
}

/** Result "ecu". */
export interface EcuInfo {
  readonly name: string;
  readonly ecu_id: string | null;
  readonly cal_text: string | null;
  /** What its calibration was made for, such as "2001 Isuzu Rodeo, automatic". */
  readonly vehicle: string | null;
  readonly serial: string | null;
  readonly vin: string | null;
  readonly battery: number | null;
  /** The ECU's own software told all this. It does not tell the 4 letters on the ECU's label. */
  readonly told: boolean;
  /** What it was identified over, such as "TOPDON X3". */
  readonly cable: string;
}

/** Result "staged": what is ready to be written. */
export interface Staged {
  readonly crc: string;
  readonly changed_bytes: number;
  /** The file being put back, or null for a tune. */
  readonly restoring: string | null;
  readonly name: string;
  readonly battery: number | null;
  readonly folder: string;
  readonly backup: string;
  readonly file: string;
  /** Bytes in the ECU that are not in the dump and that Samson doesn't show. They stay. */
  readonly kept_bytes: number;
  /** Cells nobody edited that differ in the ECU. They go back to what the Tune tab shows. */
  readonly reset_cells: number;
  readonly reset_in: readonly string[];
  /** The emissions codes that the tune switches off. */
  readonly emissions_off: readonly string[];
}

/** Result "flashed". */
export interface Flashed {
  readonly crc: string | null;
  readonly restarted: boolean;
  readonly name: string;
}

/** Results "dump_saved" and "backup_saved". */
export interface SavedFile {
  readonly path: string;
  readonly file: string;
  readonly checksum_ok: boolean;
  readonly name: string;
  /** It is a read of the calibration only. */
  readonly only_calibration?: boolean;
}

export interface RunOptions {
  readonly portPath: string;
  readonly baudRate: number;
  readonly targetHeader?: string;
  /** If true, run Mode 0x23 broadcast scan after unlock. */
  readonly scanBroadcast?: boolean;
  /** If true, run Mode 0x23 DTC table scan after unlock. */
  readonly scanDtc?: boolean;
  /** If true, read the DTC descriptor table at 0x67358 as part of the scan. */
  readonly includeDescriptorTable?: boolean;
  /** If true, dump the full flash window. VERY slow. UI must confirm. */
  readonly fullFlashDump?: boolean;
  readonly flashDumpStart?: number;
  readonly flashDumpEnd?: number;
}

export interface PortInfo {
  readonly path: string;
  readonly manufacturer?: string;
  readonly friendlyName?: string;
  readonly vendorId?: string;
  readonly productId?: string;
  readonly serialNumber?: string;
}

export interface PlatformInfo {
  readonly os: string;
  readonly osVersion: string;
  readonly arch: string;
  readonly toolVersion: string;
}

/**
 * Auto-update lifecycle events.
 *
 * Linux/Windows: full flow (checking → available → downloading → ready).
 * macOS: capped at "available" — Gatekeeper blocks unsigned auto-installs,
 * so we only notify and link to the GitHub release page. The
 * `canAutoInstall` flag on the `available` event tells the UI whether to
 * offer "restart and install" or "open download page".
 */
export type UpdateEvent =
  | { type: "checking" }
  | { type: "current"; currentVersion: string }
  | {
      type: "available";
      version: string;
      releaseUrl: string;
      canAutoInstall: boolean;
    }
  | { type: "downloading"; percent: number }
  | { type: "ready"; version: string }
  | { type: "error"; message: string };
