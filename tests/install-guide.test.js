"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const { configure, parseOptions, describe, validateManagedUrl } = require("../bin/install-guide");
// Contracts supply intentional caller overrides in dedicated child processes.
const learningKeys = [
  "CLAUDE_SMART_LEARNING_MODEL",
  "CLAUDE_SMART_LEARNING_PROVIDER",
  "CLAUDE_SMART_USE_LOCAL_CLI",
  "CLAUDE_SMART_CLI_PATH",
];
const callerLearning = new Map(learningKeys.map((key) => [key, process.env[key]]));
for (const key of learningKeys) delete process.env[key];
test.after(() => {
  for (const [key, value] of callerLearning) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
});
const inventory = [
  { host: "claude-code", available: true, installed: true },
  { host: "codex", available: true, installed: false },
  { host: "opencode", available: false, installed: false },
];
const neverAsk = () => {
  throw new Error("Unexpected prompt");
};

test("explicit multi-agent install requires a provider and deduplicates agents", async () => {
  const options = parseOptions(["--host", "codex,claude-code,codex", "--backend", "local"]);
  assert.deepEqual(options.hosts, ["codex", "claude-code"]);
  await assert.rejects(configure(options, inventory, {}, neverAsk, false), /--provider/);
  options.provider = "claude-code";
  const config = await configure(options, inventory, {}, neverAsk, false);
  assert.equal(config.provider, "claude-code");
  assert.match(describe(config), /Background learning: Claude Code CLI/);
});

test("first unattended install cannot silently start local services", async () => {
  await assert.rejects(
    configure(parseOptions(["--host", "codex"]), inventory, {}, neverAsk, false),
    /--backend/,
  );
});

test("saved configuration survives integration changes and install order", async () => {
  const saved = { backend: "local", provider: "codex", readOnly: true, sharing: "global" };
  for (const host of ["claude-code", "codex"]) {
    const config = await configure(
      parseOptions(["--host", host]),
      inventory,
      saved,
      neverAsk,
      false,
    );
    assert.equal(config.provider, "codex");
    assert.equal(config.readOnly, true);
    assert.equal(config.sharing, "global");
  }
});

test("interactive choices use checkboxes for hosts and single selection for provider", async () => {
  const prompts = [];
  const ask = async (title, choices, options) => {
    prompts.push({ title, choices, options });
    if (title.startsWith("Which coding")) return ["claude-code", "codex"];
    if (title.startsWith("Where")) return "local";
    return "claude-code";
  };
  const config = await configure({}, inventory, {}, ask, true);
  assert.equal(config.provider, "claude-code");
  assert.equal(prompts[0].options.multiple, true);
  assert.deepEqual(prompts[0].options.selected, ["claude-code"]);
  assert.equal(prompts[0].choices[2].disabled, true);
  assert.deepEqual(
    prompts[2].choices.map((choice) => choice.value),
    ["claude-code", "codex"],
  );
});

test("managed mode needs a key, validates HTTPS and never asks for a local provider", async () => {
  const prompts = [];
  const ask = async (title) => {
    prompts.push(title);
    if (title.includes("endpoint")) return "https://managed.example/";
    if (title.includes("key")) return "secret-not-in-output";
    if (title.includes("Allow")) return "read-only";
    return "project";
  };
  const config = await configure(
    parseOptions(["--host", "codex", "--backend", "managed"]),
    inventory,
    {},
    ask,
    true,
  );
  assert.equal(config.provider, undefined);
  assert.equal(config.readOnly, true);
  assert.ok(!prompts.some((title) => title.includes("background learning")));
  assert.ok(!describe(config).includes(config.apiKey));
  await assert.rejects(
    configure(
      parseOptions(["--host", "codex", "--backend", "managed"]),
      inventory,
      {},
      neverAsk,
      false,
    ),
    /API key/,
  );
  for (const url of [
    "http://example.com",
    "https://user:pass@example.com",
    "https://example.com/?key=secret",
  ])
    assert.throws(() => validateManagedUrl(url));
});

test("provider can be an available agent without installing its integration", async () => {
  const config = await configure(
    parseOptions(["--host", "codex", "--backend", "local", "--provider", "claude-code"]),
    inventory,
    {},
    neverAsk,
    false,
  );
  assert.deepEqual(config.hosts, ["codex"]);
  assert.equal(config.provider, "claude-code");
  await assert.rejects(
    configure(
      parseOptions(["--host", "codex", "--backend", "local", "--provider", "opencode"]),
      inventory,
      {},
      neverAsk,
      false,
    ),
    /not available/,
  );
});

