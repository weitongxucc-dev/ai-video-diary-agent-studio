import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { cp, mkdir, mkdtemp, readFile, rm, symlink, unlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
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
  await assert.rejects(readPackagedCreationSkill({skills: [], manifests: restricted, references: []}, "local-edit"), /仅供参考/);
});

test("optional methods require a valid manifest and a matching packaged document", async t => {
  const fixture = await mkdtemp(join(tmpdir(), "packaged-skills-"));
  t.after(() => rm(fixture, {recursive: true, force: true}));
  const root = join(fixture, "skills");
  await mkdir(root);
  for (const name of ["editing-videos", "local-edit", "ffmpeg-skill"]) {
    await cp(new URL(`../skills/${name}/`, import.meta.url), join(root, name), {recursive: true});
  }
  const manifestPath = join(root, "editing-videos", "manifest.json");
  const skillPath = join(root, "editing-videos", "SKILL.md");
  const raw = await readFile(manifestPath, "utf8");
  const text = await readFile(skillPath, "utf8");
  const manifest = JSON.parse(raw);
  for (const name of ["read-packaged-skill.mjs", "manifest.mjs"]) {
    await cp(new URL(`../skills/${name}`, import.meta.url), join(root, name));
  }
  // Resource data cannot replace a built-in identity or promote a catalog record.
  await writeFile(join(root, "required-methods.json"), JSON.stringify(["source-speech", "narration-materials", "visual-template", "ffmpeg-skill"]));
  const {discoverPackagedCreationSkills} = await import(pathToFileURL(join(root, "read-packaged-skill.mjs")));

  const reader = async () => {
    const {paths, manifests} = await discoverPackagedCreationSkills(root);
    const skills = Array.from(paths, ([name, filePath]) => ({name, filePath}));
    return (name, references = []) => readPackagedCreationSkill({skills, manifests, references, inputId: "fixture-input"}, name);
  };
  const read = async (name, references) => (await reader())(name, references);
  await assert.rejects(read("ffmpeg-skill"), /仅供参考/);
  await unlink(join(root, "ffmpeg-skill", "manifest.json"));
  await assert.rejects(read("ffmpeg-skill"), /未随当前版本发布/);
  await cp(new URL("../skills/ffmpeg-skill/manifest.json", import.meta.url), join(root, "ffmpeg-skill", "manifest.json"));
  const reference = {kind: "skill", skill_name: "editing-videos", version: manifest.version};
  const result = await read("editing-videos", [reference]);
  assert.equal(result.content[0].text, text);
  assert.equal(result.details.skill_version, manifest.version);
  assert.equal(result.details.skill_input_id, "fixture-input");
  await assert.rejects(read("editing-videos", [{...reference, version: "old"}]), /没有使用新版/);
  await unlink(join(root, "ffmpeg-skill", "SKILL.md"));
  await assert.rejects(read("ffmpeg-skill"), /仅供参考/);

  const readFromOpenSession = await reader();
  await unlink(manifestPath);
  await assert.rejects(read("editing-videos"), /未随当前版本发布/);
  await assert.rejects(readFromOpenSession("editing-videos", [reference]), /未随当前版本发布/);
  await writeFile(manifestPath, JSON.stringify({...manifest, version: "new-version"}));
  await assert.rejects(readFromOpenSession("editing-videos", [reference]), /没有使用新版/);
  await writeFile(manifestPath, "{");
  await assert.rejects(read("editing-videos"), /未随当前版本发布/);
  await writeFile(manifestPath, JSON.stringify({...manifest, permissions: ["shell"]}));
  await assert.rejects(read("editing-videos"), /未随当前版本发布/);
  await writeFile(manifestPath, JSON.stringify({...manifest, runtime: {...manifest.runtime, skill_version: "unapproved-version"}}));
  await assert.rejects(read("editing-videos"), /未随当前版本发布/);
  await writeFile(manifestPath, raw);
  await writeFile(skillPath, text.replace("name: editing-videos", "name: local-edit"));
  await assert.rejects(read("editing-videos"), /未随当前版本发布/);
  await unlink(skillPath);
  await assert.rejects(read("editing-videos"), /未随当前版本发布/);
  const outside = join(fixture, "outside.md");
  await writeFile(outside, text);
  await symlink(outside, skillPath);
  await assert.rejects(read("editing-videos"), /未随当前版本发布/);
  assert.equal((await read("local-edit")).details.name, "local-edit");
});
