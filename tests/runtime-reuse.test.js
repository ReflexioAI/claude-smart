"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const cache = require("../plugin/scripts/dashboard-cache");
const { reusePreparedRuntime } = require("../bin/claude-smart");

test("registered Claude runtime discovery respects source metadata and native shims", t => {
  const {spawnSync} = require("node:child_process");
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "registered runtime λ "));
  t.after(() => fs.rmSync(root, {recursive:true, force:true}));
  const bin = path.join(root, "tools with spaces");
  fs.mkdirSync(bin);
  const windows = process.platform === "win32";
  const relay = "if(JSON.stringify(process.argv.slice(1))!==JSON.stringify(['plugin','list','--json']))process.exit(91);const fs=require('node:fs');process.stdout.write(fs.readFileSync(process.env.USERPROFILE+'/inventory.json'));process.exit(fs.existsSync(process.env.USERPROFILE+'/exit-nonzero')?1:0)";
  fs.writeFileSync(path.join(bin, windows ? "claude.cmd" : "claude"), windows
    ? `@echo off\r\n"${process.execPath}" -e "${relay}" %*\r\n`
    : '#!/bin/sh\n[ "$#" -eq 3 ] && [ "$1" = plugin ] && [ "$2" = list ] && [ "$3" = --json ] || exit 91\ncat "$HOME/inventory.json"\n[ ! -f "$HOME/exit-nonzero" ]\n', {mode:0o700});
  fs.mkdirSync(path.join(root,"shadow directory",windows ? "claude.exe" : "claude"), {recursive:true});
  fs.mkdirSync(path.join(root,"shadow file"));
  fs.writeFileSync(path.join(root,"shadow file","claude"), "not executable", {mode:0o600});
  const cacheRoot = path.join(root, "registered cache");
  const folder = path.join(root, "source folder λ");
  for (const source of [cacheRoot, folder]) {
    fs.mkdirSync(path.join(source, "scripts"), {recursive:true});
    fs.writeFileSync(path.join(source, "scripts/backend-service.sh"), "owned sentinel");
  }
  const record = {id:"claude-smart@reflexioai", installPath:cacheRoot};
  const cases = [
    {data:[record], expected:[cacheRoot]},
    {data:[{...record, readFromFolder:folder, errors:[]}], expected:[folder]},
    {data:[{...record, readFromFolder:path.join(root, "missing")}], expected:[]},
    {raw:"{bad JSON", expected:[]},
    {data:[null, 42, "invalid", record], expected:[cacheRoot]},
    {data:[{...record,id:"another@marketplace"}], expected:[]},
    {data:[{...record,errors:["unavailable"]}], expected:[]},
    {data:[record], nonzero:true, expected:[]},
    {data:[{...record,installPath:"relative/source"}], expected:[]},
    {data:[{...record,errors:{message:"invalid"}}], expected:[]},
    {data:[{...record,readFromFolder:null}], expected:[]},
    {data:[record], shadow:"shadow directory", expected:[cacheRoot]},
    {data:[record],shadow:"shadow file",expected:[cacheRoot]},
  ];
  fs.writeFileSync(path.join(root, "cases.json"), JSON.stringify(cases));
  const script = `
const fs=require('node:fs'),path=require('node:path');
const root=process.env.HOME,owner=require(process.argv[1]);
const basePath=process.env.PATH;
const result=[];
for(const item of JSON.parse(fs.readFileSync(path.join(root,'cases.json'),'utf8'))) {
  process.env.PATH=item.shadow ? path.join(root,item.shadow)+path.delimiter+basePath : basePath;
  fs.writeFileSync(path.join(root,'inventory.json'),item.raw ?? JSON.stringify(item.data));
  const exit=path.join(root,'exit-nonzero');
  if(item.nonzero) fs.writeFileSync(exit,''); else fs.rmSync(exit,{force:true});
  result.push(owner.installedPluginRoots());
}
process.stdout.write(JSON.stringify(result));`;
  const env = {...process.env, HOME:root, USERPROFILE:root,
    CLAUDE_CONFIG_DIR:path.join(root,".claude"), CODEX_HOME:path.join(root,".codex"),
    XDG_CONFIG_HOME:path.join(root,"xdg"), PATH:bin+path.delimiter+process.env.PATH};
  delete env.NODE_OPTIONS;
  const result = spawnSync(process.execPath, ["-e", script, path.resolve(__dirname,"../bin/claude-smart.js")],
    {env,encoding:"utf8",timeout:20000});
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(JSON.parse(result.stdout), cases.map(item => item.expected));
  for (const source of [cacheRoot, folder])
    assert.equal(fs.readFileSync(path.join(source,"scripts/backend-service.sh"),"utf8"),"owned sentinel");
});

