import { app, BrowserWindow, ipcMain, screen, shell, dialog, powerSaveBlocker } from "electron";
import { autoUpdater } from "electron-updater";
import { join, resolve } from "node:path";
import { spawn, spawnSync, type ChildProcessWithoutNullStreams } from "node:child_process";
import { createInterface } from "node:readline";
import { existsSync, rmSync, writeFileSync } from "node:fs";
import { readFile, writeFile, mkdir } from "node:fs/promises";
import { homedir, platform as osPlatform, release, arch } from "node:os";
import type {
  RunEvent,
  Command,
  SessionState,
  PlatformInfo,
  UpdateEvent,
} from "../shared/ipc/events";

// Read version from package.json so the value never drifts from the
// release tag electron-builder publishes.
const TOOL_VERSION = app.getVersion();

// Outbound update-event channel. Renderer subscribes via `samson.onUpdate`.
function emitUpdate(event: UpdateEvent): void {
  mainWindow?.webContents.send("samson:update", event);
}

let latestUpdateUrl: string | null = null;

let mainWindow: BrowserWindow | null = null;

// What the ECU is in the middle of, as the engine last said.
const AT_REST: SessionState = { busy: false, unfinished: false, staged: false };
let ecu = AT_REST;
let writing = false; // the final copy is under way
let awake: number | null = null;

/**
 * What has to outlive this app is a small file each:
 *
 *   unfinished-write  A write was cut off, and the ECU waits for the rest of its calibration as long as it has power. Until
 *                     the engine has seen a whole one.
 *   flashing-on       Samson may use its own flash program. Until somebody turns that off.
 */
type Mark = "unfinished-write" | "flashing-on";
const markFile = (mark: Mark): string =>
  join(app.getPath("userData"), process.env["PCM_TUNER_ENGINE"] ? `${mark}-simulated` : mark);
const isMarked = (mark: Mark): boolean => existsSync(markFile(mark));
function remember(mark: Mark, on: boolean): void {
  try {
    if (on) writeFileSync(markFile(mark), `${new Date().toISOString()}\n`);
    else rmSync(markFile(mark), { force: true });
  } catch {
    // Until Samson is closed it does not depend on it.
  }
}
const allowFlashing = (on: boolean): Command => ({ id: "allow-flashing", cmd: "allow-flashing", args: { on } });

/** The computer must not go to sleep while the ECU depends on it. */
function setEcu(next: SessionState): void {
  ecu = next;
  remember("unfinished-write", next.unfinished);
  const inUse = next.busy || next.unfinished;
  if (inUse && awake === null) awake = powerSaveBlocker.start("prevent-app-suspension");
  if (!inUse && awake !== null) {
    powerSaveBlocker.stop(awake);
    awake = null;
  }
}

/** From source: the first Python that has the cable driver. Anything else can do the offline part. */
function pickPython(): string {
  const wanted = process.env["PCM_TUNER_PYTHON"];
  if (wanted) return wanted;
  const hasDriver = (py: string): boolean =>
    spawnSync(py, ["-c", "import usb, serial"], { timeout: 10_000, windowsHide: true }).status === 0;
  const offline = process.platform === "win32" ? "python" : "python3";
  return ["python3", "/usr/local/bin/python3", "/opt/homebrew/bin/python3", "python"].find(hasDriver) ?? offline;
}

/**
 * PythonBridge — spawns and owns the persistent `pcm_tuner.bridge` worker (the
 * proven Python engine). Commands go in on stdin as JSON lines; the worker
 * streams RunEvent JSON on stdout, which we forward verbatim to the renderer.
 * ONE worker holds the Tech2 handle + booted kernel across ops (backup → stage
 * → drain → readback), which is what keeps the flow battery-reset-free.
 */
class PythonBridge {
  private child: ChildProcessWithoutNullStreams | null = null;
  /** Commands sent but not yet acknowledged by the worker. */
  private readonly pending = new Set<number | string>();

  /** The worker is gone: fail what it never answered so the UI doesn't wait forever. */
  private failPending(): void {
    for (const id of this.pending) {
      this.forward({ type: "ack", id, ok: false, ts: Date.now() });
    }
    this.pending.clear();
  }

  private forward(ev: RunEvent): void {
    if (ev.type === "phase" && ev.phase === "commit") {
      writing = ev.status === "running";
      if (writing) remember("unfinished-write", true); // from here on it may be cut off without a word
    }
    if (ev.type === "result" && ev.key === "session") setEcu(ev.value as SessionState);
    mainWindow?.webContents.send("samson:event", ev);
  }

  private info(payload: string): void {
    this.forward({ type: "wire", direction: "info", payload, ts: Date.now() });
  }

