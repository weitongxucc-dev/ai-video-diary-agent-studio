import {execFileSync} from "node:child_process";
import {findPackageJSON} from "node:module";
import {dirname, join} from "node:path";
import {pathToFileURL} from "node:url";

// Exercise the installation selected by the same resolver as the desktop host.
export const modulePath = execFileSync("python3", ["-c", [
  "from app.assistant.runtime_checks import _pi_executable, sdk_module",
  "pi = _pi_executable()",
  "module = sdk_module(pi) if pi else None",
  "if not module: raise SystemExit('Install the pinned Pi SDK to run these tests')",
  "print(module)",
].join("\n")], {cwd: new URL("../", import.meta.url), encoding: "utf8"}).trim();

const aiPackage = findPackageJSON("@earendil-works/pi-ai", pathToFileURL(modulePath));
export const streamModule = pathToFileURL(join(dirname(aiPackage), "dist/utils/event-stream.js")).href;
