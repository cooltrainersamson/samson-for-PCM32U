// Packs the engine with a Python inside, so that the app needs none: engine/dist/pcm-tuner-engine. The app is shipped with it.
//
//   npm run build:engine                 for everyone. Samson's own flash program is in it, but somebody has to turn flashing on,
//                                        because no real ECU has run it yet
//   npm run build:engine -- --own-use    also with the one that may not be passed on, if you have it. Samson uses that by itself.
//                                        Don't pass such a build on
//
// Needs a Python with engine/requirements-dev.txt. PYTHON chooses which. What comes out runs on the system and the kind of
// processor it was made on.
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const engine = join(dirname(dirname(fileURLToPath(import.meta.url))), "engine");

function stop(message) {
  console.error(message);
  process.exit(1);
}

const [option, ...rest] = process.argv.slice(2);
if (rest.length > 0 || (option !== undefined && option !== "--own-use")) stop("usage: npm run build:engine [-- --own-use]");
const ownUse = option === "--own-use" && existsSync(join(engine, "flash-program", "pcm32u_write_kernel.bin"));

const run = (command, args, options = {}) =>
  spawnSync(command, args, { cwd: engine, encoding: "utf8", env: { ...process.env, SAMSON_OWN_USE: ownUse ? "1" : "" }, ...options });
const python = [process.env.PYTHON, "python3", "/usr/local/bin/python3", "/opt/homebrew/bin/python3", "python"].find(
  (p) => p && run(p, ["-c", "import PyInstaller, serial, usb"]).status === 0,
);
if (!python) stop("This needs a Python with the packages in engine/requirements-dev.txt:\n  python3 -m pip install -r engine/requirements-dev.txt");

const built = run(
  python,
  ["-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN", "--distpath", "dist", "--workpath", "dist/work", "pcm-tuner-engine.spec"],
  { stdio: "inherit" },
);
if (built.status !== 0) stop("PyInstaller did not finish.");

// Have the finished engine check itself: is the driver complete, and does it find its way in an ECU?
const ecu = join(engine, "dist", "made-up-ecu.bin");
if (run(python, ["-m", "tests.made_up_ecu", ecu], { stdio: "inherit" }).status !== 0) stop("The made-up ECU for the check was not written.");
const exe = join(engine, "dist", "pcm-tuner-engine", process.platform === "win32" ? "pcm-tuner-engine.exe" : "pcm-tuner-engine");
function start(onRequest) {
  const input = `{"id":1,"cmd":"ping"}\n${JSON.stringify({ id: 2, cmd: "locate", args: { path: ecu } })}\n`;
  const said = run(exe, [], { input, env: { ...process.env, SAMSON_OWN_PROGRAM: onRequest ? "1" : "" } });
  const found = { said: said.error ?? said.stderr };
  for (const line of (said.stdout ?? "").split("\n").filter(Boolean)) {
    const event = JSON.parse(line);
    if (event.type === "result") found[event.key] = event.value;
  }
  return found;
}
const byItself = start(false);
const onRequest = start(true);
const tables = byItself.dump?.tables.length ?? 0;
const canFlash = (found) => found.engine?.flash_program_problem === null;
const problems = [
  (!byItself.engine || tables === 0) && `it does not answer: ${byItself.said}`,
  byItself.engine?.driver_problem && `the cable driver: ${byItself.engine.driver_problem}`,
  canFlash(byItself) !== ownUse && `by itself it ${ownUse ? "can't" : "can"} flash`,
  !canFlash(onRequest) && "Samson's own flash program is not in it",
].filter(Boolean);
if (problems.length > 0) stop(`engine/dist/pcm-tuner-engine: ${problems.join("; ")}`);
const kind = ownUse ? "FOR YOUR OWN USE ONLY: it has the flash program that may not be passed on" : "flashing is off until somebody turns it on";
console.log(`engine/dist/pcm-tuner-engine: complete, ${tables} tables found, ${kind}. libusb: ${byItself.engine.libusb}`);