test("updates retain custom local settings and cloud-provider opt-out", async () => {
  const saved = {
    backend: "local",
    provider: "codex",
    url: "http://localhost:9090",
    apiKey: "local-key",
    cliPath: "/custom/cli",
    useLocalCli: "0",
  };
  const config = await configure(
    parseOptions(["--host", "codex"]),
    inventory,
    saved,
    neverAsk,
    false,
  );
  assert.equal(config.url, new URL(saved.url).href);
  assert.equal(config.apiKey, saved.apiKey);
  assert.equal(config.cliPath, saved.cliPath);
  assert.match(describe(config), /configured cloud LLM/);
  for (const overrides of [{ useLocalCli: "0" }, { cliPath: "/custom/cli" }]) {
    const config = await configure(
      parseOptions(["--host", "codex"]),
      inventory,
      { backend: "local", provider: "opencode", ...overrides },
      neverAsk,
      false,
    );
    assert.equal(config.provider, "opencode");
  }
  for (const url of ["http://[::1]:8071/", "http://0.0.0.0:8071/"]) {
    const config = await configure(
      parseOptions(["--host", "codex"]),
      inventory,
      { backend: "local", provider: "codex", url },
      neverAsk,
      false,
    );
    assert.equal(config.url, new URL(url).href);
  }
});

test("reselecting OpenCode preserves its saved learning executable", async () => {
  const saved = {
    backend: "local",
    provider: "opencode",
    cliPath: "/tools/custom-opencode",
    model: "provider/kept",
  };
  const config = await configure(
    parseOptions(["--host", "codex", "--provider", "opencode"]),
    inventory,
    saved,
    neverAsk,
    false,
  );
  assert.equal(config.cliPath, saved.cliPath);
  assert.equal(config.model, saved.model);
});

test("partial failures continue to the next integration and exit nonzero", () => {
  const script = `
    const {runGuide} = require('./bin/install-guide');
    runGuide('install', ['--host','claude-code,codex','--backend','local','--provider','codex'], {
      inventory: () => ${JSON.stringify(inventory)}, saved: () => ({}), save: () => console.log('SAVED'),
      runHost: async (_cmd, host) => { console.log('ATTEMPT '+host); return {code:host === 'claude-code' ? 1 : 0, log:'/tmp/detail.log'}; },
      finish: async () => console.log('SERVICES ONCE')
    }).catch(e => {console.error(e); process.exitCode=1;});`;
  const result = spawnSync(process.execPath, ["-e", script], { encoding: "utf8" });
  assert.equal(result.status, 1, result.stderr);
  assert.match(result.stdout, /ATTEMPT claude-code[\s\S]*ATTEMPT codex/);
  assert.match(result.stdout, /Claude Code: failed[\s\S]*Codex: installed/);
  assert.equal(result.stdout.match(/SERVICES ONCE/g).length, 1);
});

for (const fail of [false, true]) {
  test(
    "confirmed setup awaits publication before workers: " +
      (fail ? "refused" : "saved"),
    () => {
      const script = [
        "const {runGuide}=require('./bin/install-guide');",
        "runGuide('install',['--host','claude-code','--backend','local','--provider','codex'],{",
        "inventory:()=>" + JSON.stringify(inventory) + ",saved:()=>({}),",
        "save:async()=>{await new Promise(setImmediate);" +
          (fail ? "throw Error('SAVE_REFUSED');" : "console.log('SAVED');") +
          "},",
        "runHost:async()=>{console.log('HOST');return{code:0};},",
        "finish:async()=>{console.log('FINISH');return[];}",
        "}).catch(error=>{console.error(error.message);process.exitCode=1;});",
      ].join("\n");
      const result = spawnSync(process.execPath, ["-e", script], {
        encoding: "utf8",
      });
      assert.equal(result.status, fail ? 1 : 0, result.stderr);
      if (fail) {
        assert.match(result.stderr, /SAVE_REFUSED/);
        assert.doesNotMatch(result.stdout, /HOST|FINISH/);
      } else assert.match(result.stdout, /SAVED[\s\S]*HOST[\s\S]*FINISH/);
    },
  );
}