  private ensure(): ChildProcessWithoutNullStreams {
    if (this.child) return this.child;
    // PROD (packaged): spawn the self-contained engine binary shipped as an
    // extraResource (resources/engine/) — no system Python needed.
    // DEV: run `python3 -m pcm_tuner.bridge` in engine/.
    const engineName =
      process.platform === "win32" ? "pcm-tuner-engine.exe" : "pcm-tuner-engine";
    const bundled =
      process.env["PCM_TUNER_ENGINE"] ??
      (app.isPackaged ? join(process.resourcesPath, "engine", engineName) : "");

    const told = { PYTHONUNBUFFERED: "1", SAMSON_UNFINISHED: ecu.unfinished ? "1" : "" };
    let child: ChildProcessWithoutNullStreams;
    if (bundled) {
      child = spawn(bundled, [], {
        env: { ...process.env, ...told },
        windowsHide: true, // or Windows would open a console window for it
      });
    } else {
      const py = pickPython();
      const core =
        process.env["PCM_TUNER_CORE"] ?? resolve(app.getAppPath(), "engine");
      child = spawn(py, ["-m", "pcm_tuner.bridge"], {
        cwd: core,
        windowsHide: true,
        env: {
          ...process.env,
          ...told,
          DYLD_LIBRARY_PATH:
            process.env["DYLD_LIBRARY_PATH"] ?? "/opt/homebrew/opt/libusb/lib",
        },
      });
    }
    createInterface({ input: child.stdout }).on("line", (line: string) => {
      const s = line.trim();
      if (!s) return;
      try {
        const ev = JSON.parse(s) as RunEvent;
        if (ev.type === "ack" && ev.id !== null) this.pending.delete(ev.id);
        this.forward(ev);
      } catch {
        this.info(line); // non-JSON stray -> wire log
      }
    });
    child.stderr.on("data", (d: Buffer) => this.info(String(d).trimEnd()));
    // Writing to a worker that failed to start errors here; "error"/"exit" report it.
    child.stdin.on("error", () => undefined);
    // "close", not "exit": by then every line the worker wrote has been read.
    child.on("close", (code) => {
      this.child = null;
      this.info(`engine worker exited (code ${code ?? "?"})`);
      if (ecu.busy || ecu.unfinished) {
        // It can't tell any more, but the ECU keeps running the flash program on its own.
        const unfinished = ecu.unfinished || writing;
        writing = false;
        this.forward({
          type: "result",
          phase: "connect",
          key: "session",
          value: { busy: false, unfinished, staged: false } satisfies SessionState,
          ts: Date.now(),
        });
      }
      if (this.pending.size > 0) {
        this.forward({
          type: "error",
          phase: null,
          message: "the tuning engine stopped before it finished",
          fix: "try again; the engine restarts by itself",
          ts: Date.now(),
        });
        this.failPending();
      }
    });
    child.on("error", (err) => {
      this.child = null;
      this.forward({
        type: "error",
        phase: null,
        message: `could not start the Python engine: ${err.message}`,
        why: "the pcm_tuner bridge worker failed to spawn",
        fix: "set PCM_TUNER_PYTHON / PCM_TUNER_CORE, or ensure python3 + pcm_tuner are available",
        ts: Date.now(),
      });
      this.failPending();
    });
    this.child = child;
    if (isMarked("flashing-on")) this.send(allowFlashing(true)); // it knows nothing of what an earlier one was told
    return child;
  }

  /** The first start of the shipped engine can take a few seconds; do it before the first click. */
  warmUp(): void {
    this.ensure();
  }

  send(cmd: Command): void {
    if (cmd.id !== undefined) this.pending.add(cmd.id);
    this.ensure().stdin.write(JSON.stringify(cmd) + "\n");
  }

  /** Stop what is running at the next safe point. The engine reads this while it works. */
  abort(): void {
    this.child?.stdin.write(JSON.stringify({ cmd: "abort" } satisfies Command) + "\n");
  }

  /** The engine finishes a write that has started, hands the ECU back and ends by itself. */
  stop(): void {
    this.child?.stdin.end();
    this.child = null;
  }
}

const bridge = new PythonBridge();