test("an installed hook launcher survives replacement of the private Node", t => {
  const { spawnSync } = require("node:child_process");
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "hook launcher λ "));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const script = `
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const { pinHookNode } = require(process.argv[1]);
const owner = path.join(process.env.USERPROFILE, ".claude-smart", "node");
const current = path.join(owner, "current");
const name = process.platform === "win32" ? "node.exe" : "node";
const mutable = path.join(current, ...(process.platform === "win32" ? [] : ["bin"]), name);
fs.mkdirSync(path.dirname(mutable), { recursive: true });
fs.copyFileSync(process.execPath, mutable, fs.constants.COPYFILE_FICLONE);
// The Homebrew build uses a relative sibling libnode dylib.
if (process.platform === "darwin") {
  const lib = path.resolve(fs.realpathSync(process.execPath), "../../lib");
  if (fs.existsSync(lib)) {
    for (const entry of fs.readdirSync(lib).filter(entry => /^libnode[.].*[.]dylib$/.test(entry))) {
      const to = path.join(current, "lib", entry);
      fs.mkdirSync(path.dirname(to), { recursive: true });
      fs.copyFileSync(path.join(lib, entry), to, fs.constants.COPYFILE_FICLONE);
    }
  }
}
const escape = path.join(current, "escape");
if (process.platform === "win32") {
  const outside = path.join(owner, "outside");
  fs.mkdirSync(outside);
  fs.symlinkSync(outside, escape, "junction");
} else {
  fs.mkdirSync(path.join(current, "deep"));
  fs.mkdirSync(path.join(current, "real"));
  fs.writeFileSync(path.join(current, "outside"), "inside");
  fs.writeFileSync(path.join(owner, "outside"), "outside");
  fs.symlinkSync("../real", path.join(current, "deep", "hop"));
  fs.symlinkSync("deep/hop/../../outside", escape);
}
assert.throws(() => pinHookNode(mutable), /link outside/);
fs.unlinkSync(escape);
fs.writeFileSync(path.join(current, "sibling"), "also part of the snapshot");
// A strict umask at copy time must not change the directory modes the
// snapshot digest covers.
if (process.platform !== "win32") {
  for (const directory of [path.dirname(mutable), path.join(current, "deep"), path.join(current, "real")])
    fs.chmodSync(directory, 0o755);
  process.umask(0o077);
}
const pinned = pinHookNode(mutable);
const launchers = path.join(fs.realpathSync.native(owner), "launchers");
assert.ok(pinned.startsWith(launchers + path.sep));
assert.equal(pinHookNode(mutable), pinned);
assert.throws(() => pinHookNode(process.execPath), /outside the private Node distribution/);
fs.renameSync(current, path.join(owner, "previous"));
fs.mkdirSync(path.dirname(mutable), { recursive: true });
fs.writeFileSync(mutable, "unrelated later Node");
const launched = spawnSync(pinned, ["-p", "process.version"], { encoding: "utf8", timeout: 10000 });
assert.equal(launched.status, 0, launched.stderr);
assert.equal(launched.stdout.trim(), process.version);

fs.rmSync(current, { recursive: true });
fs.renameSync(path.join(owner, "previous"), current);
if (process.platform !== "win32") {
  const snapshot = path.join(launchers, fs.readdirSync(launchers)[0]);
  const sibling = path.join(snapshot, "sibling");
  const mode = fs.statSync(sibling).mode & 0o777;
  fs.chmodSync(sibling, mode ^ 0o100);
  assert.throws(() => pinHookNode(mutable), /does not match/);
  fs.chmodSync(sibling, mode);
}
fs.chmodSync(pinned, 0o700);
fs.writeFileSync(pinned, "bad cached executable");
assert.throws(() => pinHookNode(mutable), /does not match/);
assert.equal(fs.readFileSync(pinned, "utf8"), "bad cached executable");
assert.equal(fs.readdirSync(path.join(owner, "launchers")).length, 1);
`;
  const env = { ...process.env, HOME: root, USERPROFILE: root };
  delete env.NODE_OPTIONS;
  const result = spawnSync(
    process.execPath,
    ["-e", script, path.resolve(__dirname, "../bin/claude-smart.js")],
    { env, encoding: "utf8", timeout: 30000 },
  );
  assert.equal(result.status, 0, result.stderr || result.error?.message);
});

