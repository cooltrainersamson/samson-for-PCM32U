import { describe, expect, it } from "vitest";
import type { RunEvent } from "@shared/ipc/events";
import { reducer, type RunState } from "./useRun";

const start = (cmd: "identify" | "flash-stage" | "flash-commit") => ({ kind: "start", cmd }) as const;
const result = (key: string, value: unknown) =>
  ({ kind: "event", ev: { type: "result", phase: "connect", key, value, ts: 0 } satisfies RunEvent }) as const;
const run = (...actions: Parameters<typeof reducer>[1][]): RunState =>
  actions.reduce(reducer, reducer({ results: {} } as RunState, { kind: "start", cmd: "ping" }));

describe("run state", () => {
  it("ends when the engine says so, not when a report arrives", () => {
    const running = run(start("identify"), {
      kind: "event",
      ev: { type: "done", success: true, reportMarkdown: "# r", suggestedFilename: "r.md", userSummary: null, ts: 0 },
    });
    expect([running.active, running.reportMarkdown]).toEqual([true, "# r"]);
    const ended = reducer(running, { kind: "finished", ok: false });
    expect([ended.active, ended.succeeded, ended.command]).toEqual([false, false, "identify"]);
  });

  it("carries what is staged into the commit, and drops it once it is gone", () => {
    const staged = { crc: "0x1" };
    const ready = run(start("flash-stage"), result("staged", staged), result("session", { busy: true, unfinished: false, staged: true }));
    const writing = reducer(ready, start("flash-commit"));
    expect(writing.results.staged).toEqual(staged);
    const left = reducer(reducer(writing, result("session", { busy: false, unfinished: false, staged: false })), start("identify"));
    expect(left.results.staged).toBeUndefined();
    expect(left.results.session?.staged).toBe(false);
  });

  it("forgets a finished flash once it has been seen", () => {
    const seen = reducer(run(start("flash-commit"), result("flashed", { crc: "0x1" })), { kind: "dismiss" });
    expect([seen.results.flashed, seen.results.staged]).toEqual([undefined, undefined]);
  });

  it("starts every run with a clean slate of problems", () => {
    const failed = run(start("identify"), { kind: "event", ev: { type: "error", phase: null, message: "x", ts: 0 } });
    expect(failed.errors).toHaveLength(1);
    expect(reducer(failed, start("identify")).errors).toEqual([]);
  });
});
