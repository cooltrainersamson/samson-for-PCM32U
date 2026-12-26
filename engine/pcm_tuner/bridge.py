#!/usr/bin/env python3
"""pcm_tuner.bridge — the engine the Samson app runs: commands in, events out, one JSON per line.

  stdin   {"id": <n>, "cmd": "<name>", "args": {...}}
  stdout  events shaped like samson's src/shared/ipc/events.ts:
            phase | progress | narrate | wire | warning | error | result
          then `done` with a report (live commands only), then {"type":"ack","id":<n>,"ok":<bool>}.
  stderr  free-form logs, never part of the protocol.

One worker lives as long as the app, because a flash spans two commands: `flash-stage` leaves its
session with the ECU open, so that `flash-commit` can finish on the same running kernel.

Commands run one at a time. `abort` is the exception: it is read while another command runs, and
stops it at the next safe point. The final copy of a flash has no such point.

If the app goes away, a read or a staging copy is stopped and the ECU is handed back to its own
software; a write that has started is finished first.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import queue
import signal
import sys
import threading
import time
import traceback

from . import image
from .image import SA3, SA3_SIZE, Problem

# ---- events ---------------------------------------------------------------------------------


class Emitter:
    """Writes events to stdout and keeps those of a live run for its report."""

    def __init__(self):
        self.out = sys.stdout
        self.lock = threading.Lock()         # `abort` answers from another thread
        self.run: list[dict] | None = None
        self.running: str | None = None      # the phase that is under way
        self.report_path: str | None = None  # where a flash keeps its report

    def emit(self, obj: dict) -> None:
        obj.setdefault("ts", int(time.time() * 1000))
        with self.lock:
            if self.run is not None:
                self.run.append(obj)
            # The app may be gone. That must never stop what is being done to the ECU.
            with contextlib.suppress(OSError, ValueError):
                self.out.write(json.dumps(obj, separators=(",", ":")) + "\n")
                self.out.flush()

    def phase(self, phase: str, status: str, message: str, detail: str | None = None) -> None:
        self.running = phase if status == "running" else None
        self.emit({"type": "phase", "phase": phase, "status": status, "message": message,
                   **({"detail": detail} if detail is not None else {})})

    def progress(self, phase: str, done: int, total: int, label: str | None = None) -> None:
        self.emit({"type": "progress", "phase": phase, "done": done, "total": total,
                   **({"label": label} if label is not None else {})})

    def narrate(self, phase: str, message: str) -> None:
        self.emit({"type": "narrate", "phase": phase, "message": message})

    def wire(self, direction: str, payload: str) -> None:
        self.emit({"type": "wire", "direction": direction, "payload": payload})

    def warning(self, message: str, phase: str | None = None) -> None:
        self.emit({"type": "warning", "phase": phase, "message": message})

    def error(self, message: str, why: str | None = None, fix: str | None = None,
              phase: str | None = None) -> None:
        self.emit({"type": "error", "phase": phase, "message": message,
                   **{k: v for k, v in (("why", why), ("fix", fix)) if v is not None}})

    def result(self, phase: str, key: str, value) -> None:
        self.emit({"type": "result", "phase": phase, "key": key, "value": value})

    def ack(self, cmd_id, ok: bool) -> None:
        self.emit({"type": "ack", "id": cmd_id, "ok": ok})


class Prints:
    """Stands in for stdout: what the cable code prints becomes log lines, not broken JSON."""

    def __init__(self):
        self.line = ""

    def write(self, text: str) -> int:
        *lines, self.line = (self.line + text).split("\n")
        for line in lines:
            if line.strip():
                EM.wire("info", line.strip())
        return len(text)

    def flush(self) -> None:
        pass


class Stop:
    """The user asked to stop, or the app is gone. That counts for every command sent before it, also
    for one that has yet to start, and for none sent after it."""

    def __init__(self) -> None:
        self.sent = self.running = 0         # how many commands came in, and which one is being run
        self.upto = -1                       # the last one to stop

    def set(self) -> None:
        self.upto = self.sent

    def is_set(self) -> bool:
        return self.running <= self.upto


EM = Emitter()
STOP = Stop()
SESSION = None                  # the live.Session a flash keeps open between its two commands
PORT: str | None = None         # the serial port that the cable is on, if it was not found by itself
CHOSEN: str | None = None       # the one that the user last said it is on. Kept until the app closes
TESTED: tuple | None = None     # what live.Session.probe() said about the cable that was tested last
#: A write was cut off, and the ECU lives only as long as it has power. Only an ECU that proves to have a whole
#: calibration ends this: not a cable that is gone, and not a new start, because the app remembers it for us.
UNFINISHED = os.environ.get("SAMSON_UNFINISHED") == "1"


# ---- commands -------------------------------------------------------------------------------

def command(phase: str):
    """A command function returns nothing when it worked and raises Problem when it didn't."""
    def wrap(fn):
        @functools.wraps(fn)
        def run(_cmd_id, args) -> bool:
            EM.running = None
            try:
                fn(args or {})
                return True
            except Problem as p:
                at = EM.running or phase
                if EM.running:
                    EM.phase(at, "error", p.message)
                EM.error(p.message, why=p.why, fix=p.fix, phase=at)
                return False
        return run
    return wrap


