#!/usr/bin/env node
// 文档机械校验（零依赖）：
// 1) 活动 Markdown 相对链接与章节锚点（兼容显式 <a id="...">）
// 2) 归档隔离：活动文档不得链接 docs/archive/
// 3) docs/README.md 权威地图登记
// 4) 体积阈值：AGENTS.md <= 120 行，docs/README.md <= 80 行，单份权威文档 <= 400 行
// 5) 无真实 .env 入库
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const archiveRoots = ["docs/archive", "docs/specs/archive"];
const under = (rel, dir) => rel === dir || rel.startsWith(dir + "/");
const archived = (rel) => archiveRoots.some(dir => under(rel, dir));
const SKIP_DIRS = new Set([
  "node_modules", ".git", ".next", "dist", "build", "__pycache__", ".venv",
  ".pytest_cache", ".ruff_cache", ".playwright-cli", "output", ".pnpm-store",
  ".tmp", ".desktop-bin",
]);
const LIMITS = { "AGENTS.md": 120, "docs/README.md": 80, authority: 400 };
const productDocs = ["PRD.md", ...["assets", "workbench", "editing", "controls", "automation"]
  .map((name) => `docs/product/${name}.md`)];

const designDocs = ["foundations", "components", "layouts", "interactions", "patterns"]
  .map(name => `docs/design/${name}.md`);
const errors = [];
const toPosix = (p) => p.split(path.sep).join("/");

function walkMarkdown(dir = ROOT, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.isDirectory()) {
      if (SKIP_DIRS.has(entry.name)) continue;
      walkMarkdown(path.join(dir, entry.name), out);
    } else if (entry.isFile() && entry.name.endsWith(".md")) {
      out.push(path.join(dir, entry.name));
    }
  }
  return out;
}

function maskCode(text) {
  let inFence = false;
  return text.split("\n").map((line) => {
    if (/^\s*(```|~~~)/.test(line)) {
      inFence = !inFence;
      return "";
    }
    if (inFence) return "";
    return line.replace(/`[^`]*`/g, (m) => " ".repeat(m.length));
  }).join("\n");
}

function slugify(heading) {
  return heading.trim().toLowerCase()
    .replace(/[^\p{L}\p{N}\p{M}\s_-]/gu, "")
    .replace(/\s+/g, "-");
}

function anchorsOf(file) {
  const text = fs.readFileSync(file, "utf8");
  const masked = maskCode(text);
  const anchors = new Set();
  for (const m of masked.matchAll(/<a\s+[^>]*\b(?:id|name)\s*=\s*["']([^"']+)["'][^>]*>/gi)) {
    anchors.add(m[1].trim().toLowerCase());
  }
  for (const line of masked.split("\n")) {
    const m = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line);
    if (m) anchors.add(slugify(m[2]));
  }
  return anchors;
}

function lineAt(text, index) {
  return text.slice(0, index).split("\n").length;
}

const linkRe = /!?\[[^\]]*\]\(\s*([^)\s]+)(?:\s+"[^"]*")?\s*\)/g;

function linksOf(file) {
  const raw = fs.readFileSync(file, "utf8");
  const masked = maskCode(raw);
  const found = [];
  for (const m of masked.matchAll(linkRe)) {
    let target = m[1].trim();
    if (target.startsWith("<") && target.endsWith(">")) target = target.slice(1, -1);
    found.push({ target, line: lineAt(masked, m.index) });
  }
  return found;
}

function resolveLocal(file, target) {
  if (/^(https?:|mailto:|tel:|data:|javascript:)/i.test(target)) return null;
  const [beforeHash, ...hashParts] = target.split("#");
  const filePart = beforeHash.split("?")[0];
  const anchor = hashParts.length ? hashParts.join("#") : null;
  if (!filePart) return { abs: file, rel: toPosix(path.relative(ROOT, file)), anchor };
  let decoded = filePart;
  try { decoded = decodeURIComponent(filePart); } catch { /* keep raw */ }
  const abs = decoded.startsWith("/")
    ? path.normalize(path.join(ROOT, decoded))
    : path.normalize(path.join(path.dirname(file), decoded));
  return { abs, rel: toPosix(path.relative(ROOT, abs)), anchor };
}

// ── 收集活动/归档文档 ────────────────────────────────────────────
const allMarkdown = walkMarkdown();
const activeFiles = [];
const archiveFiles = [];
for (const f of allMarkdown) {
  const rel = toPosix(path.relative(ROOT, f));
  if (archived(rel)) archiveFiles.push(rel);
  else activeFiles.push(rel);
}

// ── 1) 链接、锚点与归档隔离 ─────────────────────────────────────
// 临时报告可以生成在 output。评审、需求和排期不得在这里形成第二个入口。
const output = path.join(ROOT, "output");
if (fs.existsSync(output)) {
  for (const file of walkMarkdown(output)) {
    const rel = toPosix(path.relative(ROOT, file));
    if (/需求|开发安排|清单|设计决策|交互走查|评审|审计|竞品调研|功能范围|(?:^|[\/_.-])(?:prd|roadmap|plan|spec|design|review)(?:[\/_.-]|$)/i.test(rel)) {
      errors.push(`${rel}: 请将需求或评审材料移出临时产物区`);
    }
  }
}
let checkedLinks = 0;
let checkedAnchors = 0;
const anchorCache = new Map();
for (const rel of activeFiles) {
  const abs = path.join(ROOT, rel);
  for (const { target, line } of linksOf(abs)) {
    const resolved = resolveLocal(abs, target);
    if (!resolved) continue;
    checkedLinks += 1;
    const where = `${rel}:${line}`;
    if (archived(resolved.rel) || under(resolved.rel, "output")) {
      errors.push(`${where}: 活动文档不得链接归档或临时产物 (${target})`);
      continue;
    }
    if (!fs.existsSync(resolved.abs)) {
      errors.push(`${where}: 相对链接目标不存在 (${target})`);
      continue;
    }
    if (resolved.anchor && resolved.abs.endsWith(".md") && fs.statSync(resolved.abs).isFile()) {
      let anchors = anchorCache.get(resolved.abs);
      if (!anchors) {
        anchors = anchorsOf(resolved.abs);
        anchorCache.set(resolved.abs, anchors);
      }
      let wanted = resolved.anchor;
      try { wanted = decodeURIComponent(wanted); } catch { /* keep raw */ }
      checkedAnchors += 1;
      if (!anchors.has(wanted.trim().toLowerCase())) {
        errors.push(`${where}: 章节锚点不存在 (${target})`);
      }
    }
  }
}

