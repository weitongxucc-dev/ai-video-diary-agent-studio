import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { readPackagedCreationSkill } from "../skills/read-packaged-skill.mjs";

test("the skill reader returns matching packaged content without upgrading a pinned version", async () => {
  const filePath = fileURLToPath(new URL("../skills/local-edit/SKILL.md", import.meta.url));
  const text = await readFile(filePath, "utf8");
  const version = `sha256:${createHash("sha256").update(text).digest("hex")}`;
  const skills = [{name: "local-edit", filePath}];
  const manifests = new Map();
  const inputId = "c526527f-3ded-4983-9fe7-5885978f2a2f";
  const reference = {kind: "skill", skill_name: "local-edit", version};
  const result = await readPackagedCreationSkill({skills, manifests, references: [reference], inputId}, "local-edit");
  assert.equal(result.content[0].text, text);
  assert.deepEqual(result.details, {name: "local-edit", skill_version: version, skill_input_id: inputId});
  await assert.rejects(
    readPackagedCreationSkill({skills, manifests, references: [{...reference, version: "old"}]}, "local-edit"),
    /没有使用新版/,
  );
  const restricted = new Map([["local-edit", {catalog_status: "catalog_only", status_reason: "仅供参考"}]]);
  await assert.rejects(readPackagedCreationSkill({skills, manifests: restricted, references: []}, "local-edit"), /仅供参考/);
});