@command("init")
def cmd_ping(_args) -> None:
    """Whether this engine is complete. The app asks when it starts, and the packaging script on a fresh build."""
    _tell_engine()
    if UNFINISHED:
        _tell(busy=SESSION is not None)


@command("init")
def cmd_allow_flashing(args) -> None:
    """Somebody turned flashing on or off: args.on. The app remembers it, and says it again whenever it starts the engine."""
    from . import live
    live.allow_own_program(args.get("on") is True)
    _tell_engine()
    _tell_cable()


def _tell_engine() -> None:
    from . import live
    problem = live.driver_problem()
    if problem is None:
        from .transport import libusb
    EM.result("init", "engine", {"driver_problem": problem, "libusb": None if problem else libusb(),
                                 "flash_program_problem": _told(live.flash_program_problem()),
                                 "own_program": live.PROGRAM == live.OWN_PROGRAM})


def _tell_cable() -> None:
    """What can be done over the cable that was tested last. That is another answer once flashing is on."""
    from . import live
    if TESTED:
        cable, found = TESTED
        EM.result("connect", "cable_capability", found | {"cable": cable.name, "cant_read": _told(live.reading_problem(cable)),
                                                          "cant_write": _told(live.writing_problem(cable))})


def _told(p: Problem | None) -> dict | None:
    """`turn_on`: turning flashing on is all it takes."""
    from . import live
    return {"message": p.message, "why": p.why, "fix": p.fix, "turn_on": isinstance(p, live.TurnedOff)} if p else None


@command("locate")
def cmd_locate(args) -> None:
    """OFFLINE: open a dump and report what it is: whose, whether the read is good, and where everything
    is. A table comes with its cells if it was verified in this ECU's own code, and with a reason if not.

    args.path can also be the flasher's 32 KB SA3 backup, opened on top of the dump args.onto.
    An ECU that was flashed after its dump was read must be tuned that way: the payload replaces
    all of SA3, so one built from the old dump would undo whatever was flashed since."""
    from . import dtc, tabledefs
    path, sa3_path, onto = args.get("path"), None, args.get("onto")
    if onto and path and os.path.isfile(path) and os.path.getsize(path) == SA3_SIZE:
        path, sa3_path = onto, path
    dump = image.read_dump(path, sa3_path)
    EM.phase("locate", "running", f"reading {dump.file}")
    img = dump.data
    tables, missing = tabledefs.resolve(img)
    problem = image.damage(img)
    blocker = None
    if problem:
        blocker = f"{problem.message[0].upper()}{problem.message[1:]}."
    elif dump.only_calibration and not tables:
        blocker = "Samson has not seen this ECU's software version in a full read yet, so it can't tell where the tables are."
    elif tabledefs.find_comp_slot(img) is None:
        blocker = "No proven-safe place for the checksum correction was found in this ECU."
    who = image.identity(img)
    EM.result("locate", "dump", {
        "path": dump.path, "sa3_path": dump.sa3_path, "file": dump.file, "sha256": dump.sha256,
        "order": dump.order,
        "ecu_id": who.ecu_id, "cal_text": who.cal_text, "vehicle": who.vehicle, "options": who.options,
        "software": who.software, "known": who.software in tabledefs.KNOWN_SOFTWARE if who.software else None,
        "manual": tabledefs.is_manual(img),
        "only_calibration": dump.only_calibration,
        "damage": _told(problem),
        "build_blocker": blocker, "missing": [{"title": title, "why": why} for title, why in missing.items()],
        "tables": [_table_json(img, t) for t in tables],
        "codes": [{"name": c.name, "on": c.on, "lock": dtc.why_locked(c.pcode), "manual_swap": c.pcode in dtc.MANUAL_SWAP,
                   "emissions": dtc.EMISSIONS.get(c.pcode)} for c in dtc.enumerate_dtcs(img)],
    })
    EM.phase("locate", "ok", f"{len(tables)} of {len(tabledefs.DEFS)} calibration tables verified")