// ── 2) docs/README.md 权威地图登记 ──────────────────────────────
const readmePath = path.join(ROOT, "docs/README.md");
const readmeRel = "docs/README.md";
if (!fs.existsSync(readmePath)) {
  errors.push("缺少 docs/README.md");
} else {
  const registered = new Set();
  for (const { target } of linksOf(readmePath)) {
    const resolved = resolveLocal(readmePath, target);
    if (resolved) registered.add(resolved.rel);
  }
  const mustRegister = ["DESIGN.md", ...productDocs, ...designDocs];
  for (const entry of fs.readdirSync(path.join(ROOT, "docs"), { withFileTypes: true })) {
    if (entry.isFile() && entry.name.endsWith(".md") && entry.name !== "README.md") {
      mustRegister.push(`docs/${entry.name}`);
    }
  }
  for (const extra of ["docs/design/README.md", "docs/specs/_template.md", "docs/lessons-inbox.md"]) {
    if (fs.existsSync(path.join(ROOT, extra))) mustRegister.push(extra);
  }
  for (const doc of [...new Set(mustRegister)].sort()) {
    if (!registered.has(doc)) {
      errors.push(`${readmeRel}: 权威地图未登记文档 ${doc}`);
    }
  }
}

// ── 3) 体积阈值 ─────────────────────────────────────────────────
function lineCount(file) {
  const text = fs.readFileSync(file, "utf8");
  if (text.length === 0) return 0;
  const lines = text.split(/\r?\n/);
  return text.endsWith("\n") ? lines.length - 1 : lines.length;
}

const sizeReport = [];
for (const [rel, max] of Object.entries(LIMITS)) {
  if (rel === "authority") continue;
  const abs = path.join(ROOT, rel);
  if (!fs.existsSync(abs)) {
    errors.push(`体积校验缺文件: ${rel}`);
    continue;
  }
  const count = lineCount(abs);
  sizeReport.push(`${rel} ${count}/${max} 行`);
  if (count > max) errors.push(`${rel}: ${count} 行，超过上限 ${max} 行`);
}
const authorityDocs = new Set([...productDocs, ...designDocs, "docs/design/assistant-composer-scope.md",
  ...activeFiles.filter(rel => under(rel, "docs/specs/active")), "DESIGN.md", ".project-control/active-contract.md"]);
for (const entry of fs.readdirSync(path.join(ROOT, "docs"), { withFileTypes: true })) {
  if (entry.isFile() && entry.name.endsWith(".md") && entry.name !== "README.md") {
    authorityDocs.add(`docs/${entry.name}`);
  }
}
let maxAuthority = { rel: "", count: 0 };
for (const rel of [...authorityDocs].sort()) {
  const abs = path.join(ROOT, rel);
  if (!fs.existsSync(abs)) continue;
  const count = lineCount(abs);
  if (count > maxAuthority.count) maxAuthority = { rel, count };
  if (count > LIMITS.authority) {
    errors.push(`${rel}: ${count} 行，超过单份权威文档上限 ${LIMITS.authority} 行`);
  }
}
sizeReport.push(`单份权威文档最大 ${maxAuthority.rel} ${maxAuthority.count}/${LIMITS.authority} 行`);

// ── 4) 无真实 .env 入库 ─────────────────────────────────────────
let tracked = [];
try {
  const output = execFileSync("git", ["ls-files", "-z"], { cwd: ROOT, encoding: "utf8" });
  tracked = output.split("\0").filter(Boolean);
} catch (error) {
  errors.push(`无法通过 git ls-files 检查 .env 入库: ${error.message}`);
}
const trackedEnv = tracked.filter((p) => {
  const base = path.posix.basename(p);
  if (base === ".env.example") return false;
  return base === ".env" || base.startsWith(".env.");
});
if (trackedEnv.length > 0) {
  for (const p of trackedEnv) errors.push(`检测到真实 .env 被 Git 跟踪: ${p}`);
}

// ── 输出 ────────────────────────────────────────────────────────
if (errors.length > 0) {
  console.error(`[check-docs] FAILED: ${errors.length} 个问题`);
  for (const e of errors) console.error(`  - ${e}`);
  process.exitCode = 1;
} else {
  console.log("[check-docs] 检查通过 ✓");
  console.log(`  活动 Markdown: ${activeFiles.length} 个（归档区 ${archiveFiles.length} 个已排除校验）`);
  console.log(`  相对链接/锚点: ${checkedLinks} 条链接全部存在；${checkedAnchors} 处章节/显式锚点全部可解析`);
  console.log(`  归档隔离: 通过（活动文档未链接归档或临时产物）`);
  console.log(`  docs/README.md 登记: 通过`);
  console.log(`  体积阈值: 通过（${sizeReport.join("；")}）`);
  console.log(`  .env 入库检查: 通过（${tracked.length} 个已跟踪文件中无真实 .env）`);
}