test("unattended uninstall requires explicit integrations and keeps configuration", () => {
  for (const args of [[], ["--host", "codex"]]) {
    const script = `
      const {runGuide} = require('./bin/install-guide');
      runGuide('uninstall', ${JSON.stringify(args)}, {
        inventory: () => ${JSON.stringify(inventory)}, save: () => {throw Error('must not save')},
        runHost: async () => ({code:0}), finish: async () => {}
      }).catch(e => {console.error(e.message); process.exitCode=1;});`;
    const result = spawnSync(process.execPath, ["-e", script], { encoding: "utf8" });
    assert.equal(result.status, args.length ? 0 : 1, result.stderr);
    if (args.length) assert.match(result.stdout, /Learned data: kept/);
  }
});

test("invalid arguments fail before configuration", () => {
  for (const args of [
    ["--host", "cursor"],
    ["--backend", "unknown"],
    ["--provider"],
    ["--local", "--global"],
  ])
    assert.throws(() => parseOptions(args));
});

test("local read-only configuration can resume learning interactively or explicitly", async () => {
  const saved = { backend: "local", provider: "codex", readOnly: true };
  const config = await configure(
    parseOptions(["--host", "codex", "--learn"]),
    inventory,
    saved,
    neverAsk,
    false,
  );
  assert.equal(config.readOnly, false);
  assert.throws(() => parseOptions(["--read-only", "--learn"]));
  const ask = async (title) =>
    title.startsWith("Where")
      ? "local"
      : title.startsWith("Which agent")
        ? "codex"
        : title.startsWith("Allow")
          ? "learn"
          : "project";
  assert.equal(
    (await configure(parseOptions(["--host", "codex"]), inventory, saved, ask, true)).readOnly,
    false,
  );
});

test("an existing OpenCode executable is offered even outside PATH", async () => {
  const config = await configure(
    { hosts: ["codex"], backend: "local", model: "provider/model", "read-only": false, sharing: "project" },
    inventory,
    { backend: "local", opencodePath: "/private/tools/opencode" },
    async (title, choices) => {
      assert.match(title, /^Which agent/);
      assert.ok(choices.some((choice) => choice.value === "opencode"));
      return "opencode";
    },
    true,
  );
  assert.equal(config.provider, "opencode");
});

test("interactive local setup offers an explicit model choice", async () => {
  const prompts = [];
  const ask = async (title, choices, options) => {
    prompts.push({ title, choices, options });
    if (title.startsWith("Which agent")) return "codex";
    if (title.startsWith("Which model")) return "custom";
    if (title.startsWith("Learning model ID")) return "test/codex-model";
    if (title.startsWith("Allow")) return "learn";
    return "project";
  };
  const config = await configure(
    parseOptions(["--host", "codex", "--backend", "local"]),
    inventory,
    {},
    ask,
    true,
  );
  assert.equal(config.model, "test/codex-model");
  const picker = prompts.find((prompt) => prompt.title.startsWith("Which model"));
  assert.deepEqual(
    picker.choices.map((choice) => choice.value),
    ["default", "custom"],
  );
  assert.equal(
    prompts.find((prompt) => prompt.title.startsWith("Learning model ID")).options.text,
    true,
  );
  assert.match(describe(config), /Learning model: test\/codex-model/);
});

test("interactive provider changes reset the previous agent's model", async () => {
  const ask = async (title, _choices, options) => {
    if (title.startsWith("Which agent")) return "claude-code";
    if (title.startsWith("Which model")) {
      assert.deepEqual(options.selected, ["default"]);
      return "default";
    }
    if (title.startsWith("Allow")) return "learn";
    return "project";
  };
  const config = await configure(
    parseOptions(["--host", "codex", "--backend", "local"]),
    inventory,
    { backend: "local", provider: "codex", model: "old-codex-model" },
    ask,
    true,
  );
  assert.equal(config.provider, "claude-code");
  assert.equal(config.model, "sonnet");
});

test("keeping existing Claude settings without a model delegates to the CLI", async () => {
  const agents = inventory.map((agent) => ({ ...agent, available: true }));
  for (const saved of [{ provider: "claude-code" }, { provider: "claude-code", model: "" }]) {
    const config = await configure(
      parseOptions(["--host", "claude-code", "--backend", "local"]),
      agents,
      saved,
      neverAsk,
      false,
    );
    assert.equal(config.model, "");
    assert.match(describe(config), /Provider-configured default/);
  }
});