def _table_json(img: bytes, t) -> dict:
    from . import formats
    d = t.d
    values = [formats.decode(d.encoding, image.u16(img, at[0])) for at in t.words]
    return {
        "name": d.name, "title": d.title, "group": d.group, "about": d.about,
        "addr": t.words[0][0], "rows": d.rows, "cols": d.cols,
        "unit": d.unit, "decimals": d.decimals, "lo": d.lo, "hi": d.hi,
        "step": formats.decode(d.encoding, 1),          # one raw count; every encoding is linear
        "row_label": d.row_axis.label if d.row_axis else "",
        "col_label": d.col_axis.label if d.col_axis else "",
        "row_axis": d.row_axis.labels if d.row_axis else [""],
        "col_axis": d.col_axis.labels if d.col_axis else [""],
        "cells": [values[i:i + d.cols] for i in range(0, len(values), d.cols)],
    }


@command("edit")
def cmd_build_image(args) -> None:
    """OFFLINE: baseline dump (with args.sa3, a newer SA3 read, on top if given) + cell edits
    {table,row,col,value} -> checksum-clean files.

    Always writes the full 1 MB image (same byte order as the baseline), unless the baseline has only the
    calibration. Also writes the 32 KB SA3 payload the cable flasher takes, but ONLY when every changed byte,
    checksum word included, is inside SA3. The files are read back from disk and compared before success is
    reported. The baseline is never modified. args.responsible: see image.build()."""
    dump = _dump_the_edits_were_made_on(args.get("baseline"), args.get("sa3"), args.get("sha256"))
    edits = args.get("edits") or []
    EM.phase("edit", "running", f"building from {len(edits)} edited cell(s)")
    img, tuned = dump.data, image.build(dump.data, edits, args.get("responsible") is True)
    # The name carries the content's fingerprint, so an older tune can't pass for this one.
    stem = os.path.join(args.get("out_dir") or os.path.dirname(dump.path),
                        f"{_stem(dump.path)}.tune-{hashlib.sha256(tuned.data).hexdigest()[:8]}")
    full_path, sa3_path = stem + ".full.bin", stem + ".sa3.bin"
    if not dump.only_calibration:            # an image without software would kill the ECU of whoever writes it on the bench
        _save(full_path, image.swap(tuned.data) if dump.swapped else tuned.data)
    if tuned.sa3_only:
        _save(sa3_path, tuned.sa3)
    EM.result("edit", "flash_image", {
        "full": None if dump.only_calibration else
                {"path": full_path, "file": os.path.basename(full_path), "order": dump.order},
        "sa3": {"path": sa3_path, "file": os.path.basename(sa3_path),
                "crc": f"0x{image.crc32(tuned.sa3):08X}"} if tuned.sa3_only else None,
        "changed_cells": tuned.changed_cells, "changed_bytes": len(tuned.changed),
        "comp": {f"0x{addr:06X}": f"0x{word:04X}" for addr, word in tuned.comp.items()},
        "requires_erase": any(tuned.data[i] & ~img[i] for i in tuned.changed),    # sets a bit: 0 -> 1
    })
    EM.phase("edit", "ok", f"built {tuned.changed_cells} changed cell(s), checksum clean, files verified")


