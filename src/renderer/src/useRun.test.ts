import { describe, expect, it } from "vitest";
import type { RunEvent } from "@shared/ipc/events";
import { reasonAgainst, reducer, type RunState } from "./useRun";

const start = (cmd: "probe-cable" | "identify" | "flash-stage" | "flash-commit" | "disconnect") => ({ kind: "start", cmd }) as const;
const result = (key: string, value: unknown) =>
  ({ kind: "event", ev: { type: "result", phase: "connect", key, value, ts: 0 } satisfies RunEvent }) as const;
const run = (...actions: Parameters<typeof reducer>[1][]): RunState =>
  actions.reduce(reducer, reducer({ results: {} } as RunState, { kind: "start", cmd: "ping" }));

describe("run state", () => {
  it("remembers what the engine can do from one command to the next", () => {
    const engine = { flash_program_problem: { message: "no", why: "because", fix: "do" } };
    expect(run(result("engine", engine), start("identify")).results.engine).toEqual(engine);
  });

  it("remembers which cable was tested, until one is tested again", () => {
    const cable = { tier: "VPW_1X", battery: 12.6, cable: "ELM327 v1.5", cant_read: { message: "too short" }, cant_write: { message: "too slow" } };
    const engine = { flash_program_problem: { message: "no program" } };
    const tested = run(result("engine", engine), start("probe-cable"), result("cable_capability", cable), start("identify"));
    expect(reasonAgainst("cant_read", tested.results)?.message).toBe("too short");
    expect(reasonAgainst("cant_write", tested.results)?.message).toBe("too slow");
    const again = reducer(tested, start("probe-cable"));
    expect(again.results.cable_capability).toBeUndefined();
    expect(reasonAgainst("cant_write", again.results)?.message).toBe("no program");
    expect(reasonAgainst("cant_write", {})).toBeNull();
  });

  it("does not go by an old test of the cable once flashing was turned on", () => {
    const off = { message: "off", turn_on: true };
    const cable = { tier: "VPW_4X", battery: 12.6, cable: "TOPDON X3", cant_read: off, cant_write: off };
    const tested = run(result("engine", { flash_program_problem: off, own_program: false }), start("probe-cable"), result("cable_capability", cable));
    expect(reasonAgainst("cant_write", tested.results)?.turn_on).toBe(true);
    const on = reducer(tested, result("engine", { flash_program_problem: null, own_program: true }));
    expect([reasonAgainst("cant_read", on.results), reasonAgainst("cant_write", on.results)]).toEqual([null, null]);
    // The engine says at once what that cable can do now, and an adapter still can't flash.
    const slow = reducer(on, result("cable_capability", { ...cable, cant_read: null, cant_write: { message: "too slow" } }));
    expect([reasonAgainst("cant_read", slow.results), reasonAgainst("cant_write", slow.results)?.message]).toEqual([null, "too slow"]);
  });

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

  it("still has the report of a preparation after it was cancelled", () => {
    const ready = run(start("flash-stage"), {
      kind: "event",
      ev: { type: "done", success: true, reportMarkdown: "# r", suggestedFilename: "r.md", userSummary: null, ts: 0 },
    });
    const left = reducer(ready, start("disconnect"));
    expect([left.reportMarkdown, left.suggestedFilename]).toEqual(["# r", "r.md"]);
    expect(reducer(left, start("identify")).reportMarkdown).toBeNull();
  });

  it("starts every run with a clean slate of problems", () => {
    const failed = run(start("identify"), { kind: "event", ev: { type: "error", phase: null, message: "x", ts: 0 } });
    expect(failed.errors).toHaveLength(1);
    expect(reducer(failed, start("identify")).errors).toEqual([]);
  });
});
