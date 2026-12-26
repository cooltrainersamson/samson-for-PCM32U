// Installs what electron-builder made for this system, starts it, and has it do some work: does the app come up, does it have
// a working engine with it, can it open and tune a dump, and can flashing be turned on? Nothing of this needs a cable.
//
//   npm run dist:mac (or dist:win, dist:linux), then: npm run try:installer [-- options for the app]
//
// On Windows this really installs Samson. On a Mac and on Linux it runs from a temporary folder. Pictures of the screens are
// saved in release/screens/.
import { execFileSync, spawn } from "node:child_process";
import {
  chmodSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const { version, name, build } = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
const work = mkdtempSync(join(realpathSync(tmpdir()), "samson-"));
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const PORT = 9471;

async function until(what, seconds, look) {
  const end = Date.now() + seconds * 1000;
  let trouble;
  while (Date.now() < end) {
    try {
      const found = await look();
      if (found) return found;
    } catch (err) {
      trouble = err;
    }
    await sleep(200);
  }
  throw new Error(`waited ${seconds} s for ${what}${trouble ? `: ${trouble.message}` : ""}`);
}

/** The installer for this system. */
function made(ending) {
  const arch = process.arch === "arm64" ? "arm64" : "x(64|86_64)";
  const [file, ...more] = readdirSync(join(root, "release")).filter((f) => f.includes(version) && new RegExp(`${arch}\\.${ending}$`).test(f));
  if (!file || more.length > 0) throw new Error(`release/ should have one ${ending} of version ${version} for this computer, not: ${[file, ...more]}`);
  return join(root, "release", file);
}

/** Install it. Returns the installer and the command that starts the app. */
async function install() {
  if (process.platform === "darwin") {
    const image = made("dmg");
    const mounted = join(work, "dmg");
    execFileSync("hdiutil", ["attach", "-nobrowse", "-readonly", "-mountpoint", mounted, image], { stdio: "ignore" });
    const app = join(work, `${build.productName}.app`);
    try {
      execFileSync("ditto", [join(mounted, `${build.productName}.app`), app]);
    } finally {
      execFileSync("hdiutil", ["detach", "-force", mounted], { stdio: "ignore" });
    }
    // A broken signature makes a Mac say that the app is damaged, and then there is no way to open it.
    execFileSync("codesign", ["--verify", "--deep", "--strict", app], { stdio: "inherit" });
    // README.md says which macOS is enough. A copy made here has Homebrew's libusb, which wants the macOS of this computer.
    const wants = execFileSync("sh", ["-c", `find "$1" -type f -perm +111 -exec otool -l {} + 2>/dev/null | awk '$1 == "minos" { print $2 }' | sort -V | tail -1`, "", app]);
    check(`it wants macOS ${String(wants).trim()} or later`, !process.env.CI || parseFloat(wants) <= 12, "README.md says 12");
    return [image, join(app, "Contents", "MacOS", build.productName)];
  }
  if (process.platform === "win32") {
    const setup = made("exe");
    execFileSync(setup, ["/S"]);
    const exe = join(process.env.LOCALAPPDATA, "Programs", name, `${build.productName}.exe`);
    await until("the installed app", 120, () => existsSync(exe) && existsSync(join(dirname(exe), "resources", "app-update.yml")));
    return [setup, exe];
  }
  const image = made("AppImage");
  chmodSync(image, 0o755);
  return [image, image];
}

/** The page of the running app: evaluate(code) runs code in it and returns the result, picture(name) saves how it looks. */
async function page(port) {
  const target = await until("the window", 90, async () =>
    (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.type === "page" && t.url.includes("index.html")));
  const socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((open, fail) => Object.assign(socket, { onopen: open, onerror: fail }));
  const waiting = new Map();
  socket.onmessage = ({ data }) => {
    const { id, result } = JSON.parse(data);
    waiting.get(id)?.(result);
  };
  let last = 0;
  const call = (method, params = {}) => {
    const id = ++last;
    socket.send(JSON.stringify({ id, method, params }));
    return new Promise((done) => waiting.set(id, done));
  };
  return {
    evaluate: async (expression) => {
      const { result, exceptionDetails } = await call("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
      if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text);
      return result.value;
    },
    picture: async (name) => {
      const folder = join(root, "release", "screens");
      mkdirSync(folder, { recursive: true });
      const { data } = await call("Page.captureScreenshot");
      writeFileSync(join(folder, `${name}.png`), Buffer.from(data, "base64"));
    },
  };
}

let app;
let starts = 0;
let said = "";
let failed = false;
function check(what, ok, seen) {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}${ok ? "" : `: ${JSON.stringify(seen)}`}`);
  failed ||= !ok;
}

/** Start the app, and wait until it shows something. It remembers what it was told in an earlier start. */
async function start(command) {
  const port = PORT + starts++;
  const options = [...process.argv.slice(2), `--remote-debugging-port=${port}`, `--user-data-dir=${join(work, "profile")}`];
  console.log(`${command} ${options.join(" ")}`);
  app = spawn(command, options, { stdio: ["ignore", "pipe", "pipe"], env: { ...process.env, SAMSON_OWN_PROGRAM: "" } });
  app.on("error", (err) => (said += err));
  for (const stream of [app.stdout, app.stderr]) stream.on("data", (text) => (said += text));
  const { evaluate, picture } = await page(port);
  await until("the first screen", 60, () => evaluate(`document.body.innerText.includes("Connect to the ECU")`));
  // What the screens do, without their file dialogs: a command to the engine, and the results until it is acknowledged.
  const ask = (cmd, args) =>
    evaluate(`new Promise((done) => {
      const id = "try-" + Math.random(), got = {};
      const stop = window.samson.onEvent((e) => {
        if (e.type === "result") got[e.key] = e.value;
        if (e.type === "error") got.error = e.message;
        if (e.type === "ack" && e.id === id) { stop(); done(got); }
      });
      window.samson.sendCommand({ id, cmd: ${JSON.stringify(cmd)}, args: ${JSON.stringify(args ?? {})} });
    })`);
  // By what is on it. A tab has a second line.
  const button = (label) =>
    `[...document.querySelectorAll("button")].find((b) => b.innerText === ${JSON.stringify(label)} || b.innerText.startsWith(${JSON.stringify(`${label}\n`)}))`;
  const click = async (label) => {
    await evaluate(`${button(label)}.click()`);
    await sleep(300);
  };
  const enabled = (label) => evaluate(`${button(label)}?.disabled === false`);
  return { ask, evaluate, picture, click, enabled, text: () => evaluate("document.body.innerText") };
}

async function stop() {
  if (process.platform === "win32") {
    if (app) execFileSync("taskkill", ["/pid", String(app.pid), "/T", "/F"], { stdio: "ignore" });
  } else app?.kill("SIGKILL");
  app = undefined;
  await sleep(1000);
}

try {
  const [file, command] = await install();
  console.log(file);
  const { ask, evaluate, picture, click, enabled, text } = await start(command);
  await picture("connect");
  check("it is this version", (await text()).includes(`v${version}`), version);
  const { engine } = await ask("ping");
  check("the engine and its cable driver are complete", engine?.driver_problem === null && /_internal/.test(engine.libusb), engine);
  check("flashing is off", engine?.flash_program_problem?.turn_on === true, engine);

  // Not everybody has a folder with a plain name.
  const folder = join(work, "José's ECU öäü 車");
  mkdirSync(folder);
  const ecu = join(folder, "ecu é.bin");
  copyFileSync(join(root, "engine", "dist", "made-up-ecu.bin"), ecu);
  const { dump, error } = await ask("locate", { path: ecu });
  check("it opens a dump and finds all tables", dump?.tables.length > 20 && dump.missing.length === 0 && dump.damage === null, error ?? dump?.missing);
  const edits = [{ table: "spark_main", row: 20, col: 5, value: 30 }];
  const tuned = await ask("build-image", { baseline: ecu, sha256: dump?.sha256, edits });
  check("it builds a tune", readdirSync(folder).length === 3 && existsSync(tuned.flash_image?.sa3.path ?? ""), tuned);
  const cable = await ask("probe-cable");
  check("it looks for a cable", cable.error === "no cable found" || Boolean(cable.cable_capability), cable);

  await click("Read");
  await picture("read");
  check("Read offers what works while flashing is off", (await enabled("Read calibration…")) && !(await enabled("Read ECU…")), await text());

  // Somebody turns it on. That takes a yes, and it is still on the next time.
  await click("Turn on flashing…");
  await picture("turn-on");
  const asks = await evaluate(`document.querySelector("dialog").open`);
  check("it asks first", asks && !(await enabled("Turn on flashing")), await text());
  await evaluate(`document.querySelector("dialog input[type=checkbox]").click()`);
  await sleep(300);
  await click("Turn on flashing");
  await until("Read ECU…", 30, () => enabled("Read ECU…"));
  await stop();
  const again = await start(command);
  const on = (await again.ask("ping")).engine;
  check("flashing is on, also after a restart", on?.flash_program_problem === null && on.own_program && on.driver_problem === null, on);
  await again.click("Flash");
  await again.picture("flash");
  await again.click("Turn off");
  await until("flashing to be off", 30, async () => (await again.ask("ping")).engine.flash_program_problem?.turn_on);
  check("and it can be turned off", await again.enabled("Turn on flashing…"), await again.text());
} catch (err) {
  console.log(`FAIL ${err.stack}\nThe app said:\n${said}`);
  failed = true;
} finally {
  await stop();
  rmSync(work, { recursive: true, force: true, maxRetries: 5 });
}
process.exit(failed ? 1 : 0);
