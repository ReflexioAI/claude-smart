"use strict";
// Every child process the shipped code launches must pass `windowsHide: true`.
// Without it, Windows opens a visible console window for each console child
// (bash.exe, cmd.exe, node.exe, ...), which flashed on every OpenCode tool
// call (#348). The option is a no-op on other platforms.
//
// The scan covers every tracked or untracked-unignored JS/TS source outside
// tests/ (test helpers never run on a user's machine). A launch counts as
// hidden when one of its arguments is an object literal holding
// `windowsHide: true`, directly or through a spread, or a name whose every
// declaration in the file is such a literal. Later properties override
// earlier ones, and a spread the scan cannot resolve counts as unknown.
const test = require("node:test");
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const ts = require("typescript");

const REPO_ROOT = path.resolve(__dirname, "..");
const SOURCE = /\.(?:[cm]?js|[cm]?ts|tsx)$/;
const MODULES = new Set(["child_process", "node:child_process"]);
const LAUNCHERS = new Set(["spawn", "spawnSync", "exec", "execSync", "execFile", "execFileSync", "fork"]);

function scriptKind(file) {
  if (/\.tsx$/.test(file)) return ts.ScriptKind.TSX;
  if (/\.[cm]?ts$/.test(file)) return ts.ScriptKind.TS;
  return ts.ScriptKind.JS;
}

function isChildProcessModule(node) {
  if (!node || !ts.isCallExpression(node)) return false;
  const callee = node.expression;
  const isLoader = (ts.isIdentifier(callee) && callee.text === "require")
    || callee.kind === ts.SyntaxKind.ImportKeyword;
  const [arg] = node.arguments;
  return isLoader && arg && ts.isStringLiteralLike(arg) && MODULES.has(arg.text);
}

function unwrap(node) {
  while (node && (ts.isAwaitExpression(node) || ts.isParenthesizedExpression(node))) node = node.expression;
  return node;
}

/** Returns `[{ line, name }]` for each child-process launch lacking `windowsHide: true`. */
function findUnhiddenLaunches(file, text) {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, scriptKind(file));
  const launchers = new Map(); // local name -> launcher name
  const namespaces = new Set();
  const declarations = new Map(); // variable name -> initializers
  const calls = [];

  const bind = (nameNode, property) => {
    if (LAUNCHERS.has(property)) launchers.set(nameNode.text, property);
  };
  const visit = (node) => {
    if (ts.isImportDeclaration(node) && MODULES.has(node.moduleSpecifier.text)) {
      const clause = node.importClause;
      if (clause?.name) namespaces.add(clause.name.text);
      const bindings = clause?.namedBindings;
      if (bindings && ts.isNamespaceImport(bindings)) namespaces.add(bindings.name.text);
      if (bindings && ts.isNamedImports(bindings)) {
        for (const element of bindings.elements) bind(element.name, (element.propertyName || element.name).text);
      }
    }
    if (ts.isVariableDeclaration(node)) {
      if (ts.isIdentifier(node.name)) {
        const list = declarations.get(node.name.text) || [];
        list.push(node.initializer);
        declarations.set(node.name.text, list);
      }
      if (isChildProcessModule(unwrap(node.initializer))) {
        if (ts.isIdentifier(node.name)) namespaces.add(node.name.text);
        if (ts.isObjectBindingPattern(node.name)) {
          for (const element of node.name.elements) {
            if (ts.isIdentifier(element.name)) {
              bind(element.name, (element.propertyName || element.name).getText(source));
            }
          }
        }
      }
    }
    if (ts.isCallExpression(node)) calls.push(node);
    ts.forEachChild(node, visit);
  };
  visit(source);

  const launcherOf = (callee) => {
    if (ts.isIdentifier(callee)) return launchers.get(callee.text);
    if (ts.isPropertyAccessExpression(callee) && LAUNCHERS.has(callee.name.text)) {
      const target = unwrap(callee.expression);
      if ((ts.isIdentifier(target) && namespaces.has(target.text)) || isChildProcessModule(target)) {
        return callee.name.text;
      }
    }
    return undefined;
  };
  // The effective windowsHide an expression supplies, with later properties
  // overriding earlier ones: true, false (set otherwise, or unknowable), or
  // null (a known object that does not set it).
  const effective = (node, seen) => {
    node = unwrap(node);
    if (!node) return false;
    if (ts.isIdentifier(node)) {
      const initializers = declarations.get(node.text);
      if (!initializers || seen.has(node.text)) return false;
      const inner = new Set(seen).add(node.text);
      const values = new Set(initializers.map((initializer) => effective(initializer, inner)));
      return values.size === 1 ? [...values][0] : false;
    }
    if (!ts.isObjectLiteralExpression(node)) return false;
    let value = null;
    for (const property of node.properties) {
      if (ts.isSpreadAssignment(property)) {
        const spread = effective(property.expression, seen);
        if (spread !== null) value = spread;
      } else if (property.name?.getText(source) === "windowsHide") {
        value = ts.isPropertyAssignment(property) && property.initializer.kind === ts.SyntaxKind.TrueKeyword;
      }
    }
    return value;
  };
  const hides = (node) => effective(node, new Set()) === true;

  const missing = [];
  for (const call of calls) {
    const name = launcherOf(call.expression);
    if (!name || call.arguments.some((argument) => hides(argument))) continue;
    const { line } = source.getLineAndCharacterOfPosition(call.getStart(source));
    missing.push({ line: line + 1, name });
  }
  return { missing, launches: calls.filter((call) => launcherOf(call.expression)).length };
}

