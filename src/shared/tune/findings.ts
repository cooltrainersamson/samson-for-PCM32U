// What an opened dump turned out to be: whether the read is good, what was found in it, and what
// that allows. The screen in the Tune tab shows this first.
import { plural, sentence } from "../text";
import type { Dump, TuneTable } from "./tune";

export interface Check {
  /** "look" means it works, but there is something to know. */
  readonly state: "good" | "look" | "bad";
  readonly title: string;
  readonly text: string;
}

export function checks(dump: Dump): readonly Check[] {
  const { damage, tables, missing, codes, only_calibration } = dump;
  const all = tables.length + missing.length;
  const free = codes.filter((c) => c.on && c.lock === null).length;
  return [
    damage
      ? { state: "bad", title: sentence(damage.message).slice(0, -1), text: `${sentence(damage.why)} ${sentence(damage.fix)}` }
      : only_calibration
        ? { state: "good", title: "Good read of the calibration", text: "It is complete and passes its own checksum. The ECU’s software is not in it." }
        : { state: "good", title: "Good read", text: "It is complete and passes the ECU’s own checksum." },
    missing.length === 0
      ? {
          state: "good",
          title: `All ${all} tables found`,
          text: only_calibration
            ? "Samson knows this software version from full reads, and where it keeps them."
            : "Samson recognized the code in this ECU that uses each of them and read the address from it.",
        }
      : tables.length > 0
        ? { state: "look", title: `${tables.length} of ${all} tables found`, text: "The others could not be proven in this ECU, so Samson does not show them." }
        : {
            state: "bad",
            title: `None of the ${all} tables found`,
            text: only_calibration
              ? "Where they are depends on the ECU’s software, which is not in this read, and Samson has not seen this version yet."
              : damage ? "What is left of this read is not enough." : "This ECU works in another way than the ones Samson knows.",
          },
    codes.length > 0
      ? { state: "good", title: `${plural(codes.length, "trouble code")} found`, text: `The Codes tab can switch ${free} of them off.` }
      : { state: "look", title: "Trouble codes not found", text: "The ECU’s own list of them could not be verified, so Samson does not show it." },
    dump.build_blocker !== null
      ? {
          state: "bad",
          title: "Not ready to tune",
          text: damage ? "You can look around, but Samson only builds and flashes on a good read." : dump.build_blocker,
        }
      : only_calibration
        ? { state: "good", title: "Ready to tune", text: "Samson can correct its checksum and build the file for another tool to write. To flash it with Samson, a full read of the ECU is needed." }
        : { state: "good", title: "Ready to tune", text: "Samson can correct this ECU’s checksum, so a tune can be built and flashed." },
    ...(dump.known === false && !only_calibration
      ? [{
          state: "look",
          title: "New software version",
          text: `Samson has not seen ${dump.software} before. What it shows is proven in this ECU’s own code, but compare a few values with what you expect before you flash.`,
        } as const]
      : []),
  ];
}

/** Which transmission the calibration is set up for now, and whether that was changed. */
export function transmission(dump: Dump): string | null {
  if (dump.manual === null) return null;
  const now = dump.manual ? "Manual transmission" : "Automatic transmission";
  const before = dump.manual ? "automatic" : "manual";
  return dump.vehicle?.endsWith(before) ? `${now}. It was made for ${before === "manual" ? "a manual" : "an automatic"}, so this was changed` : now;
}

export function tableSize(t: TuneTable): string {
  return t.rows > 1 && t.cols > 1 ? `${t.rows} × ${t.cols}` : plural(t.rows * t.cols, "value");
}
