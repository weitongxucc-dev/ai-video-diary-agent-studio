import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import postcss from "postcss";

// Migrate existing pages incrementally. New files have zero legacy declarations.
const root = fileURLToPath(new URL("../src/", import.meta.url));
const limits = JSON.parse(readFileSync(new URL("./style-budget.json", import.meta.url)));
const failures = [];
const report = {};
const keys = ["type", "radius", "space", "paint", "motion", "shadow", "important"];
const theme = postcss.parse(readFileSync(root + "app/globals.css", "utf8"));
const tokens = new Set();
theme.walkRules(rule => {
  if (rule.selector === ":root") rule.walkDecls(/^--/, d => tokens.add(d.prop));
});
const design = readFileSync(new URL("../../../DESIGN.md", import.meta.url), "utf8");
for (const [, name] of design.matchAll(/"(--[\w-]+)"/g)) {
  if (!tokens.has(name)) failures.push("DESIGN.md 绑定缺失 " + name);
}

for (const file of readdirSync(root, { recursive: true }).filter(f => f.endsWith(".css")).sort()) {
  const path = file.replaceAll("\\", "/");
  const counts = Object.fromEntries(keys.map(k => [k, 0]));
  const css = postcss.parse(readFileSync(root + file, "utf8"), { from: file });
  css.walkDecls(d => {
    if (path === "app/globals.css" && d.prop.startsWith("--") && d.parent.selector?.startsWith(":root")) return;
    const prop = d.prop.toLowerCase();
    const value = d.value;
    function count(key) {
      if (++counts[key] === (limits[path]?.[key] ?? 0) + 1) {
        failures.push(path + ":" + d.source.start.line + " " + key + " 超过原有数量，请复用共享样式或核对媒体用途");
      }
    }
    if (d.important) count("important");
    if (/\d(?:px|rem|em|pt)\b/i.test(value)) {
      if (/^(font|font-size|line-height)$/.test(prop)) count("type");
      if (/^border.*radius$/.test(prop)) count("radius");
      if (/^(?:(?:row-|column-)?gap|(?:padding|margin)(?:-.+)?)$/.test(prop)) count("space");
    }
    if (/(?:#[a-f\d]{3,8}\b|\b(?:rgba?|hsla?|oklch)\()/i.test(value) && !value.includes("url(")) count("paint");
    if (/^(transition|animation)/.test(prop) && /\d(?:ms|s)\b/.test(value)) count("motion");
    if (/^(box|text)-shadow$/.test(prop) && /\dpx/.test(value)) count("shadow");
    if (path === "components/ui/workbench-controls.module.css") {
      for (const [, name] of value.matchAll(/var\((--[\w-]+)/g)) {
        if (!/^--button-(?:hover-|pressed-)?(?:bg|fg)$/.test(name) && name !== "--available-height" && name !== "--transform-origin" && !tokens.has(name))
          failures.push(path + ":" + d.source.start.line + " 未定义变量 " + name);
      }
    }
  });
  if (Object.values(counts).some(Boolean)) report[path] = counts;
}

if (process.argv.includes("--report")) {
  console.log(JSON.stringify(report, null, 2));
} else if (failures.length) {
  console.error(failures.join("\n"));
  process.exitCode = 1;
} else {
  console.log("Design bindings and per-file CSS limits passed");
}
