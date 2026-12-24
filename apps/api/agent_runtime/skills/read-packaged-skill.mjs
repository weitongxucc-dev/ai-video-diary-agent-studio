import { isUtf8 } from "node:buffer";
import { createHash } from "node:crypto";
import { lstat, readFile, readdir } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { SkillManifestError, validateSkillManifest } from "./manifest.mjs";

// These code-owned identities match PACKAGED_CORE_METHODS in the API catalog.
// Resource files may provide methods but cannot grant an identity that needs no manifest.
export const CORE_CREATION_METHODS = Object.freeze(["source-speech", "narration-materials", "local-edit", "visual-template"]);
const unavailableFile = error => ["ENOENT", "ENOTDIR", "EACCES", "EPERM", "EISDIR"].includes(error?.code);
const methodHeader = /^---\nname: ([a-z0-9]+(?:-[a-z0-9]+)*)\ndescription: ([^\n]+)\n---\n/u;

async function readPackagedFile(path) {
  if (!(await lstat(dirname(dirname(path)))).isDirectory()
      || !(await lstat(dirname(path))).isDirectory() || !(await lstat(path)).isFile()) return null;
  const content = await readFile(path);
  return isUtf8(content) ? content : null;
}

async function readMethod(path, name) {
  const content = await readPackagedFile(path);
  if (!content) return null;
  const text = content.toString("utf8").replace(/\r\n?/gu, "\n");
  const header = methodHeader.exec(text);
  if (!header || header[1] !== name || !text.slice(header[0].length).trim() || text.includes("\0")) return null;
  const description = header[2].trim();
  if (!/^\p{L}/u.test(description) || /^(?:null|true|false)$/iu.test(description)
      || /[\x00-\x1f\x7f]|:(?:\s|$)|\s#/u.test(description)) return null;
  return {content, description};
}

async function readImportedMethodManifest(skillPath, name) {
  const raw = await readPackagedFile(join(dirname(skillPath), "manifest.json"));
  if (!raw || `skill:${name}`.length > 160) return null;
  const manifest = validateSkillManifest(JSON.parse(raw.toString("utf8")), {skillName: name, skillPath});
  if (manifest.entry.skill !== `read_creation_skill:${name}` || manifest.adoption.entrypoint !== "read_creation_skill") return null;
  // Apply the existing API resource field limits before exposing the same record.
  const limits = {repository: 500, revision: 120, path: 500, license: 120, license_spdx: 40};
  for (const [field, limit] of Object.entries(limits)) {
    const value = manifest.provenance[field];
    if (typeof value !== "string" || !value.trim() || Array.from(value).length > limit) return null;
  }
  return manifest;
}

const invalidAsset = error => unavailableFile(error) || error instanceof SyntaxError || error instanceof SkillManifestError;

export async function discoverPackagedCreationSkills(directory) {
  const root = resolve(directory);
  if (!(await lstat(root)).isDirectory()) throw new Error("创作方法资料目录不可用。");
  const paths = new Map();
  const descriptions = new Map();
  const manifests = new Map();
  for (const entry of await readdir(root, {withFileTypes: true})) {
    if (!entry.isDirectory()) continue;
    const name = entry.name;
    const skillPath = join(root, name, "SKILL.md");
    try {
      if (!CORE_CREATION_METHODS.includes(name)) {
        const manifest = await readImportedMethodManifest(skillPath, name);
        if (!manifest) continue;
        manifests.set(name, manifest);
        if (manifest.catalog_status && manifest.catalog_status !== "connected") continue;
      }
      const document = await readMethod(skillPath, name);
      if (document) {
        paths.set(name, skillPath);
        descriptions.set(name, document.description);
      }
    } catch (error) {
      // Expected failures in one optional method leave the other methods usable.
      if (!invalidAsset(error)) throw error;
    }
  }
  return {paths, manifests, descriptions};
}

function requireReadableStatus(manifest) {
  if (manifest?.catalog_status === "catalog_only") throw new Error("该制作技能当前仅供参考。");
  if (manifest?.catalog_status && manifest.catalog_status !== "connected") {
    throw new Error("该制作技能暂未开放使用。");
  }
}

export async function readPackagedCreationSkill({ skills, manifests, references, inputId }, name) {
  const registered = manifests.get(name);
  requireReadableStatus(registered);
  const skill = skills.find(item => item.name === name);
  const missing = "此创作方法未随当前版本发布。";
  if (!skill || (!registered && !CORE_CREATION_METHODS.includes(name))) throw new Error(missing);
  let document;
  let manifest;
  try {
    if (registered) {
      manifest = await readImportedMethodManifest(skill.filePath, name);
      if (!manifest) throw new Error(missing);
      requireReadableStatus(manifest);
    }
    document = await readMethod(skill.filePath, name);
  } catch (error) {
    if (invalidAsset(error)) throw new Error(missing);
    throw error;
  }
  if (!document) throw new Error(missing);
  const {content} = document;
  const version = manifest?.version ?? `sha256:${createHash("sha256").update(content).digest("hex")}`;
  const selected = references.find(item => item.kind === "skill" && item.skill_name === name);
  if (selected && selected.version !== version) {
    throw new Error("此制作技能的固定版本已不可读，请重新选择；没有使用新版。");
  }
  return {
    content: [{ type: "text", text: content.toString("utf8") }],
    details: { name, skill_version: version, ...(inputId ? {skill_input_id: inputId} : {}),
      ...(manifest ? { manifest } : {}) },
  };
}
