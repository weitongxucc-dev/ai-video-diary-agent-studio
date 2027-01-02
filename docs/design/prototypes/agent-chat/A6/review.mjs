import { chromium } from "playwright";
import fs from "node:fs";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
const D = process.env.A,
  b = await chromium.launch({ channel: "chrome" }),
  p = await b.newPage({
    offline: true,
    viewport: { width: 1380, height: 832 },
    deviceScaleFactor: 2,
  }),
  q = (x) => p.locator(x),
  click = (t) =>
    p.getByRole("button", { name: t, exact: true }).first().click(),
  go = (x) => q(x).first().click(),
  key = (k) => p.keyboard.press(k),
  wait = (ms) => p.waitForTimeout(ms),
  type = (s) => p.keyboard.insertText(s),
  edit = q(".ProseMirror"),
  errors = [];
p.on("pageerror", (e) => errors.push(e.message));
p.on("request", (r) => {
  if (/^https?:/.test(r.url())) errors.push(r.url());
});
p.setDefaultTimeout(4200);
const open = async () => {
  await p.goto(
    pathToFileURL((process.env.OUT || D) + "/曜核-对话栏-A6.html").href,
  );
  await p.waitForFunction(
    () => document.querySelector("video")?.readyState > 1,
  );
};
const snap = async (name, sel = ".chat", bottom = 0) => {
  await p.mouse.move(1110, 50);
  await wait(200);
  const clip = await q(sel).boundingBox();
  if (bottom) {
    clip.y += clip.height - bottom;
    clip.height = bottom;
  }
  await p.screenshot({ clip, path: D + "/" + name + ".png" });
};
try {
  await open();
  await snap("default");
  await snap("workspace", ".studio");
  assert.equal(await q("footer").innerText(), "");
  assert.equal(await q(".ask svg").count(), 0);
  await go(".shot");
  await go(".ask");
  assert.equal(await edit.textContent(), await q(".ask").innerText());
  assert.equal(await q("article").count(), 1);
  assert(await q(".flag").isVisible());
  await snap("follow", ".chat", 220);
  await key("Enter");
  await q("article:last-child footer").waitFor();
  assert.equal(
    await q("article:last-child .userText").textContent(),
    "为什么选近景？",
  );
  assert(await q(".flag").isVisible());
  await edit.fill("不改声音");
  await go(".ask");
  assert.equal(await edit.textContent(), "不改声音\n为什么选近景？");
  await edit.fill("");
  await click("采用镜头");
  await go(".traceBtn");
  await snap("history-version", ".studio");
  await go(".trace section:nth-of-type(2) button");
  await p.waitForFunction(
    () => document.querySelector(".viewer video")?.currentTime === 12,
  );
  assert.match(await q(".viewer").innerText(), /整线远景[\s\S]*第 3 版/);
  await snap("origin", ".studio");
  await click("关闭来源");
  await click("剪辑");
  assert.match(
    await q(".clips button").last().getAttribute("title"),
    /出箱近景/,
  );
  assert.match(await q(".timeline").innerText(), /第 4 版/);
  console.log(
    "PASS follow-up text, no autosend, preview, draft, original frame and adopted edit",
  );
  await edit.click();
  for (const [mark, term] of [
    ["@", "出箱"],
    ["/", "比对"],
  ]) {
    await type(mark);
    await type(term);
    assert.equal(await q(".chooser button").count(), mark === "@" ? 2 : 1);
    await key("Enter");
    assert.equal(await q("article").count(), 2);
  }
  assert.equal(await q(".pending .refline").count(), 2);
  await go(".pending .detach");
  await go(".pending .detach");
  await edit.focus();
  await type("@");
  await type("不存在的片段");
  await key("Enter");
  assert.equal(await q("article").count(), 2);
  await key("Escape");
  await edit.fill("");
  await type("test");
  await type("@");
  assert.equal(await q(".chooser").count(), 0);
  await edit.fill("");
  await type("把");
  await type("@");
  await type("进箱");
  await key("Enter");
  await type("换成");
  await type("@");
  await type("出箱");
  await snap("filter", ".chat", 208);
  await key("ArrowDown");
  await key("Enter");
  assert.equal(await q(".editor6 .atom").count(), 2);
  await key("Meta+z");
  await p.waitForFunction(
    () => document.querySelectorAll(".editor6 .atom").length === 1,
  );
  await key("Meta+Shift+z");
  await p.waitForFunction(
    () => document.querySelectorAll(".editor6 .atom").length === 2,
  );
  await snap("inline", ".chat", 186);
  await p.reload();
  assert.equal(await q(".editor6 .atom").count(), 2);
  await go(".send");
  assert.equal(
    await q("article:last-child .userText").textContent(),
    "把进箱俯拍换成出箱近景",
  );
  await go("article:last-child .atom");
  assert.match(await q(".viewer").innerText(), /进箱俯拍/);
  await click("关闭来源");
  console.log(
    "PASS @ and / queries, Escape, empty matches, email, A to B, undo, redo, restored atoms",
  );
  await q("input[type=file]")
    .last()
    .setInputFiles({
      name: "原稿.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("新稿"),
    });
  await edit.fill("对照原稿");
  await p.reload();
  assert(await q(".send").isDisabled());
  await edit.press("Enter");
  assert.equal(await q("article").count(), 3);
  await snap("offline-file", ".chat", 236);
  const choose = p.waitForEvent("filechooser");
  await click("重选");
  await (
    await choose
  ).setFiles({
    name: "更新稿.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("第二版"),
  });
  assert.equal(await edit.textContent(), "对照原稿");
  assert(await q(".send").isEnabled());
  await go(".pending .look");
  await q(".plaintext").waitFor();
  assert.match(await q(".viewer").innerText(), /第二版/);
  await click("关闭引用");
  await go(".send");
  await click("调整对话栏宽度");
  await q(".width button").filter({ hasText: "317" }).last().click();
  await click("选择演示场景");
  await click("试用五项引用");
  await edit.fill("按这几份材料调整节奏");
  await snap("compact-draft", ".chat", 220);
  assert.equal(await q(".pending .refline").count(), 2);
  assert.equal(await q(".pending .count").textContent(), "+3");
  assert(
    await q(".pending .refname").evaluateAll((ns) =>
      ns.every((n) => n.scrollWidth <= n.clientWidth + 1),
    ),
  );
  for (const c of ["model", "mode", "add"]) {
    await go("." + c + "Trigger");
    await wait(180);
    const r = await q(".card4").boundingBox();
    assert(r.y + r.height <= (await q(".pending").boundingBox()).y);
    if (c === "add") {
      await click("引用素材");
      await q(".library6 input").fill("手册");
      assert.equal(await q(".library6 [role=option]").count(), 1);
      await click("返回");
      assert.equal(await q(".addList button").count(), 4);
    }
    await key("Escape");
  }
  console.log(
    "PASS missing attachments blocked, reselected, previewed, compact chips, panel positions and nested picker",
  );
  await go(".send");
  await click("深色外观");
  const requests = [
    "开头用输送线全景",
    "保留前两秒原声",
    "出箱近景提前半秒",
    "可以对比两个结尾吗？",
    "导轨那一段再长一点",
    "字幕换成英文",
    "最后四秒出箱完整吗？",
    "中间留一拍",
    "出箱动作要和旁白对齐",
    "先看原来的版本",
    "旁白下面的音乐轻一些",
    "只检查字幕断行",
    "出箱时保留机器原声",
    "机头的原声能再轻一点吗？",
    "结尾原声淡出",
    "再看看完整的片子",
  ];
  for (const request of requests) {
    await edit.fill(request);
    await go(".send");
  }
  await edit.fill("结尾再留半秒");
  await click("查找对话");
  await q(".dir6 input").fill("原声");
  await snap("directory");
  await key("ArrowDown");
  await key("Enter");
  await q(".back6").waitFor();
  assert.match(await q("article.hit6").innerText(), /出箱时保留机器原声/);
  await click("返回原位");
  assert.equal(await edit.textContent(), "结尾再留半秒");
  await wait(100);
  assert(
    await q(".history").evaluate(
      (e) => e.scrollHeight - e.scrollTop - e.clientHeight < 3,
    ),
  );
  await edit.fill("");
  await click("选择演示场景");
  await click("试用五项引用");
  await snap("draft-dark", ".chat", 220);
  assert.deepEqual(errors, []);
  console.log(
    "PASS 21 turns, search, keyboard navigation, return to original, no network or JS errors",
  );
  fs.writeFileSync(
    D + "/environment.txt",
    "Chrome " +
      b.version() +
      " · " +
      process.platform +
      " " +
      process.arch +
      " · Node " +
      process.version +
      " · offline file://",
  );
} catch (e) {
  console.error(errors);
  await p.screenshot({ path: D + "/failed6.png", scale: "css" });
  throw e;
} finally {
  await b.close();
}