def _dump_the_edits_were_made_on(path, sa3_path, sha256) -> image.Dump:
    dump = image.read_dump(path, sa3_path)
    if sha256 and sha256 != dump.sha256:
        raise Problem("the dump on disk is not the one these edits were made on", fix="open the dump again")
    return dump


def _stem(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def _unused(stem: str) -> str:
    """`stem`, or stem-2, stem-3 ... if a flash in the same second already took it."""
    tries = (stem if n == 1 else f"{stem}-{n}" for n in range(1, 100))
    return next(s for s in tries if not os.path.exists(s + ".before.sa3.bin"))


def _save(path: str, data: bytes, *, keep: bool = False) -> None:
    """Write a file and read it back. `keep`: a new file that is then made read-only."""
    try:
        with open(path, "xb" if keep else "wb") as f:
            f.write(data)
        with open(path, "rb") as f:
            intact = f.read() == data
        if keep:
            os.chmod(path, 0o444)
    except FileExistsError:
        raise Problem(f"there already is a file named {os.path.basename(path)}", fix="choose another name")
    except OSError as e:
        raise Problem(f"could not write {os.path.basename(path)}: {e.strerror or e}")
    if not intact:
        raise Problem(f"the file {os.path.basename(path)} does not read back as it was written; do not use it",
                      fix="check the disk, then try again")


# ---- commands that talk to the ECU ----------------------------------------------------------

def live_command(title: str, phase: str):
    """A command with a report at the end. Unless it leaves its session open on purpose, the ECU is
    handed back to its own software whatever happens."""
    def wrap(fn):
        inner = command(phase)(fn)

        @functools.wraps(fn)
        def run(cmd_id, args) -> bool:
            if SESSION is None or EM.run is None:
                EM.run, EM.report_path = [], None
            ok = inner(cmd_id, args)
            if not ok:
                _leave()
            events, EM.run = EM.run, None
            text = _report(title, ok, events)
            if EM.report_path:
                with contextlib.suppress(OSError), open(EM.report_path, "w", encoding="utf-8") as f:
                    f.write(text)
            EM.emit({"type": "done", "success": ok, "reportMarkdown": text,
                     "suggestedFilename": time.strftime("samson-%Y%m%d-%H%M%S.md"), "userSummary": None})
            if SESSION is not None:
                EM.run = events              # the commit's report starts with the staging
            return ok
        return run
    return wrap


def _enter(needs: str = "read"):
    """Connect, for what live.Session calls `needs`. Raises, and keeps the session, if a write that was cut off has to be
    finished first."""
    global SESSION, UNFINISHED
    from . import live
    if SESSION is not None:
        _leave()
    if SESSION is not None:
        raise live.unfinished()
    s = live.Session(EM, STOP.is_set, needs, PORT, UNFINISHED)
    _tell(busy=True)
    try:
        s.open()
    except BaseException:
        if s.whole:
            UNFINISHED = False               # its own software answered, so it did start on its calibration
        elif s.resumed and s.at_high_speed:
            UNFINISHED = True                # it runs the flash program at the speed Samson writes at, and nobody has seen why
        _tell(busy=False)
        raise
    SESSION, UNFINISHED = s, not s.whole
    who = s.identity
    EM.result("identify", "ecu", {"ecu_id": who.ecu_id, "cal_text": who.cal_text, "name": who.name, "vehicle": who.vehicle,
                                  "serial": who.serial, "vin": who.vin, "battery": s.battery, "told": s.told,
                                  "cable": s.t.name})
    if not s.whole:
        raise live.unfinished()
    return s


def _leave() -> None:
    """Disconnect, unless the ECU can't be restarted yet."""
    global SESSION, UNFINISHED
    if SESSION is not None:
        UNFINISHED = not SESSION.whole
        if SESSION.whole:
            SESSION.close()
            SESSION = None
    _tell(busy=SESSION is not None)


def _tell(busy: bool) -> None:
    """What the app needs to know to keep the computer awake and to warn before quitting."""
    EM.result("connect", "session", {"busy": busy, "unfinished": UNFINISHED or SESSION is not None and not SESSION.whole,
                                     "staged": SESSION is not None and SESSION.staged is not None})


@live_command("Cable test", "connect")
def cmd_probe_cable(args) -> None:
    """LIVE, changes nothing: which cable is there, does it reach the ECU, and what can be done with it?

    args.port: the serial port that the adapter is on, if Samson does not find it by itself. Without that it looks for a
    cable it knows, and then on the port that was named before. The other commands use what was found here."""
    global CHOSEN, TESTED
    from . import live
    if SESSION is not None:
        raise Problem("a session with the ECU is already open")
    named = args.get("port")
    CHOSEN, TESTED = named or CHOSEN, None

    def probe(port):
        global PORT
        PORT = port
        return live.Session(EM, STOP.is_set, "identity", port, UNFINISHED).probe()
    try:
        try:
            TESTED = probe(named)
        except live.NoCable:
            # Nothing that Samson knows. If the port that was named before is there, the adapter is still on that.
            if named or CHOSEN not in [p["port"] for p in live.serial_ports()]:
                raise
            TESTED = probe(CHOSEN)
    except live.NoCable:
        EM.result("connect", "ports", live.serial_ports())
        raise
    _tell_cable()


@live_command("Identify", "identify")
def cmd_identify(_args) -> None:
    """LIVE, changes nothing: whose ECU this is and what it runs."""
    _enter("identity")
    _leave()


@live_command("Read the whole ECU", "dump")
def cmd_dump(args) -> None:
    """LIVE, changes nothing: all 1 MB to args.path, checked against the ECU's own checksums."""
    path = _new_file(args)
    s = _enter()
    img = s.read_all()
    good = image.sums_ok(img)
    _save(path, img, keep=True)
    _leave()
    if not good:
        EM.warning("the ECU's own checksum does not come out right on this read. Its software may have been "
                   "changed without correcting it", phase="dump")
    EM.result("dump", "dump_saved", {"path": path, "file": os.path.basename(path), "checksum_ok": good,
                                     "sha256": hashlib.sha256(img).hexdigest(), "name": s.identity.name, "only_calibration": False})


@live_command("Read the calibration", "dump")
def cmd_read_calibration(args) -> None:
    """LIVE, changes nothing: the 96 KB of the calibration to args.path, through the ECU's own software. That is slow,
    but every cable can do it, and it takes no flash program."""
    path = _new_file(args)
    s = _enter("calibration")
    img = s.read_slowly()
    good = image.sums_ok(img)
    _save(path, img[image.CAL[0]:image.CAL[1]], keep=True)
    _leave()
    if not good:
        EM.warning("the calibration's own checksum does not come out right on this read. Some of it was read wrong, or it was "
                   "changed without correcting the checksum", phase="dump")
    EM.result("dump", "dump_saved", {"path": path, "file": os.path.basename(path), "checksum_ok": good,
                                     "sha256": hashlib.sha256(img).hexdigest(), "only_calibration": True,
                                     "name": (s.identity if s.identity.ecu_id else image.identity(img)).name})


@live_command("Back up the calibration", "backup")
def cmd_backup(args) -> None:
    """LIVE, changes nothing: the 32 KB calibration sector to args.path."""
    path = _new_file(args)
    s = _enter()
    EM.phase("backup", "running", "Reading the calibration")
    s.read_calibration()
    sa3 = bytes(s.img[SA3[0]:SA3[1]])
    good = image.cal_ok(bytes(s.img))
    _save(path, sa3, keep=True)
    EM.phase("backup", "ok", f"Saved {os.path.basename(path)}")
    _leave()
    EM.result("backup", "backup_saved", {"path": path, "file": os.path.basename(path), "checksum_ok": good,
                                         "crc": f"0x{image.crc32(sa3):08X}", "name": s.identity.name})


def _new_file(args) -> str:
    path = args.get("path")
    if not path:
        raise Problem("no file name was given")
    if os.path.exists(path):
        raise Problem(f"there already is a file named {os.path.basename(path)}", why="a read never replaces an earlier one",
                      fix="choose another name")
    return path


@live_command("Flash", "stage")
def cmd_flash_stage(args) -> None:
    """LIVE. Back up the calibration that is in the ECU now, make the new one, and copy it to the spare
    sector, verified. The calibration the ECU runs on is not touched.

    args: path, sa3_path, sha256 of the open dump, and either edits [{table,row,col,value}] or image, a
    calibration file to put back as it is. See image.for_ecu() for how edits meet what is in the ECU, and image.build()
    for args.responsible."""
    dump = _dump_the_edits_were_made_on(args.get("path"), args.get("sa3_path"), args.get("sha256"))
    if dump.only_calibration:
        raise Problem("the open file has only the calibration of this ECU", why="Samson needs a full read of an ECU before it "
                      "flashes it. That is the way back if something goes wrong",
                      fix="read the whole ECU and open that file. A tune you saved fits there too")
    if not image.sums_ok(dump.data):
        raise Problem("this dump fails the ECU's own checksum", why="without a good full read there is no way back "
                      "if something goes wrong", fix="read the whole ECU first and open that dump")
    s = _enter("write")
    who = image.identity(dump.data)
    if s.identity.one_ecu != who.one_ecu:
        raise Problem("the open dump is from another ECU",
                      why=f"the ECU on the cable is {s.identity.name}, the dump is from {who.name}"
                          + (" but another unit" if s.identity.name == who.name else ""),
                      fix="open a dump that was read from the ECU on the cable")
    EM.phase("backup", "running", "Backing up the calibration in the ECU")
    lo, hi = s.read_calibration()
    now = dump.data[:lo] + bytes(s.img[lo:hi]) + dump.data[hi:]
    # The cable can't change these, so if they differ the ECU has had other software put in it.
    for a, b, what in ((0x24000, 0x24800, "software"), (SA3[1], hi, "calibration")):
        if bytes(s.img[a:b]) != dump.data[a:b]:
            raise Problem(f"the ECU's {what} is not the one in the open dump",
                          fix="read the whole ECU again and use that dump")
    before = now[SA3[0]:SA3[1]]
    stem = _unused(os.path.join(os.path.dirname(dump.path), f"{_stem(dump.path)}.{time.strftime('%Y%m%d-%H%M%S')}"))
    EM.report_path = stem + ".flash.md"
    backup = stem + ".before.sa3.bin"
    _save(backup, before, keep=True)
    EM.phase("backup", "ok", f"Saved {os.path.basename(backup)}")

    restoring = args.get("image")
    made = None
    if restoring:
        new = _calibration_file(restoring, now, s.identity)
    else:
        made = image.for_ecu(now, dump.data, args.get("edits") or [], args.get("responsible") is True)
        if not made.tuned.sa3_only:
            raise Problem("some of these changes are outside the part the cable can write",
                          fix="build the files instead and write the full image with a bench programmer")
        new = made.tuned.sa3
    changed = sum(a != b for a, b in zip(new, before))
    if not changed:
        raise Problem("the ECU already has exactly this calibration")
    flashed = stem + ".flashed.sa3.bin"
    _save(flashed, new, keep=True)
    s.stage(new, dump.data)
    EM.result("stage", "staged", {
        "crc": f"0x{image.crc32(new):08X}", "changed_bytes": changed,
        "restoring": os.path.basename(restoring) if restoring else None, "name": s.identity.name,
        "battery": s.battery, "backup": os.path.basename(backup), "file": os.path.basename(flashed),
        "folder": os.path.dirname(dump.path),
        # Where the ECU had moved on from the dump, and what becomes of it. Normally nothing.
        "kept_bytes": made.kept if made else 0,
        "reset_cells": made.reset_cells if made else 0, "reset_in": list(made.reset_in) if made else [],
        "emissions_off": image.emissions_off(dump.data, args.get("edits") or []) if made else [],
    })
    _tell(busy=True)


def _calibration_file(path: str | None, now: bytes, who: image.Identity) -> bytes:
    """A calibration to put back as it is: a 32 KB backup, or the one inside a full dump or a read of the calibration."""
    if not path:
        return b""
    raw = image.read_file(path)
    if len(raw) == image.FLASH_SIZE:
        full = image.read_dump(path).data
        if image.identity(full).one_ecu != who.one_ecu:
            raise Problem(f"the file {os.path.basename(path)} is from another ECU", fix="choose a file from this ECU")
        raw = full[SA3[0]:SA3[1]]
    elif len(raw) == image.CAL_SIZE:
        raw = raw[:SA3_SIZE]                 # that what follows fits this ECU too is what its checksum will say
    if len(raw) != SA3_SIZE:
        raise Problem(f"the file {os.path.basename(path)} is not a calibration backup",
                      why=f"it has {len(raw):,} bytes; a backup has 32,768, a read of the calibration 98,304 and a full dump 1,048,576")
    if not image.cal_ok(image.with_sa3(now, raw)):
        raise Problem(f"the file {os.path.basename(path)} does not fit this ECU",
                      why="with it, the calibration would fail the ECU's own checksum",
                      fix="choose a backup that was read from this ECU")
    return raw


@live_command("Flash", "commit")
def cmd_flash_commit(args) -> None:
    """LIVE: write what `flash-stage` prepared. args.crc is the CRC the user agreed to."""
    s = SESSION
    if s is None or s.staged is None:
        raise Problem("nothing is ready to write", fix="prepare the flash again")
    if args.get("crc") != f"0x{image.crc32(s.staged):08X}":
        raise Problem("what is ready to write is not what was agreed to", fix="prepare the flash again")
    _finish(s)


@live_command("Finish the write", "commit")
def cmd_recover(args) -> None:
    """LIVE: an ECU that was left with an incomplete calibration. Finish from the copy in its spare
    sector, or from args.image, a 32 KB backup."""
    global SESSION, UNFINISHED
    from . import live
    UNFINISHED = True                        # also if there is no cable now, or no answer
    if SESSION is not None:                  # its cable connection may be dead; start from the ECU's side
        SESSION.close()
        SESSION = None
    with contextlib.suppress(live.Interrupted):
        _enter("finish")
    s = SESSION
    if s.whole:
        _finish(s, already=True)
        return
    if args.get("image"):
        s.stage(_calibration_file(args["image"], bytes(s.img), s.identity), None)
    if s.staged is None:
        raise live.Interrupted("the copy in the ECU is not usable either", why="neither its calibration nor the "
                               "spare sector passes the checksum", fix="leave the key on and choose a 32 KB backup of this ECU")
    _finish(s)


def _finish(s, already: bool = False) -> None:
    from . import live
    if not already:
        s.commit()
    crc = f"0x{image.crc32(s.staged):08X}" if s.staged else None
    _leave()
    EM.phase("verify", "running", "Restarting the ECU")
    time.sleep(2)
    back = live.restarted(EM, s.port)
    if back:
        EM.phase("verify", "ok", "The ECU restarted and answers normally")
    else:
        EM.phase("verify", "warn", "The calibration is verified, but the ECU has not answered since it restarted")
    EM.result("verify", "flashed", {"crc": crc, "restarted": back, "name": s.identity.name})


@live_command("Check the calibration", "verify")
def cmd_readback(args) -> None:
    """LIVE, changes nothing: is the calibration in the ECU the one in args.path?"""
    want = image.read_file(args.get("path") or "")
    s = _enter()
    EM.phase("verify", "running", "Comparing the calibration in the ECU")
    s.read_calibration("verify")
    same = bytes(s.img[SA3[0]:SA3[1]]) == want
    EM.phase("verify", "ok" if same else "warn", "It is the same" if same else "It is different")
    _leave()
    EM.result("verify", "readback", {"same": same, "file": os.path.basename(args["path"])})


@command("connect")
def cmd_disconnect(_args) -> None:
    """LIVE: end a session without writing. What was staged stays in the spare sector, unused."""
    from . import live
    _leave()
    if UNFINISHED:
        raise live.unfinished()


# ---- reports --------------------------------------------------------------------------------

def _report(title: str, ok: bool, events: list[dict]) -> str:
    found = {e["key"]: e["value"] for e in events if e["type"] == "result"}
    ecu, at = found.get("ecu") or {}, lambda e: time.strftime("%H:%M:%S", time.localtime(e["ts"] / 1000))
    facts = [("Date", time.strftime("%Y-%m-%d %H:%M")), ("Result", "Finished" if ok else "Did not finish"),
             ("ECU", ecu.get("name")), ("Serial", _tail(ecu.get("serial"), 4)), ("VIN", _tail(ecu.get("vin"), 6)),
             ("Battery", f"{ecu['battery']:.1f} V" if ecu.get("battery") else None),
             ("Cable", ecu.get("cable") or (found.get("cable_capability") or {}).get("cable"))]
    out = [f"# Samson: {title}", "", "| | |", "| --- | --- |", *(f"| {k} | {v} |" for k, v in facts if v), "", "## Steps", ""]
    for e in events:
        if e["type"] in ("phase", "narrate"):
            out.append(f"- {at(e)} {e['message']}")
        elif e["type"] == "warning":
            out.append(f"- {at(e)} **Warning:** {e['message']}")
        elif e["type"] == "error":
            out.append(f"- {at(e)} **Problem:** " + ". ".join(filter(None, (e["message"], e.get("why"), e.get("fix")))))
        elif e["type"] == "result" and e["key"] in ("dump_saved", "backup_saved", "staged", "flashed", "readback"):
            kept = {k: v for k, v in e["value"].items() if k not in ("folder", "path")}     # reports get shared
            out.append(f"- {at(e)} `{json.dumps(kept)}`")
    wires = [f"{at(e)} {e['direction']:4} {e['payload']}" for e in events if e["type"] == "wire"]
    if len(wires) > 3000:                    # the first ones say which adapter it is, and how connecting went
        wires[100:-2900] = [f"({len(wires) - 3000} lines left out)"]
    return "\n".join([*out, "", "## Wire log", "", "```", *wires, "```", ""])


def _tail(s: str | None, n: int) -> str | None:
    return f"…{s[-n:]}" if s else None


# ---- the worker -----------------------------------------------------------------------------

COMMANDS = {
    "ping": cmd_ping,
    "allow-flashing": cmd_allow_flashing,
    "locate": cmd_locate,
    "build-image": cmd_build_image,
    "probe-cable": cmd_probe_cable,
    "identify": cmd_identify,
    "dump": cmd_dump,
    "read-calibration": cmd_read_calibration,
    "backup": cmd_backup,
    "flash-stage": cmd_flash_stage,
    "flash-commit": cmd_flash_commit,
    "recover": cmd_recover,
    "readback": cmd_readback,
    "disconnect": cmd_disconnect,
}


def _handle(line: str) -> None:
    line = line.strip()
    if not line:
        return
    try:
        msg = json.loads(line)
    except json.JSONDecodeError as e:
        EM.error(f"malformed command (not JSON): {e}")
        return
    cmd_id, cmd = msg.get("id"), msg.get("cmd")
    handler = COMMANDS.get(cmd)
    if handler is None:
        EM.error(f"unknown command: {cmd!r}", fix=f"known commands: {', '.join(sorted(COMMANDS))}")
        EM.ack(cmd_id, False)
        return
    try:
        ok = handler(cmd_id, msg.get("args") or {})
    except Exception as e:  # never let one command kill the worker
        sys.stderr.write(traceback.format_exc())
        EM.error(f"internal error in {cmd}: {e}", phase=None)
        with contextlib.suppress(Exception):
            _leave()
        EM.run = None
        ok = False
    EM.ack(cmd_id, bool(ok))


def main() -> int:
    # On Windows these would take another encoding, and a folder named José would not be found.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace" if stream is sys.stderr else "surrogateescape")
    EM.out, sys.stdout = sys.stdout, Prints()
    todo: queue.SimpleQueue = queue.SimpleQueue()

    def listen() -> None:
        for line in sys.stdin:
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                msg = {}
            if isinstance(msg, dict) and msg.get("cmd") == "abort":
                STOP.set()
                EM.ack(msg.get("id"), True)
            else:
                STOP.sent += 1
                todo.put(line)
        STOP.set()                           # the app is gone
        todo.put(None)

    def leave(_sig, _frame) -> None:
        STOP.set()
        todo.put(None)

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, leave)
    threading.Thread(target=listen, daemon=True).start()
    EM.narrate("init", "engine ready")
    while (line := todo.get()) is not None:
        STOP.running += 1
        _handle(line)
    if SESSION is not None:
        with contextlib.suppress(Exception):
            _leave()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