test("learning defaults are Sonnet for Claude Code and provider defaults otherwise", async () => {
  for (const provider of ["claude-code", "codex", "opencode"]) {
    const agents = inventory.map((agent) => ({ ...agent, available: true }));
    const config = await configure(
      parseOptions(["--host", "codex", "--backend", "local", "--provider", provider]),
      agents,
      {},
      neverAsk,
      false,
    );
    assert.equal(config.model, provider === "claude-code" ? "sonnet" : "");
    assert.match(
      describe(config),
      provider === "claude-code" ? /Sonnet alias/ : /Provider-configured default/,
    );
    assert.match(describe(config), /Model version: not reported/);
    const explicit = await configure(
      parseOptions([
        "--host",
        "codex",
        "--backend",
        "local",
        "--provider",
        provider,
        "--model",
        "specific-model",
      ]),
      agents,
      {},
      neverAsk,
      false,
    );
    assert.equal(explicit.model, "specific-model");
  }
});

test("OpenCode setup saves explicit and default-model variant references", async () => {
  const agents = inventory.map((agent) => ({ ...agent, available: true }));
  const options = (provider, model) => parseOptions([
    "--host", "codex", "--backend", "local", "--provider", provider, "--model", model,
  ]);
  for (const model of ["provider/model#high", "#high"]) {
    const config = await configure(options("opencode", model), agents, {}, neverAsk, false);
    assert.equal(config.model, model);
  }
  // The prepared SDK owns target grammar. The guide preserves opaque model
  // IDs for that validator instead of enforcing a second provider regex.
  for (const [provider, model] of [["opencode", "opaque model"], ["codex", "#high"]]) {
    const config = await configure(options(provider, model), agents, {}, neverAsk, false);
    assert.equal(config.model, model);
  }
});

