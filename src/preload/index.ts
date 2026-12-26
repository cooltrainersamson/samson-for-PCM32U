import { contextBridge, ipcRenderer } from "electron";
import type {
  RunEvent,
  Command,
  PlatformInfo,
  UpdateEvent,
} from "../shared/ipc/events";

export interface SamsonApi {
  getPlatformInfo(): Promise<PlatformInfo>;
  getVersion(): Promise<string>;
  /** Open a file dialog for an ECU dump .bin; returns its absolute path or null. */
  pickDump(): Promise<string | null>;
  /** Save dialog for a read of the ECU; returns the chosen path or null. */
  pickSavePath(title: string, name: string): Promise<string | null>;
  /** Save dialog for a tune file; returns the chosen path or null. */
  saveTune(text: string, suggestedPath: string): Promise<string | null>;
  /** Open dialog for a tune file; returns its path and text or null. */
  openTune(): Promise<{ path: string; text: string } | null>;
  /** Send a command to the persistent Python engine worker. */
  sendCommand(cmd: Command): Promise<void>;
  /** Turn flashing on or off, until somebody changes it again. The engine then says anew what it can do. */
  allowFlashing(on: boolean): Promise<void>;
  cancelRun(): Promise<void>;
  saveReport(markdown: string, suggestedFilename: string): Promise<string | null>;
  onEvent(callback: (event: RunEvent) => void): () => void;
  onUpdate(callback: (event: UpdateEvent) => void): () => void;
  installUpdate(): Promise<void>;
  checkForUpdates(): Promise<void>;
}

const api: SamsonApi = {
  getPlatformInfo: () => ipcRenderer.invoke("samson:getPlatformInfo"),
  getVersion: () => ipcRenderer.invoke("samson:getVersion"),
  pickDump: () => ipcRenderer.invoke("samson:pickDump"),
  pickSavePath: (title, name) => ipcRenderer.invoke("samson:pickSavePath", { title, name }),
  saveTune: (text, suggestedPath) =>
    ipcRenderer.invoke("samson:saveTune", { text, suggestedPath }),
  openTune: () => ipcRenderer.invoke("samson:openTune"),
  sendCommand: (cmd) => ipcRenderer.invoke("samson:sendCommand", cmd),
  allowFlashing: (on) => ipcRenderer.invoke("samson:allowFlashing", on),
  cancelRun: () => ipcRenderer.invoke("samson:cancelRun"),
  saveReport: (markdown, suggestedFilename) =>
    ipcRenderer.invoke("samson:saveReport", { markdown, suggestedFilename }),
  onEvent: (callback) => {
    const listener = (_evt: unknown, payload: RunEvent): void => callback(payload);
    ipcRenderer.on("samson:event", listener);
    return () => ipcRenderer.removeListener("samson:event", listener);
  },
  onUpdate: (callback) => {
    const listener = (_evt: unknown, payload: UpdateEvent): void => callback(payload);
    ipcRenderer.on("samson:update", listener);
    return () => ipcRenderer.removeListener("samson:update", listener);
  },
  installUpdate: () => ipcRenderer.invoke("samson:installUpdate"),
  checkForUpdates: () => ipcRenderer.invoke("samson:checkForUpdates"),
};

contextBridge.exposeInMainWorld("samson", api);

declare global {
  interface Window {
    samson: SamsonApi;
  }
}