function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "runtime-reuse-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  for (const name of ["old", "new"]) {
    const dashboard = path.join(root, name, "dashboard");
    fs.mkdirSync(dashboard, { recursive: true });
    fs.writeFileSync(path.join(dashboard, "package.json"), "{}");
    fs.writeFileSync(path.join(dashboard, "page.tsx"), "original");
  }
  const dashboard = path.join(root, "old", "dashboard");
  fs.mkdirSync(path.join(dashboard, "node_modules", "next", "dist", "bin"), { recursive: true });
  fs.writeFileSync(path.join(dashboard, "node_modules", "next", "dist", "bin", "next"), "next");
  fs.writeFileSync(path.join(dashboard, "node_modules", "next", "package.json"), "{}");
  fs.mkdirSync(path.join(dashboard, ".next"));
  fs.writeFileSync(path.join(dashboard, ".next", "BUILD_ID"), "built");
  fs.writeFileSync(path.join(dashboard, ".next", "required-server-files.json"), "{}");
  cache.record(dashboard);
  return root;
}

test("compatible dashboard reuse preserves an independent rollback copy", t => {
  const root = fixture(t);
  reusePreparedRuntime(path.join(root, "old"), path.join(root, "new"));
  const current = path.join(root, "new", "dashboard");
  assert.ok(cache.reusable(current));
  fs.writeFileSync(path.join(current, ".next", "BUILD_ID"), "changed");
  assert.equal(fs.readFileSync(path.join(root, "old", "dashboard", ".next", "BUILD_ID"), "utf8"), "built");
});

test("source, runtime, public inputs and missing artifacts invalidate the build", t => {
  const root = fixture(t), dashboard = path.join(root, "old", "dashboard");
  assert.equal(cache.reusable(dashboard, "another-node"), false);
  const original = process.env.NEXT_PUBLIC_REUSE_TEST;
  try {
    process.env.NEXT_PUBLIC_REUSE_TEST = "changed";
    assert.equal(cache.reusable(dashboard), false);
  } finally {
    if (original === undefined) delete process.env.NEXT_PUBLIC_REUSE_TEST;
    else process.env.NEXT_PUBLIC_REUSE_TEST = original;
  }
  fs.writeFileSync(path.join(dashboard, "page.tsx"), "new code");
  assert.equal(cache.reusable(dashboard), false);
  reusePreparedRuntime(path.join(root, "old"), path.join(root, "new"));
  assert.equal(fs.existsSync(path.join(root, "new", "dashboard", ".next")), false);
  cache.record(dashboard);
  fs.unlinkSync(path.join(dashboard, ".next", "BUILD_ID"));
  assert.equal(cache.reusable(dashboard), false);
});

