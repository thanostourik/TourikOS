const childProcess = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");

const IDLE_MS = 600000;
const WATCH_MS = 1000;
const START_MS = 10000;
const HEAP_MB = 2048;
const LOCKED = 75;
const PLAIN_OPTIONS = ["help", "all", "version", "init", "showConfig", "watch", "locale", "pretty", "diagnostics",
  "extendedDiagnostics", "listFiles", "listFilesOnly", "explainFiles", "listEmittedFiles", "traceResolution",
  "generateTrace", "generateCpuProfile"];

function plain(args) {
  const run = childProcess.spawnSync("tsc", args, {stdio: "inherit"});
  if (run.error?.code === "ENOENT") {
    process.stderr.write("tourikos-tsc: no tsc on PATH\n");
    process.exit(127);
  }
  if (run.error) throw run.error;
  process.exit(run.status ?? 128 + os.constants.signals[run.signal]);
}

function packageAt(folder) {
  try {
    const real = fs.realpathSync(folder);
    const name = JSON.parse(fs.readFileSync(path.join(real, "package.json"), "utf8")).name;
    return name === "typescript" ? real : undefined;
  } catch {
    return undefined;
  }
}

function executable(file) {
  try {
    fs.accessSync(file, fs.constants.X_OK);
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
}

function client(args) {
  const tsc = (process.env.PATH ?? "").split(":").map((folder) => path.resolve(folder, "tsc")).find(executable);
  const typescript = tsc && [path.dirname(path.dirname(fs.realpathSync(tsc))), path.join(path.dirname(tsc), "..",
    "typescript")].map(packageAt).find(Boolean);
  if (!typescript) return plain(args);
  const folder = `/run/user/${process.getuid()}/tourikos/tsc`;
  const name = crypto.createHash("sha256").update(JSON.stringify([process.cwd(), typescript, args])).digest("hex");
  const base = `${folder}/${name.slice(0, 16)}`;
  try {
    fs.mkdirSync(folder, {recursive: true, mode: 0o700});
  } catch {
    return plain(args);
  }
  const began = Date.now();
  let starter;
  const ask = () => {
    const chunks = [];
    let connected = false;
    const socket = net.connect(`${base}.sock`, () => (connected = true));
    socket.on("data", (chunk) => chunks.push(chunk));
    socket.on("error", () => {});
    socket.on("close", () => {
      if (connected) return answer(Buffer.concat(chunks), args);
      const ended = starter && (starter.exitCode !== null || starter.signalCode !== null);
      if (Date.now() - began > START_MS || (ended && starter.exitCode !== LOCKED)) return plain(args);
      // LOCKED: another server holds the lock. It listens soon, or it is ending and the next start gets the lock
      if (!starter || ended) starter = start(base, typescript, args);
      setTimeout(ask, 20);
    });
  };
  ask();
}

// The first line of an answer names its kind: "checked <exit code> <bytes>" before tsc's lines, or "plain"
function answer(reply, args) {
  const head = reply.subarray(0, reply.indexOf("\n") + 1);
  const [kind, exit, bytes] = head.toString().trimEnd().split(" ");
  const lines = reply.subarray(head.length);
  if (kind !== "checked" || lines.length !== Number(bytes)) return plain(args);
  process.stdout.write(lines, () => process.exit(Number(exit)));
}

// The server holds a lock on its log for as long as it lives, so one server at most runs for a socket
function start(base, typescript, args) {
  const {O_WRONLY, O_CREAT, O_APPEND} = fs.constants;
  const log = fs.openSync(`${base}.log`, O_WRONLY | O_CREAT | O_APPEND);
  const starter = childProcess.spawn("/usr/bin/flock", ["--nonblock", "--no-fork", "--conflict-exit-code", LOCKED,
    `${base}.log`, process.execPath, "--expose-gc", `--max-old-space-size=${HEAP_MB}`, __filename, "--serve", base,
    typescript, ...args], {detached: true, stdio: ["ignore", log, log]});
  fs.closeSync(log);
  return starter;
}

function stampOf(file) {
  try {
    const stat = fs.statSync(file, {bigint: true});
    return `${stat.ino}:${stat.size}:${stat.mtimeNs}:${stat.ctimeNs}`;
  } catch {
    return undefined;
  }
}

function serve(base, typescript, args) {
  const ts = require(typescript);
  const folder = process.cwd();
  const socketPath = `${base}.sock`;
  const loaded = [path.join(typescript, "package.json"), __filename];
  const loadedStamps = loaded.map(stampOf);
  const commandLine = ts.parseCommandLine(args);
  const asksPlain = (options) => PLAIN_OPTIONS.some((option) => options[option]);
  const argsAskPlain = commandLine.errors.length > 0 || commandLine.fileNames.length > 0 ||
    asksPlain(commandLine.options) || args.some((arg) => arg.startsWith("@"));
  // What TypeScript asks the file system while it resolves imports and checks
  const QUESTIONS = ["fileExists", "directoryExists", "realpath", "getDirectories", "readFile"];
  const comparable = (told) => (Array.isArray(told) ? told.join("\n") : told);
  const nothingAsked = () => Object.fromEntries(QUESTIONS.map((question) => [question, new Map()]));
  let kept = {};

  const recording = {...ts.sys};
  for (const question of QUESTIONS) {
    recording[question] = (name) => {
      const told = ts.sys[question](name);
      const asked = kept.asked[question];
      const answer = comparable(told);
      // a second answer that differs from the first compares equal to nothing: the next request builds anew,
      // also when the file system is back at the first answer by then
      asked.set(name, asked.has(name) && asked.get(name) !== answer ? Symbol("changed") : answer);
      return told;
    };
  }

  const sameAnswers = () => QUESTIONS.every((question) => {
    for (const [name, answer] of kept.asked[question]) if (comparable(ts.sys[question](name)) !== answer) return false;
    return true;
  });

  const cachingHost = (options) => {
    const host = ts.createIncrementalCompilerHost(options, recording);
    const read = host.readFile;
    const parse = host.getSourceFile;
    host.getSourceFile = (fileName, languageVersion, onError, shouldCreateNewSourceFile) => {
      const settings = typeof languageVersion === "object"
        ? [languageVersion.languageVersion, languageVersion.impliedNodeFormat, languageVersion.jsDocParsingMode].join()
        : String(languageVersion);
      const key = `${fileName}|${settings}`;
      const stamp = stampOf(fileName);
      const hit = kept.parsed.get(key);
      if (stamp && hit?.stamp === stamp && !shouldCreateNewSourceFile) return hit.sourceFile;
      // a source file's text is no kept answer: its stamp tells that it changed. The host must not keep the text
      // either, or a package.json that is a source file too would never be read for an import
      host.readFile = ts.sys.readFile;
      const sourceFile = parse(fileName, languageVersion, onError, shouldCreateNewSourceFile);
      host.readFile = read;
      if (sourceFile && stamp) kept.parsed.set(key, {stamp, sourceFile});
      else kept.parsed.delete(key);
      return sourceFile;
    };
    return host;
  };

  const configPath = () => {
    if (!commandLine.options.project) return ts.findConfigFile(folder, ts.sys.fileExists);
    const project = path.resolve(commandLine.options.project);
    return ts.sys.directoryExists(project) ? path.join(project, "tsconfig.json") : project;
  };

  const check = () => {
    const config = configPath();
    if (!config || !ts.sys.fileExists(config)) return undefined;
    const lines = [];
    const system = {...ts.sys, write: (text) => lines.push(text)};
    const report = ts.createDiagnosticReporter(system, false);
    const parsed = ts.getParsedCommandLineOfConfigFile(config, commandLine.options,
      {...ts.sys, onUnRecoverableConfigFileDiagnostic: report});
    if (!parsed) return {exit: 1, text: lines.join("")};
    if (!parsed.options.noEmit || asksPlain(parsed.options)) return undefined;
    const options = JSON.stringify(parsed.options, (key, value) => (key === "configFile" ? undefined : value));
    // an option can change how a file is parsed, and the key of a parsed file doesn't hold every such option
    if (options !== kept.options) kept = {options, parsed: new Map(), asked: nothingAsked()};
    // No watcher tells that a file appeared where an import failed to resolve, or that a package.json now sends an
    // import elsewhere. While the file system answers as it did, TypeScript resolves no import again. After any other
    // answer the program is built and checked anew, because the builder can miss an import that moved.
    else if (!sameAnswers()) kept = {options, parsed: kept.parsed, asked: nothingAsked()};
    const anew = !kept.program;
    kept.program = ts.createEmitAndSemanticDiagnosticsBuilderProgram(parsed.fileNames, parsed.options,
      cachingHost(parsed.options), kept.program, ts.getConfigFileParsingDiagnostics(parsed), parsed.projectReferences);
    const exit = ts.emitFilesAndReportErrorsAndGetExitStatus(kept.program, report, undefined, undefined, () => {});
    // a second copy of a package is in the program as a wrapper around the file that was parsed for it
    const used = new Set(kept.program.getProgram().getSourceFiles()
      .map((file) => file.redirectInfo?.unredirected ?? file));
    for (const [key, hit] of kept.parsed) if (!used.has(hit.sourceFile)) kept.parsed.delete(key);
    return {exit, text: lines.join(""), anew};
  };

  let open = 0;
  let stopping = false;
  let lastRequest = Date.now();
  const log = (text) => console.log(`${new Date().toISOString()} ${text}`);
  const stop = (reason) => {
    log(`ends: ${reason}`);
    fs.rmSync(socketPath, {force: true});
    stopping = true;
    if (open === 0) process.exit(0);
  };

  const server = net.createServer((socket) => {
    open += 1;
    lastRequest = Date.now();
    socket.on("error", () => {});
    socket.on("close", () => {
      open -= 1;
      if (stopping && open === 0) process.exit(0);
    });
    if (stopping) return socket.end("plain\n");
    if (loaded.some((file, index) => stampOf(file) !== loadedStamps[index])) {
      socket.end("plain\n");
      return stop("the TypeScript package or this script changed");
    }
    if (argsAskPlain) {
      socket.end("plain\n");
      return stop("the arguments ask for plain tsc");
    }
    const started = performance.now();
    const result = check();
    socket.end(result ? `checked ${result.exit} ${Buffer.byteLength(result.text)}\n${result.text}` : "plain\n",
      () => global.gc());
    const memory = process.memoryUsage();
    log(`${result ? `exit ${result.exit}` : "plain tsc"} in ${(performance.now() - started).toFixed(0)} ms, ${
      result?.anew ? "every file checked, " : ""}rss ${(memory.rss / 1048576).toFixed(0)} MB, heap ${
      (memory.heapUsed / 1048576).toFixed(0)} MB`);
  });
  fs.truncateSync(`${base}.log`);
  // a killed server left its socket
  fs.rmSync(socketPath, {force: true});
  server.listen(socketPath, () => {
    log(`listens: typescript ${ts.version}, node ${process.version}, in ${folder}: tsc ${args.join(" ")}`);
    setInterval(() => {
      if (stopping) return;
      if (!fs.existsSync(folder)) stop("the folder is gone");
      else if (Date.now() - lastRequest > IDLE_MS) stop("no request for 10 minutes");
    }, WATCH_MS);
  });
}

if (process.argv[2] === "--serve") serve(...process.argv.slice(3, 5), process.argv.slice(5));
else client(process.argv.slice(2));