function shippedSources() {
  const listed = execFileSync("git", ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], {
    cwd: REPO_ROOT, encoding: "utf8", windowsHide: true,
  });
  return [...new Set(listed.split("\0"))]
    .filter((file) => SOURCE.test(file) && !file.startsWith("tests/") && !/\.d\.[cm]?ts$/.test(file))
    .filter((file) => fs.existsSync(path.join(REPO_ROOT, file)));
}

test("every shipped child-process launch hides its Windows console", () => {
  const unhidden = [];
  let launches = 0;
  for (const file of shippedSources()) {
    const result = findUnhiddenLaunches(file, fs.readFileSync(path.join(REPO_ROOT, file), "utf8"));
    launches += result.launches;
    for (const { line, name } of result.missing) unhidden.push(`${file}:${line} ${name}()`);
  }
  // The OpenCode runScript launch alone guarantees a non-empty scan.
  assert.ok(launches > 0, "the scan found no child-process launches; the detector is broken");
  assert.deepEqual(unhidden, [], "add `windowsHide: true` to these launch options");
});

test("the detector flags each launch shape that lacks windowsHide", () => {
  const cases = {
    "a.mts": 'import { spawn } from "node:child_process"\nspawn("bash", [], { stdio: "pipe" })\n',
    "b.js": 'const { spawnSync: run } = require("child_process");\nrun("x", []);\n',
    "c.js": 'const cp = require("child_process");\ncp.execSync("where x", { windowsHide: false });\n',
    "d.ts": 'import * as cp from "child_process";\ncp.execFile("x", [], { timeout: 1 }, () => {});\n',
    "e.js": 'require("node:child_process").exec("x");\n',
    "f.js": 'const { spawn } = require("child_process");\nconst o = { cwd: "." };\nspawn("x", [], { ...o });\n',
    "g.mjs": 'const { fork } = await import("node:child_process");\nfork("x.js");\n',
    "h.js": 'const { spawn } = require("child_process");\nconst o = { windowsHide: true };\nspawn("x", [], { ...o, windowsHide: false });\n',
    "i.js": 'const { spawn } = require("child_process");\nspawn("x", [], { windowsHide: true, ...extra });\n',
  };
  for (const [file, text] of Object.entries(cases)) {
    assert.equal(findUnhiddenLaunches(file, text).missing.length, 1, file);
  }
});

test("the detector accepts hidden launches, including through a shared options object", () => {
  const cases = {
    "a.mts": 'import { spawn } from "node:child_process"\nspawn("bash", [], { windowsHide: true })\n',
    "b.js": 'const { spawnSync } = require("child_process");\nconst options = { windowsHide: true };\nspawnSync("x", [], options);\nspawnSync("y", [], { ...options, stdio: "pipe" });\n',
    "c.js": 'const cp = require("child_process");\ncp.execSync("where x", { stdio: "ignore", windowsHide: true });\n',
    "d.js": 'function spawn() {}\nspawn("not child_process");\n',
  };
  for (const [file, text] of Object.entries(cases)) {
    assert.deepEqual(findUnhiddenLaunches(file, text).missing, [], file);
  }
});
