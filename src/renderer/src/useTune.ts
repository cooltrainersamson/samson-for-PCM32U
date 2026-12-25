// State for the Tune tab. It lives above the tabs so edits survive switching between them.
import { useCallback, useEffect, useState } from "react";
import type { Command, RunEvent } from "@shared/ipc/events";
import { sentence } from "@shared/text";
import {
  NEW_HISTORY,
  NO_EDITS,
  TuneError,
  applyTune,
  commit,
  editRows,
  emissionsOff,
  parseTune,
  redo,
  serializeTune,
  undo,
  type Dump,
  type Edits,
  type History,
} from "@shared/tune/tune";

/** What the engine built. `sa3` is null when the edits reach beyond that sector, and `full` when only the calibration
 *  was read: an image without the ECU's software would kill an ECU. */
export interface FlashImage {
  readonly full: { readonly path: string; readonly file: string; readonly order: Dump["order"] } | null;
  readonly sa3: { readonly path: string; readonly file: string; readonly crc: string } | null;
  readonly changed_cells: number;
  readonly changed_bytes: number;
  readonly comp: Readonly<Record<string, string>>;
}

export interface Notice {
  readonly kind: "error" | "info";
  readonly text: string;
  readonly hint?: string;
}

/** In place of a table: the page about the ECU itself. */
export const NO_TABLE = "";

let lastId = 0;

/** Send one command to the engine and wait for its acknowledgement. */
function callEngine<T>(cmd: Command["cmd"], args: Command["args"], key: string): Promise<T> {
  const id = `tune-${++lastId}`;
  return new Promise((resolve, reject) => {
    let value: unknown;
    let error: Notice = { kind: "error", text: "The tuning engine gave no answer." };
    const stop = window.samson.onEvent((ev: RunEvent) => {
      if (ev.type === "result" && ev.key === key) value = ev.value;
      // The worker runs one command at a time, so the last error before a failed
      // acknowledgement is this command's.
      if (ev.type === "error") {
        error = {
          kind: "error",
          text: sentence(ev.message),
          hint: [ev.why, ev.fix].flatMap((s) => (s ? [sentence(s)] : [])).join(" ") || undefined,
        };
      }
      if (ev.type !== "ack" || ev.id !== id) return;
      stop();
      if (ev.ok && value !== undefined) resolve(value as T);
      else reject(error);
    });
    window.samson.sendCommand({ id, cmd, args }).catch((err: unknown) => {
      stop();
      reject({ kind: "error", text: err instanceof Error ? err.message : String(err) });
    });
  });
}

function asNotice(err: unknown): Notice {
  if (err instanceof TuneError) return { kind: "error", text: err.message };
  if (typeof err === "object" && err !== null && "kind" in err) return err as Notice;
  return { kind: "error", text: err instanceof Error ? err.message : String(err) };
}

export function useTune() {
  const [dump, setDump] = useState<Dump | null>(null);
  const [history, setHistory] = useState<History>(NEW_HISTORY);
  const [saved, setSaved] = useState<Edits>(NO_EDITS);
  const [tunePath, setTunePath] = useState<string | null>(null);
  const [table, setTable] = useState(NO_TABLE);
  const [busy, setBusy] = useState<"opening" | "building" | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [built, setBuilt] = useState<{ image: FlashImage; edits: Edits } | null>(null);
  // Whether the user has said that they answer for switching emissions codes off. Asked again for every dump, and never
  // saved with a tune: whoever opens somebody else's has to say it too.
  const [responsible, setResponsible] = useState(false);

  const edits = history.now;
  const empty = (e: Edits): boolean => Object.keys(e).length === 0;
  const dirty = edits !== saved && !(empty(edits) && empty(saved));

  useEffect(() => {
    if (!dirty) return;
    const guard = (e: BeforeUnloadEvent): void => e.preventDefault();
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [dirty]);

  const edit = useCallback((next: (now: Edits) => Edits) => {
    setNotice(null);
    setHistory((h) => commit(h, next(h.now)));
  }, []);

  /** Open the given file, or ask for one. */
  const openDump = async (given?: string): Promise<void> => {
    if (dirty && !window.confirm("Opening another dump discards your unsaved edits. Continue?")) {
      return;
    }
    const path = given ?? (await window.samson.pickDump());
    if (!path) return;
    setBusy("opening");
    setNotice(null);
    try {
      // A 32 KB calibration backup opens on top of the dump that is open now.
      const opened = await callEngine<Dump>("locate", { path, onto: dump?.path }, "dump");
      setDump(opened);
      setTable(NO_TABLE);
      setHistory(NEW_HISTORY);
      setSaved(NO_EDITS);
      setTunePath(null);
      setBuilt(null);
      setResponsible(false);
    } catch (err) {
      setNotice(asNotice(err));
    } finally {
      setBusy(null);
    }
  };

  const openTune = async (): Promise<void> => {
    try {
      const file = await window.samson.openTune();
      if (!file) return;
      const tune = parseTune(file.text);
      if (!dump) {
        throw new TuneError(
          `This tune was made from ${tune.baselineFile}. Open that dump first, then the tune.`,
        );
      }
      const next = applyTune(dump, tune);
      setHistory((h) => commit(h, next)); // undo brings back what was there before
      setSaved(next);
      setTunePath(file.path);
      const said = [
        tune.baselineSha256 !== dump.sha256 &&
          `This tune was made from another dump (${tune.baselineFile}). Every cell it edits holds the same original value here, so it fits.`,
        !responsible && emissionsOff(dump, next).length > 0 &&
          "This tune switches emissions codes off. Before you can build or flash it, confirm in Codes that you may do that.",
      ].filter(Boolean);
      setNotice(said.length > 0 ? { kind: "info", text: said.join(" ") } : null);
    } catch (err) {
      setNotice(asNotice(err));
    }
  };

  const saveTune = async (): Promise<void> => {
    if (!dump) return;
    try {
      const path = await window.samson.saveTune(
        serializeTune(dump, edits),
        tunePath ?? dump.path.replace(/\.[^./\\]*$/, "") + ".tune",
      );
      if (!path) return;
      setSaved(edits);
      setTunePath(path);
      setNotice(null);
    } catch (err) {
      setNotice(asNotice(err));
    }
  };

  const build = async (): Promise<void> => {
    if (!dump) return;
    setBusy("building");
    setNotice(null);
    try {
      const rows = editRows(dump, edits).map(({ table, row, col, value }) => ({
        table,
        row,
        col,
        value,
      }));
      const image = await callEngine<FlashImage>(
        "build-image",
        { baseline: dump.path, sa3: dump.sa3_path, sha256: dump.sha256, edits: rows, responsible },
        "flash_image",
      );
      setBuilt({ image, edits });
    } catch (err) {
      setNotice(asNotice(err));
    } finally {
      setBusy(null);
    }
  };

  return {
    dump,
    edits,
    dirty,
    tunePath,
    /** Name of the table on screen, or NO_TABLE. Kept here so it is still there after a visit to another tab. */
    table,
    setTable,
    busy,
    notice,
    setNotice,
    /** Only while it still matches the edits on screen. */
    image: built && built.edits === edits ? built.image : null,
    responsible,
    setResponsible,
    /** The tune switches emissions codes off, and nobody has said yet that they answer for it. */
    unanswered: dump !== null && !responsible && emissionsOff(dump, edits).length > 0,
    canUndo: history.past.length > 0,
    canRedo: history.future.length > 0,
    undo: () => setHistory(undo),
    redo: () => setHistory(redo),
    edit,
    openDump,
    openTune,
    saveTune,
    build,
  };
}

export type Tune = ReturnType<typeof useTune>;