test("provider version probes are bounded and reject failed or unsafe output", () => {
  const script = `
    const cp = require('node:child_process');
    let result = {status:0,stdout:'2.0.0 (Claude Code)'};
    let calls = 0;
    cp.spawnSync = (_cmd,args,options) => {
      calls++;
      require('node:assert/strict').deepEqual(args,['--version']);
      require('node:assert/strict').equal(options.timeout,3000);
      return result;
    };
    const {learningProviderVersion} = require('./bin/claude-smart');
    const assert = require('node:assert/strict');
    const config = {provider:'claude-code'};
    assert.equal(learningProviderVersion(config),'2.0.0 (Claude Code)');
    for (const bad of [{status:1,stdout:'2.0.0'}, {status:0,stdout:'version\\nsecret'}, {status:0,stdout:'\\x1b[31m2.0.0'}, {error:new Error('timeout')}]) {
      result=bad; assert.equal(learningProviderVersion(config),undefined);
    }
    const before=calls;
    assert.equal(learningProviderVersion({...config,cliPath:'/custom/router'}),undefined);
    assert.equal(calls,before);
  `;
  const result = spawnSync(process.execPath, ["-e", script], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
});

test("managed configured aliases are not reported as resolved versions", () => {
  const summary = describe({
    hosts: ["codex"],
    backend: "managed",
    reportedModel: "sonnet",
    url: "https://example.com",
    sharing: "project",
  });
  assert.match(summary, /Learning model: sonnet/);
  assert.match(summary, /Model version: not reported by provider/);
  assert.doesNotMatch(summary, /Model version: sonnet/);
});

test("Windows OpenCode batch probe supports spaces", { skip: process.platform !== "win32" }, () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const directory = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "claude smart version "));
  const executable = path.join(directory, "opencode.cmd");
  const original = process.env.PATH;
  try {
    fs.writeFileSync(executable, "@echo off\r\necho 1.2.3\r\n");
    process.env.PATH = [directory, original].filter(Boolean).join(path.delimiter);
    assert.equal(
      require("../bin/claude-smart").learningProviderVersion({ provider: "opencode" }),
      "1.2.3",
    );
  } finally {
    if (original === undefined) delete process.env.PATH;
    else process.env.PATH = original;
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

function confirmCurrent(prompts) {
  return async (title, choices, options = {}) => {
    prompts.push({ title, choices });
    if (options.text) return options.initial || "";
    return (choices.find((choice) => (options.selected || []).includes(choice.value)) || choices[0])
      .value;
  };
}

test("interactive confirmation retains cloud, custom executable and native model intent", async () => {
  for (const overrides of [{ useLocalCli: "0" }, { cliPath: "/custom/native" }, {}]) {
    const saved = {
      backend: "local",
      provider: "codex",
      model: "native/kept-model",
      useLocalCli: "1",
      cliPath: "",
      ...overrides,
    };
    const prompts = [];
    const config = await configure(
      { hosts: ["claude-code"], backend: "local", "read-only": true, sharing: "global" },
      inventory,
      saved,
      confirmCurrent(prompts),
      true,
    );
    for (const key of ["provider", "model", "useLocalCli", "cliPath"])
      assert.equal(config[key], saved[key]);
    assert.ok(prompts.some((prompt) => prompt.choices.some((choice) => choice.value === "keep")));
    assert.ok(!prompts.some((prompt) => prompt.title.startsWith("Which model")));
  }
});

test("keeping an unavailable native provider refuses instead of silently switching accounts", async () => {
  const saved = { backend: "local", provider: "opencode", model: "kept-model", useLocalCli: "1" };
  await assert.rejects(
    configure(
      { hosts: ["claude-code"], backend: "local" },
      inventory,
      saved,
      confirmCurrent([]),
      true,
    ),
    /OpenCode is not available/,
  );
  for (const overrides of [{ useLocalCli: "0" }, { cliPath: "/custom/native" }]) {
    const config = await configure(
      { hosts: ["claude-code"], backend: "local" },
      inventory,
      { ...saved, ...overrides },
      confirmCurrent([]),
      true,
    );
    assert.equal(config.provider, "opencode");
    assert.equal(config.model, "kept-model");
  }
});

test("explicit native replacement still clears a custom path and cloud opt-out", async () => {
  for (const explicitOption of [false, true]) {
    const saved = {
      backend: "local",
      provider: "claude-code",
      model: "old-model",
      useLocalCli: "0",
      cliPath: "/custom/native",
    };
    const options = {
      hosts: ["claude-code"],
      backend: "local",
      ...(explicitOption ? { provider: "codex" } : {}),
    };
    const ask = async (title, choices, defaults) =>
      title.startsWith("Which agent")
        ? "codex"
        : title.startsWith("Which model")
          ? "default"
          : confirmCurrent([])(title, choices, defaults);
    const config = await configure(options, inventory, saved, ask, true);
    assert.equal(config.provider, "codex");
    assert.equal(config.cliPath, "");
    assert.equal(config.useLocalCli, "1");
    assert.equal(config.model, "");
  }
});

test("a model alone and generated defaults do not invent an existing runtime choice", async () => {
  for (const saved of [{ backend: "local" }, { backend: "local", model: "model-only" }]) {
    const prompts = [];
    const config = await configure(
      { hosts: ["claude-code"], backend: "local", "read-only": false, sharing: "project" },
      inventory,
      saved,
      confirmCurrent(prompts),
      true,
    );
    assert.ok(
      !prompts
        .find((prompt) => prompt.title.startsWith("Which agent"))
        .choices.some((choice) => choice.value === "keep"),
    );
    assert.ok(prompts.some((prompt) => prompt.title.startsWith("Which model")));
    assert.equal(config.model, saved.model || "sonnet");
  }
});

test("Keep applies explicit models and preserves the cloud model-option refusal", async () => {
  const saved = { backend: "local", provider: "codex", model: "old-model", useLocalCli: "1" };
  const prompts = [];
  const config = await configure(
    { hosts: ["claude-code"], backend: "local", model: "explicit-model" },
    inventory,
    saved,
    confirmCurrent(prompts),
    true,
  );
  assert.equal(config.model, "explicit-model");
  assert.ok(!prompts.some((prompt) => prompt.title.startsWith("Which model")));
  await assert.rejects(
    configure(
      { hosts: ["claude-code"], backend: "local", model: "explicit-model" },
      inventory,
      { ...saved, useLocalCli: "0" },
      confirmCurrent([]),
      true,
    ),
    /--model selects a local agent model/,
  );
});

test("Keep does not invent a provider for existing cloud/custom execution", async () => {
  for (const saved of [
    { backend: "local", useLocalCli: "0", model: "kept-model" },
    { backend: "local", cliPath: "/custom/native", model: "kept-model" },
  ]) {
    for (const host of ["claude-code", "codex"]) {
      for (const interactive of [false, true]) {
        if (saved.cliPath) {
          await assert.rejects(
            configure({ hosts: [host], backend: "local" }, inventory, saved, confirmCurrent([]), interactive),
            /Choose a background learning provider/,
          );
          continue;
        }
        const config = await configure(
          { hosts: [host], backend: "local" },
          inventory,
          saved,
          confirmCurrent([]),
          interactive,
        );
        assert.equal(config.provider, undefined);
        assert.equal(config.model, "kept-model");
        assert.equal(config.cliPath, saved.cliPath || "");
        assert.equal(config.useLocalCli, saved.useLocalCli || "1");
      }
    }
  }
});