test("Python console script relocation modifies only the independent clone", {skip:process.platform === "win32"}, t => {
  const root = fixture(t), old = path.join(root, "old", ".venv");
  fs.mkdirSync(path.join(old, "bin"), { recursive:true });
  fs.writeFileSync(path.join(old, "bin", "tool"), `#!${old}/bin/python\n`);
  reusePreparedRuntime(path.join(root, "old"), path.join(root, "new"));
  const target = path.join(root, "new", ".venv");
  assert.equal(fs.readFileSync(path.join(target, "bin", "tool"), "utf8"), `#!${target}/bin/python\n`);
  assert.equal(fs.readFileSync(path.join(old, "bin", "tool"), "utf8"), `#!${old}/bin/python\n`);
});

test("a cloned Python environment runs from its new prefix", {skip:process.platform === "win32"}, t => {
  const {spawnSync} = require("node:child_process");
  const root = fixture(t), previous = path.join(root, "old", ".venv");
  const made = spawnSync("python3", ["-m", "venv", "--without-pip", previous], {encoding:"utf8"});
  assert.equal(made.status, 0, made.stderr);
  reusePreparedRuntime(path.join(root, "old"), path.join(root, "new"));
  const target = path.join(root, "new", ".venv");
  fs.rmSync(previous, {recursive:true, force:true});
  const checked = spawnSync(path.join(target,"bin","python3"), ["-c", "import os,sys; print(os.path.realpath(sys.prefix))"], {encoding:"utf8"});
  assert.equal(checked.status, 0, checked.stderr);
  assert.equal(checked.stdout.trim(), fs.realpathSync(target));
});

test("npx and private Node versions may differ without defeating artifact reuse", t => {
  const root = fixture(t), old = path.join(root, "old", "dashboard");
  cache.record(old, "private-node-version");
  reusePreparedRuntime(path.join(root, "old"), path.join(root, "new"));
  const current = path.join(root, "new", "dashboard");
  assert.equal(cache.reusable(current, "private-node-version"), true);
  assert.equal(cache.reusable(current, "another-node-version"), false);
});

test("Next-generated root files do not prevent reuse from a packaged reinstall", t => {
  const root = fixture(t), old = path.join(root, "old", "dashboard");
  fs.writeFileSync(path.join(old, "next-env.d.ts"), "generated next types");
  fs.writeFileSync(path.join(old, "tsconfig.tsbuildinfo"), "generated build state");
  cache.record(old);
  reusePreparedRuntime(path.join(root, "old"), path.join(root, "new"));
  assert.ok(cache.reusable(path.join(root, "new", "dashboard")));
});

test("relative executables survive removal of the rollback source", {skip:process.platform === "win32"}, t => {
  const root = fixture(t), previous = path.join(root, "old");
  fs.mkdirSync(path.join(previous, "dashboard", "node_modules", ".bin"));
  fs.symlinkSync("../next/dist/bin/next", path.join(previous, "dashboard", "node_modules", ".bin", "next"));
  fs.mkdirSync(path.join(previous, ".venv", "bin"), {recursive:true});
  fs.writeFileSync(path.join(previous, ".venv", "bin", "python"), "interpreter");
  fs.symlinkSync("python", path.join(previous, ".venv", "bin", "python3"));
  reusePreparedRuntime(previous, path.join(root, "new"));
  fs.rmSync(previous, {recursive:true, force:true});
  assert.equal(fs.readFileSync(path.join(root, "new", "dashboard", "node_modules", ".bin", "next"), "utf8"), "next");
  assert.equal(fs.readFileSync(path.join(root, "new", ".venv", "bin", "python3"), "utf8"), "interpreter");
});

