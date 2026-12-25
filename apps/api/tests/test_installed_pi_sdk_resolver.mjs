import test from "node:test";
import assert from "node:assert/strict";
import {dirname, join} from "node:path";
import {fileURLToPath} from "node:url";

import {resolvePython} from "./installed-pi-sdk.mjs?resolver-only";

const projectRoot = join(dirname(fileURLToPath(import.meta.url)), "..");

function normalized(path) {
  return path.replaceAll("\\", "/");
}

function existing(...paths) {
  const present = new Set(paths.filter(Boolean).map(normalized));
  return (candidate) => present.has(normalized(candidate));
}

test("selects the project .venv POSIX interpreter relative to this module", () => {
  const expected = join(projectRoot, ".venv", "bin", "python");
  const result = resolvePython({
    env: {PATH: "/usr/bin"},
    platform: "linux",
    exists: existing(expected, "/usr/bin/python3"),
  });
  assert.equal(result, expected);
});

test("selects a Windows .venv Scripts interpreter", () => {
  const expected = "C:\\repo\\apps\\api\\.venv\\Scripts\\python.exe";
  const result = resolvePython({
    env: {PATH: "C:\\Windows\\System32"},
    platform: "win32",
    apiRoot: "C:\\repo\\apps\\api",
    exists: existing(expected, "C:\\Python311\\python.exe"),
  });
  assert.equal(result, expected);
});

test("honors PYTHON before VIRTUAL_ENV, the project .venv and PATH", () => {
  const result = resolvePython({
    env: {PYTHON: "/custom/venv/bin/python", VIRTUAL_ENV: "/virtual/venv", PATH: "/usr/bin"},
    platform: "linux",
    exists: existing("/custom/venv/bin/python", "/virtual/venv/bin/python",
      join(projectRoot, ".venv", "bin", "python"), "/usr/bin/python3"),
  });
  assert.equal(result, "/custom/venv/bin/python");
});

test("honors VIRTUAL_ENV on POSIX and Windows layouts", () => {
  const posix = resolvePython({
    env: {VIRTUAL_ENV: "/virtual/venv", PATH: "/usr/bin"},
    platform: "linux",
    exists: existing("/virtual/venv/bin/python", join(projectRoot, ".venv", "bin", "python")),
  });
  assert.equal(posix, "/virtual/venv/bin/python");

  const windows = resolvePython({
    env: {VIRTUAL_ENV: "C:\\virtual\\venv", PATH: "C:\\Windows\\System32"},
    platform: "win32",
    apiRoot: "C:\\repo\\apps\\api",
    exists: existing("C:\\virtual\\venv\\Scripts\\python.exe",
      "C:\\repo\\apps\\api\\.venv\\Scripts\\python.exe"),
  });
  assert.equal(windows, "C:\\virtual\\venv\\Scripts\\python.exe");
});

test("skips a missing PYTHON and uses the next existing interpreter", () => {
  const result = resolvePython({
    env: {PYTHON: "/missing/python", VIRTUAL_ENV: "/virtual/venv", PATH: "/usr/bin"},
    platform: "linux",
    exists: existing("/virtual/venv/bin/python"),
  });
  assert.equal(result, "/virtual/venv/bin/python");
});

test("falls back to python3 and then python on PATH", () => {
  const python3 = resolvePython({
    env: {PATH: "/opt/tools:/usr/bin"},
    platform: "linux",
    exists: existing("/usr/bin/python3", "/usr/bin/python"),
  });
  assert.equal(python3, "/usr/bin/python3");

  const python = resolvePython({
    env: {PATH: "/opt/tools:/usr/bin"},
    platform: "linux",
    exists: existing("/usr/bin/python"),
  });
  assert.equal(python, "/usr/bin/python");
});

test("finds a Windows PATH fallback using PATHEXT", () => {
  const result = resolvePython({
    env: {PATH: "C:\\Tools;C:\\Windows", PATHEXT: ".EXE;.CMD"},
    platform: "win32",
    apiRoot: "C:\\repo\\apps\\api",
    exists: existing("C:\\Windows\\python3.EXE"),
  });
  assert.equal(result, "C:\\Windows\\python3.EXE");
});

test("reports when no interpreter exists", () => {
  assert.throws(() => resolvePython({
    env: {PATH: "/empty"},
    platform: "linux",
    exists: () => false,
  }), /Python interpreter/);
});
