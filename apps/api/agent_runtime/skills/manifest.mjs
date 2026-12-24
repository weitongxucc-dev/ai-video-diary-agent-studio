import { readFile, readdir } from "node:fs/promises";
import { join } from "node:path";

export const SKILL_MANIFEST_VERSION = 1;
const RESOURCE_STATUSES = new Set(["connected", "catalog_only", "planned", "failed"]);

// Imported skills are method documents. They may name product tools, but they
// never gain a loader, network, shell, or arbitrary-code capability from a
// manifest. This list is deliberately narrow and reviewed with each adapter.
const PRODUCT_TOOL_NAMES = new Set([
  "read_current_task", "read_task_object", "read_task_edit_capabilities",
  "read_material_evidence", "read_task_observations", "observe_task_output",
  "read_editing_resource_catalog",
  "read_video_templates", "read_visual_template",
  "read_edit_history", "read_edit_control_context", "read_timeline_restore_request",
  "preview_typed_edit", "apply_typed_edit", "read_creation_skill",
]);

export class SkillManifestError extends Error {}

function invalid(message) {
  throw new SkillManifestError(`Skill manifest 无效：${message}`);
}

function nonEmptyString(value, field) {
  if (typeof value !== "string" || !value.trim()) invalid(`${field} 必须是非空字符串`);
  return value;
}

function stringList(value, field) {
  if (!Array.isArray(value) || value.some(item => typeof item !== "string" || !item.trim())) {
    invalid(`${field} 必须是字符串数组`);
  }
  return value;
}