test("private Node archive preparation leaves current intact until tools are complete", async t => {
  const { spawn, spawnSync } = require("node:child_process");
  const { once } = require("node:events");
  const { setTimeout: delay } = require("node:timers/promises");
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "private node λ "));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const windows = process.platform === "win32";
  const osName = windows ? "win" : process.platform;
  const arch = windows ? "x64" : osName === "darwin" ? "arm64" : process.arch;
  const stem = `node-v26.0.0-${osName}-${arch}`;
  const archive = path.join(root, `${stem}.${windows ? "zip" : "tar.gz"}`);
  const source = path.join(root, stem);
  const tools = windows ? source : path.join(source, "bin");
  fs.mkdirSync(tools, { recursive: true });
  const executable = windows ? "node.exe" : "node";
  const packageManager = windows ? "npm.cmd" : "npm";
  fs.writeFileSync(path.join(tools, executable), "candidate node", { mode: 0o700 });
  if (windows) fs.writeFileSync(path.join(tools, "npm"), "POSIX npm launcher");
  const home = path.join(root, "account");
  const nodeRoot = path.join(home, ".claude-smart", "node");
  const current = path.join(nodeRoot, "current");
  fs.mkdirSync(current, { recursive: true });
  fs.writeFileSync(path.join(current, "old"), "predecessor");
  const script = `
    const fs = require("node:fs");
    const { EventEmitter } = require("node:events");
    const { Readable } = require("node:stream");
    const path = require("node:path");
    const crypto = require("node:crypto");
    const [archive, installer] = process.argv.slice(1);
    const contents = fs.readFileSync(archive);
    const hash = crypto.createHash("sha256").update(contents).digest("hex");
    require("node:https").get = (url, callback) => {
      const request = new EventEmitter();
      request.setTimeout = () => {};
      queueMicrotask(() => {
        const response = Readable.from([url.endsWith("SHASUMS256.txt")
          ? Buffer.from(hash + "  " + path.basename(archive) + "\\n") : contents]);
        response.statusCode = 200;
        callback(response);
      });
      return request;
    };
    require(installer).ensurePrivateNode()
      .then(tools => console.log(JSON.stringify(tools)))
      .catch(error => { console.error(error.message); process.exitCode = 1; });
  `;
  const args = ["-e", script, archive, require.resolve("../bin/claude-smart")];
  const env = {
    ...process.env, HOME: home, USERPROFILE: home,
    CLAUDE_SMART_TEST_ARCH: arch, CLAUDE_SMART_TEST_RELEASE: "23.0.0",
  };
  function install() {
    const build = spawnSync("tar", windows
      ? ["-a", "-cf", path.basename(archive), stem] : ["-czf", path.basename(archive), stem],
    { cwd: root, encoding: "utf8" });
    assert.equal(build.status, 0, build.stderr || build.error);
    return spawnSync(process.execPath, args, { cwd: root, env, encoding: "utf8", timeout: 30_000 });
  }

  const rejected = install();
  assert.equal(rejected.status, 1, rejected.stderr || rejected.error);
  assert.match(rejected.stderr, /verified Node.js archive .* is missing executable node or npm/);
  assert.equal(fs.readFileSync(path.join(current, "old"), "utf8"), "predecessor");
  assert.deepEqual(fs.readdirSync(nodeRoot), ["current"]);

  if (!windows) {
    const fixtureBin = path.join(root, "fixture bin");
    fs.mkdirSync(fixtureBin);
    fs.writeFileSync(path.join(fixtureBin, "tar"),
      '#!/bin/sh\n: > "$FIXTURE_EXTRACTOR_STARTED"\nexec /bin/sleep 60\n', { mode: 0o700 });
    const marker = path.join(root, "extractor entered");
    const interrupted = spawn(process.execPath, args, {
      cwd: root, stdio: "ignore",
      env: { ...env, PATH: fixtureBin + path.delimiter + env.PATH, FIXTURE_EXTRACTOR_STARTED: marker },
    });
    t.after(() => {
      if (interrupted.exitCode === null && interrupted.signalCode === null) interrupted.kill();
    });
    const exited = once(interrupted, "exit", { signal: AbortSignal.timeout(10_000) });
    const deadline = Date.now() + 5000;
    while (!fs.existsSync(marker) && Date.now() < deadline && interrupted.exitCode === null)
      await delay(20);
    assert.ok(fs.existsSync(marker), "the extractor must start before SIGINT");
    interrupted.kill("SIGINT");
    assert.deepEqual(await exited, [130, null]);
    assert.equal(fs.readFileSync(path.join(current, "old"), "utf8"), "predecessor");
    assert.deepEqual(fs.readdirSync(nodeRoot), ["current"]);
  }

  fs.writeFileSync(path.join(tools, packageManager), "candidate npm", { mode: 0o700 });
  const accepted = install();
  assert.equal(accepted.status, 0, accepted.stderr || accepted.error);
  const selected = JSON.parse(accepted.stdout.trim());
  assert.equal(fs.readFileSync(selected.node, "utf8"), "candidate node");
  assert.equal(fs.readFileSync(selected.npm, "utf8"), "candidate npm");
  assert.equal(fs.existsSync(path.join(current, "old")), false);
  assert.deepEqual(fs.readdirSync(nodeRoot), ["current"]);
});