function createWindow(): void {
  const screenSize = screen.getPrimaryDisplay().workAreaSize; // the laptop next to a car is often a small one
  mainWindow = new BrowserWindow({
    width: Math.min(1440, screenSize.width),
    height: Math.min(960, screenSize.height),
    minWidth: 1060,
    minHeight: 720,
    backgroundColor: "#0a0c10",
    titleBarStyle: process.platform === "darwin" ? "hiddenInset" : "default",
    show: false,
    webPreferences: {
      preload: join(__dirname, "../preload/index.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
    },
  });

  mainWindow.on("ready-to-show", () => {
    mainWindow?.show();
  });
  mainWindow.on("close", (event) => {
    if (!mainWindow || (!writing && !ecu.busy && !ecu.unfinished)) return;
    const ask = writing
      ? {
          message: "Samson is writing to the ECU.",
          detail: "This takes a few seconds and must not be interrupted.",
          buttons: ["Keep Waiting"],
        }
      : ecu.unfinished
        ? {
            message: "The ECU's calibration is not complete.",
            detail:
              "Finish the write before you turn the key off or disconnect the battery. If you quit now, " +
              "leave both as they are, start Samson again and choose Finish the write.",
            buttons: ["Go Back", "Quit Anyway"],
          }
        : {
            message: "Samson is still connected to the ECU.",
            detail: "Quitting stops what it is doing and hands the ECU back to its own software. Nothing has been written.",
            buttons: ["Go Back", "Stop and Quit"],
          };
    const choice = dialog.showMessageBoxSync(mainWindow, { type: "warning", defaultId: 0, cancelId: 0, ...ask });
    if (choice === 0) event.preventDefault();
    else bridge.stop(); // also when only the window closes: nobody is left to see it through
  });
  mainWindow.on("closed", () => {
    mainWindow = null; // the engine may still have something to say
  });

  // The renderer blocks unload while a tune has unsaved edits; ask before losing them.
  mainWindow.webContents.on("will-prevent-unload", (event) => {
    if (!mainWindow) return;
    const choice = dialog.showMessageBoxSync(mainWindow, {
      type: "warning",
      message: "Discard your unsaved tune edits?",
      detail: "Edits that were not saved to a tune file will be lost.",
      buttons: ["Keep Editing", "Discard Edits"],
      defaultId: 0,
      cancelId: 0,
    });
    if (choice === 1) event.preventDefault(); // let the window close
  });

  mainWindow.webContents.setWindowOpenHandler((details) => {
    void shell.openExternal(details.url);
    return { action: "deny" };
  });

  const devUrl = process.env["ELECTRON_RENDERER_URL"];
  if (devUrl) {
    void mainWindow.loadURL(devUrl);
  } else {
    void mainWindow.loadFile(join(__dirname, "../renderer/index.html"));
  }
}

function getPlatformInfo(): PlatformInfo {
  return {
    os: osPlatform(),
    osVersion: release(),
    arch: arch(),
    toolVersion: TOOL_VERSION,
  };
}

function registerIpc(): void {
  ipcMain.handle("samson:getPlatformInfo", (): PlatformInfo => getPlatformInfo());

  // Send a command to the persistent Python engine worker. Events stream back
  // asynchronously via "samson:event"; a terminal "ack" correlates completion.
  ipcMain.handle("samson:sendCommand", (_evt, cmd: Command): void => {
    bridge.send(cmd);
  });

  ipcMain.handle("samson:allowFlashing", (_evt, on: boolean): void => {
    remember("flashing-on", on);
    bridge.send(allowFlashing(on));
  });

  ipcMain.handle("samson:cancelRun", (): void => {
    bridge.abort();
  });

  ipcMain.handle(
    "samson:saveReport",
    async (
      _evt,
      args: { markdown: string; suggestedFilename: string },
    ): Promise<string | null> => {
      if (!mainWindow) return null;
      const defaultDir = join(homedir(), "Desktop");
      try {
        await mkdir(defaultDir, { recursive: true });
      } catch {
        // best-effort
      }
      const result = await dialog.showSaveDialog(mainWindow, {
        title: "Save diagnostic report",
        defaultPath: join(defaultDir, args.suggestedFilename),
        filters: [{ name: "Markdown", extensions: ["md"] }],
      });
      if (result.canceled || !result.filePath) return null;
      await writeFile(result.filePath, args.markdown, "utf8");
      return result.filePath;
    },
  );

  // Where to save a read; the engine writes the file.
  ipcMain.handle(
    "samson:pickSavePath",
    async (_evt, args: { title: string; name: string }): Promise<string | null> => {
      if (!mainWindow) return null;
      const r = await dialog.showSaveDialog(mainWindow, {
        title: args.title,
        defaultPath: join(homedir(), "Documents", args.name),
        filters: [{ name: "ECU dump", extensions: ["bin"] }],
      });
      return r.canceled || !r.filePath ? null : r.filePath;
    },
  );

  // Pick an ECU dump .bin and return its absolute path (the engine reads it by path).
  ipcMain.handle("samson:pickDump", async (): Promise<string | null> => {
    if (!mainWindow) return null;
    const r = await dialog.showOpenDialog(mainWindow, {
      title: "Open ECU dump",
      filters: [{ name: "ECU dump", extensions: ["bin"] }],
      properties: ["openFile"],
    });
    return r.canceled || !r.filePaths[0] ? null : r.filePaths[0];
  });

  ipcMain.handle(
    "samson:saveTune",
    async (
      _evt,
      args: { text: string; suggestedPath: string },
    ): Promise<string | null> => {
      if (!mainWindow) return null;
      const r = await dialog.showSaveDialog(mainWindow, {
        title: "Save tune",
        defaultPath: args.suggestedPath,
        filters: [{ name: "Samson tune", extensions: ["tune"] }],
      });
      if (r.canceled || !r.filePath) return null;
      await writeFile(r.filePath, args.text, "utf8");
      return r.filePath;
    },
  );

  ipcMain.handle(
    "samson:openTune",
    async (): Promise<{ path: string; text: string } | null> => {
      if (!mainWindow) return null;
      const r = await dialog.showOpenDialog(mainWindow, {
        title: "Open tune",
        filters: [{ name: "Samson tune", extensions: ["tune"] }],
        properties: ["openFile"],
      });
      const path = r.filePaths[0];
      if (r.canceled || !path) return null;
      return { path, text: await readFile(path, "utf8") };
    },
  );

  ipcMain.handle("samson:getVersion", (): string => TOOL_VERSION);

  // ── Auto-update IPC ────────────────────────────────────────────────
  // On Linux/Windows: download the update and quitAndInstall on user click.
  // On macOS: Gatekeeper blocks silent installs of unsigned apps, so we
  // open the GitHub release page externally and the user re-downloads.
  ipcMain.handle("samson:installUpdate", (): void => {
    if (process.platform === "darwin") {
      if (latestUpdateUrl) void shell.openExternal(latestUpdateUrl);
    } else {
      autoUpdater.quitAndInstall();
    }
  });

  ipcMain.handle("samson:checkForUpdates", async (): Promise<void> => {
    try {
      await autoUpdater.checkForUpdates();
    } catch (err) {
      emitUpdate({
        type: "error",
        message: err instanceof Error ? err.message : String(err),
      });
    }
  });
}

function configureAutoUpdater(): void {
  // macOS auto-install requires a notarized signed binary, which this
  // open-source project doesn't have. Fall back to notify-only on Mac:
  // we surface "available" with a release URL, user re-downloads.
  const isMac = process.platform === "darwin";
  autoUpdater.autoDownload = !isMac;
  autoUpdater.autoInstallOnAppQuit = !isMac;
  autoUpdater.allowPrerelease = TOOL_VERSION.includes("-"); // alpha/beta builds opt in to prereleases

  autoUpdater.on("checking-for-update", () => emitUpdate({ type: "checking" }));

  autoUpdater.on("update-not-available", (info) => {
    const v =
      info && typeof info === "object" && "version" in info
        ? String((info as { version: unknown }).version)
        : TOOL_VERSION;
    emitUpdate({ type: "current", currentVersion: v });
  });

  autoUpdater.on("update-available", (info) => {
    const version =
      info && typeof info === "object" && "version" in info
        ? String((info as { version: unknown }).version)
        : "(unknown)";
    const releaseUrl = `https://github.com/cooltrainersamson/samson-for-PCM32U/releases/tag/v${version}`;
    latestUpdateUrl = releaseUrl;
    emitUpdate({
      type: "available",
      version,
      releaseUrl,
      canAutoInstall: !isMac,
    });
  });

  autoUpdater.on("download-progress", (progress) => {
    const percent =
      progress && typeof progress === "object" && "percent" in progress
        ? Number((progress as { percent: number }).percent)
        : 0;
    emitUpdate({ type: "downloading", percent });
  });

  autoUpdater.on("update-downloaded", (info) => {
    const version =
      info && typeof info === "object" && "version" in info
        ? String((info as { version: unknown }).version)
        : "(unknown)";
    emitUpdate({ type: "ready", version });
  });

  autoUpdater.on("error", (err) => {
    emitUpdate({
      type: "error",
      message: err instanceof Error ? err.message : String(err),
    });
  });

  // Only a copy from an installer knows where its updates are. One from source or `npm run pack`
  // doesn't, and shouldn't get any: an update would take the flash program out of the latter.
  if (app.isPackaged && existsSync(join(process.resourcesPath, "app-update.yml"))) {
    // Defer 3s so the renderer finishes mounting and can receive the
    // events. Failure here is non-fatal — the app still works offline.
    setTimeout(() => {
      autoUpdater.checkForUpdates().catch((err: unknown) => {
        emitUpdate({
          type: "error",
          message: err instanceof Error ? err.message : String(err),
        });
      });
    }, 3000);
  }
}

app.whenReady().then(() => {
  if (isMarked("unfinished-write")) setEcu({ ...AT_REST, unfinished: true });
  registerIpc();
  createWindow();
  if (app.isPackaged) bridge.warmUp();
  configureAutoUpdater();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

// Not "before-quit": unsaved tune edits can still cancel the quit at that point.
app.on("will-quit", () => {
  bridge.stop();
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});