export function validateSkillManifest(manifest, {skillName, skillPath} = {}) {
  if (!manifest || typeof manifest !== "object" || Array.isArray(manifest)) invalid("根必须是对象");
  if (manifest.schema_version !== SKILL_MANIFEST_VERSION) invalid("schema_version 不受支持");
  const name = nonEmptyString(manifest.name, "name");
  if (skillName && name !== skillName) invalid(`name ${name} 与 Skill ${skillName} 不一致`);
  nonEmptyString(manifest.version, "version");
  if (!manifest.entry || typeof manifest.entry !== "object") invalid("缺少 entry");
  nonEmptyString(manifest.entry.skill, "entry.skill");
  nonEmptyString(manifest.entry.adapter, "entry.adapter");
  stringList(manifest.inputs, "inputs");
  stringList(manifest.outputs, "outputs");
  stringList(manifest.permissions, "permissions");
  if (manifest.permissions.some(item => /network|shell|arbitrary|github|download|execute/i.test(item))) {
    invalid("permissions 不得声明网络、Shell、任意代码或外部下载");
  }
  if (!manifest.dependencies || typeof manifest.dependencies !== "object") invalid("缺少 dependencies");
  stringList(manifest.dependencies.skills, "dependencies.skills");
  stringList(manifest.dependencies.tools, "dependencies.tools");
  for (const name of manifest.dependencies.tools) {
    if (!PRODUCT_TOOL_NAMES.has(name)) invalid(`dependencies.tools 包含未受控工具 ${name}`);
  }
  if (!manifest.runtime || typeof manifest.runtime !== "object") invalid("缺少 runtime");
  nonEmptyString(manifest.runtime.kind, "runtime.kind");
  if (["manifest_schema_version", "manifest_version", "skill_version"].some(key => Object.hasOwn(manifest.runtime, key))) {
    invalid("runtime 不得覆盖清单版本");
  }
  if (manifest.runtime.execution_mode !== "method-only" || manifest.runtime.runnable !== false) {
    invalid("runtime 必须明确是不可直接运行的方法文档");
  }
  if (manifest.runtime.network !== false || manifest.runtime.shell !== false || manifest.runtime.arbitrary_code !== false) {
    invalid("runtime 必须明确关闭 network、shell 和 arbitrary_code");
  }
  if (!manifest.install_checks || typeof manifest.install_checks !== "object") invalid("缺少 install_checks");
  if (manifest.install_checks.mode !== "package-time" || !stringList(manifest.install_checks.checks, "install_checks.checks").length) {
    invalid("install_checks 必须声明打包时检查");
  }
  if (manifest.install_checks.network !== false || manifest.install_checks.shell !== false || manifest.install_checks.arbitrary_code !== false) {
    invalid("install_checks 必须明确关闭 network、shell 和 arbitrary_code");
  }
  if (!manifest.adoption || typeof manifest.adoption !== "object") invalid("缺少 adoption");
  nonEmptyString(manifest.adoption.entrypoint, "adoption.entrypoint");
  if (manifest.adoption.status !== "installed" || manifest.adoption.writes !== false || manifest.adoption.requires_explicit_edit_authorization !== true) {
    invalid("adoption 必须是 installed、只读且要求明确编辑授权");
  }
  if (!manifest.rollback || typeof manifest.rollback !== "object") invalid("缺少 rollback");
  nonEmptyString(manifest.rollback.mode, "rollback.mode");
  nonEmptyString(manifest.rollback.pre_adoption, "rollback.pre_adoption");
  nonEmptyString(manifest.rollback.post_adoption, "rollback.post_adoption");
  if (manifest.rollback.deletes_user_data !== false) invalid("rollback 不得删除用户数据");
  if (!manifest.provenance || typeof manifest.provenance !== "object") invalid("缺少 provenance");
  nonEmptyString(manifest.provenance.repository, "provenance.repository");
  nonEmptyString(manifest.provenance.revision, "provenance.revision");
  nonEmptyString(manifest.provenance.license, "provenance.license");
  nonEmptyString(manifest.provenance.license_spdx, "provenance.license_spdx");
  if (!manifest.evaluation || typeof manifest.evaluation !== "object") invalid("缺少 evaluation");
  nonEmptyString(manifest.evaluation.status, "evaluation.status");
  stringList(manifest.evaluation.evidence, "evaluation.evidence");
  if (manifest.catalog_status !== undefined && !RESOURCE_STATUSES.has(manifest.catalog_status)) {
    invalid("catalog_status 无效");
  }
  if (manifest.catalog_status && manifest.catalog_status !== "connected") {
    nonEmptyString(manifest.status_reason, "status_reason");
  }
  if (manifest.capabilities !== undefined) {
    if (!Array.isArray(manifest.capabilities) || manifest.capabilities.length === 0) invalid("capabilities 无效");
    for (const capability of manifest.capabilities) {
      if (!capability || typeof capability !== "object" || Array.isArray(capability)) invalid("capability 必须是对象");
      for (const field of ["id", "label", "stability"]) nonEmptyString(capability[field], `capability.${field}`);
      if (!RESOURCE_STATUSES.has(capability.status)) invalid("capability.status 无效");
      stringList(capability.inputs, "capability.inputs");
      stringList(capability.outputs, "capability.outputs");
      if (!Array.isArray(capability.dependencies) || capability.dependencies.some(item => typeof item !== "string" || !item.trim())) {
        invalid("capability.dependencies 必须是字符串数组");
      }
      nonEmptyString(capability.risk, "capability.risk");
      if (capability.runnable !== false) invalid("capability 必须明确不可直接运行");
      if (capability.status !== "connected") nonEmptyString(capability.unavailable_reason, "capability.unavailable_reason");
      if (capability.runtime_requirements !== undefined) {
        const requirements = capability.runtime_requirements;
        if (!requirements || typeof requirements !== "object"
            || requirements.execution_mode !== "method-only"
            || requirements.runnable !== false
            || !Array.isArray(requirements.host_dependencies)
            || !Array.isArray(requirements.host_entrypoints)) {
          invalid("capability.runtime_requirements 无效");
        }
      }
    }
  }
  if (manifest.adapter_contract !== undefined) {
    const contract = manifest.adapter_contract;
    if (!contract || typeof contract !== "object"
        || !RESOURCE_STATUSES.has(contract.status)
        || typeof contract.version !== "string" || !contract.version.trim()
        || !contract.runtime_requirements || typeof contract.runtime_requirements !== "object"
        || contract.runtime_requirements.execution_mode !== "method-only"
        || contract.runtime_requirements.runnable !== false
        || !contract.operation_map || typeof contract.operation_map !== "object"
        || !contract.lifecycle || typeof contract.lifecycle !== "object") {
      invalid("adapter_contract 无效");
    }
    for (const operation of Object.values(contract.operation_map)) {
      if (!operation || typeof operation !== "object"
          || !RESOURCE_STATUSES.has(operation.status)
          || operation.runnable !== false
          || !Array.isArray(operation.missing)
          || !operation.runtime_requirements || typeof operation.runtime_requirements !== "object"
          || operation.runtime_requirements.execution_mode !== "method-only"
          || operation.runtime_requirements.runnable !== false) {
        invalid("adapter_contract.operation_map 无效");
      }
    }
    for (const lifecycle of Object.values(contract.lifecycle)) {
      if (!lifecycle || typeof lifecycle !== "object"
          || !RESOURCE_STATUSES.has(lifecycle.status)
          || lifecycle.runnable !== false
          || !Array.isArray(lifecycle.missing)) {
        invalid("adapter_contract.lifecycle 无效");
      }
    }
  }
  if (skillPath && typeof skillPath !== "string") invalid("skillPath 无效");
  return Object.freeze({...manifest, skillPath});
}

function frontmatterName(markdown) {
  const match = /^---\s*\nname:\s*([^\n]+)\n/m.exec(markdown);
  const name = match?.[1]?.trim();
  if (!name) invalid("SKILL.md 缺少 frontmatter name");
  return name;
}

/** Load only explicit manifest.json files under the trusted, packaged skills root. */
export async function loadSkillManifests(skillsRoot) {
  const result = new Map();
  const entries = await readdir(skillsRoot, {withFileTypes: true});
  for (const entry of entries) {
    if (!entry.isDirectory()) continue;
    const directory = join(skillsRoot, entry.name);
    let raw;
    try { raw = await readFile(join(directory, "manifest.json"), "utf8"); }
    catch (error) { if (error?.code === "ENOENT") continue; throw error; }
    const manifest = validateSkillManifest(JSON.parse(raw), {skillName: frontmatterName(await readFile(join(directory, "SKILL.md"), "utf8")), skillPath: join(directory, "SKILL.md")});
    if (result.has(manifest.name)) invalid(`重复 Skill ${manifest.name}`);
    result.set(manifest.name, manifest);
  }
  return result;
}
