import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";

export async function readPackagedCreationSkill({ skills, manifests, references, inputId }, name) {
  const skill = skills.find(item => item.name === name);
  if (!skill) throw new Error("此创作方法未随当前版本发布。");
  const manifest = manifests.get(name);
  if (manifest?.catalog_status && manifest.catalog_status !== "connected") {
    throw new Error(manifest.status_reason || "该制作技能当前仅供参考。");
  }
  const content = await readFile(skill.filePath);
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