test("settings failure detail keeps status and fixed messages, never stderr values", () => {
  const { SETTINGS_OWNER_MESSAGES, settingsFailureDetail } = require("../bin/claude-smart");
  const secret = "sk-live-do-not-log";
  const traceback = [
    "Traceback (most recent call last):",
    `  File "env_config.py", line 1, in <module>`,
    `    update(${JSON.stringify(secret)})`,
    `ValueError: invalid value ${secret}`,
  ].join("\n");
  assert.equal(settingsFailureDetail({ code: 1, stderr: traceback }), "exit 1, Python ValueError");
  assert.equal(
    settingsFailureDetail({ code: 1, stderr: `Traceback (most recent call last):\n${secret} spilled: x` }),
    "exit 1, Python traceback",
  );
  // A multiline message can end in an identifier-shaped value.
  assert.equal(
    settingsFailureDetail({ code: 1, stderr: `Traceback (most recent call last):\nValueError: bad value\nskLiveToken123` }),
    "exit 1, Python ValueError",
  );
  assert.equal(
    settingsFailureDetail({ code: 1, stderr: "Traceback (most recent call last):\nskLiveToken123" }),
    "exit 1, Python traceback",
  );
  const fixed = "Cannot update settings; check file access and single-line UTF-8 values.";
  assert.equal(settingsFailureDetail({ code: 1, stderr: `noise\r\n${fixed}\r\n` }), `exit 1, ${fixed}`);
  assert.equal(
    settingsFailureDetail({ code: 2, stderr: `error: https://user:${secret}@index.example/simple failed` }),
    "exit 2",
  );
  assert.equal(settingsFailureDetail({ code: null, signal: "SIGKILL", stderr: "" }), "signal SIGKILL");
  // A long traceback's tail may have lost the header.
  assert.equal(
    settingsFailureDetail({ code: 1, stderr: "  frame\nModuleNotFoundError: x", traceback: true }),
    "exit 1, Python ModuleNotFoundError",
  );
  assert.equal(settingsFailureDetail({ code: 1, launchError: "ENOENT" }), "could not start (ENOENT)");
  assert.equal(settingsFailureDetail({ code: 1, launchError: secret }), "could not start (launch error)");
  // The allowlist must name messages the settings owner actually prints.
  const owner = fs.readFileSync(path.join(__dirname, "../plugin/src/claude_smart/env_config.py"), "utf8");
  for (const message of SETTINGS_OWNER_MESSAGES) assert.ok(owner.includes(JSON.stringify(message)), message);
});
