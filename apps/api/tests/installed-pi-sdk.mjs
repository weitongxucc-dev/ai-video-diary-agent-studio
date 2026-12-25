import {execFileSync} from "node:child_process";
import {statSync} from "node:fs";
import {findPackageJSON} from "node:module";
import {dirname, join, posix, win32} from "node:path";
import {fileURLToPath, pathToFileURL} from "node:url";

const projectRoot = join(dirname(fileURLToPath(import.meta.url)), "..");

function platformPath(platform) {
  return platform === "win32" ? win32 : posix;
}

function envValue(env, name) {
  const key = Object.keys(env).find((candidate) => candidate.toLowerCase() === name.toLowerCase());
  return key === undefined ? undefined : env[key];
}

function existingFile(path) {
  try {
    return statSync(path).isFile();
  } catch {
    return false;
  }
}

// Prefer an interpreter that can import the synced API environment instead of
// assuming a bare `python3` has the project dependencies installed.
export function resolvePython({
  env = process.env,
  platform = process.platform,
  apiRoot = projectRoot,
  exists = existingFile,
} = {}) {
  const paths = platformPath(platform);
  const pathDirectories = (envValue(env, "PATH") || "")
    .split(platform === "win32" ? ";" : ":").filter(Boolean);
  const extensions = platform === "win32"
    ? ["", ...(envValue(env, "PATHEXT") || ".COM;.EXE;.BAT;.CMD").split(";").filter(Boolean)]
    : [""];
  const locate = (candidate) => {
    if (!candidate) return null;
    if (paths.isAbsolute(candidate) || candidate.includes("/") || candidate.includes("\\")) {
      return exists(candidate) ? candidate : null;
    }
    for (const directory of pathDirectories) {
      for (const extension of extensions) {
        const executable = paths.join(directory, candidate + extension);
        if (exists(executable)) return executable;
      }
    }
    return null;
  };
  const virtualEnv = envValue(env, "VIRTUAL_ENV");
  const candidates = [
    envValue(env, "PYTHON"),
    virtualEnv && paths.join(virtualEnv, "bin", "python"),
    virtualEnv && paths.join(virtualEnv, "Scripts", "python.exe"),
    paths.join(apiRoot, ".venv", "bin", "python"),
    paths.join(apiRoot, ".venv", "Scripts", "python.exe"),
    "python3",
    "python",
  ];
  for (const candidate of candidates) {
    const interpreter = locate(candidate);
    if (interpreter) return interpreter;
  }
  throw new Error("Python interpreter not found for the pinned Agent SDK bridge");
}

// Contract tests import only `resolvePython` with this query flag so they do
// not spawn the resolved interpreter or require the pinned SDK to be installed.
const resolverOnly = new URL(import.meta.url).searchParams.has("resolver-only");

function sdkPaths() {
  const resolvedModulePath = execFileSync(resolvePython(), ["-c", [
    "from app.assistant.runtime_checks import _pi_executable, sdk_module",
    "pi = _pi_executable()",
    "module = sdk_module(pi) if pi else None",
    "if not module: raise SystemExit('Install the pinned Pi SDK to run these tests')",
    "print(module)",
  ].join("\n")], {cwd: new URL("../", import.meta.url), encoding: "utf8"}).trim();
  const aiPackage = findPackageJSON("@earendil-works/pi-ai", pathToFileURL(resolvedModulePath));
  return {
    modulePath: resolvedModulePath,
    streamModule: pathToFileURL(join(dirname(aiPackage), "dist/utils/event-stream.js")).href,
  };
}

const sdk = resolverOnly ? {} : sdkPaths();
export const modulePath = sdk.modulePath;
export const streamModule = sdk.streamModule;
