import { chromium } from "playwright";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
const D = process.env.A,
  b = await chromium.launch({ channel: "chrome" }),
  p = await b.newPage({
    offline: true,
    viewport: { width: 1380, height: 830 },
    deviceScaleFactor: 2,
  });
p.setDefaultTimeout(4000);
const issues = [];
p.on("pageerror", (e) => issues.push(e.message));
p.on("request", (r) => {
  if (/^http/.test(r.url())) issues.push(r.url());
});
const q = (x) => p.locator(x),
  btn = (name) => p.getByRole("button", { name, exact: true }),
  click = (name) => btn(name).click(),
  key = (k) => p.keyboard.press(k);
const model = q(".modelTrigger"),
  opt = (t) => q(".modelRows [role=option]").filter({ hasText: t }),
  search = q(".search4 input"),
  edit = q(".ProseMirror");
const ready = async () => {
  await q(".modelCard").waitFor();
  await p.waitForTimeout(190);
};
async function snap(n, element) {
  await p.waitForTimeout(180);
  const path = D + "/" + n + ".png";
  if (element) return q(element).screenshot({ path });
  const c = await q(".chat").boundingBox(),
    panel = await q(".card4").first().boundingBox();
  await p.screenshot({
    path,
    clip: {
      x: 0,
      y: Math.max(0, panel.y - 28),
      width: Math.max(c.x + c.width + 8, panel.x + panel.width + 22),
      height: c.y + c.height + 32 - panel.y,
    },
  });
}
async function width(w) {
  await click("调整对话栏宽度");
  await q(".width .popup button")
    .filter({ hasText: String(w) })
    .click();
  assert.equal((await q(".chat").boundingBox()).width, w);
}
const exit = async () => {
  await key("Escape");
  await q(".card4").waitFor({ state: "hidden" });
};
const scene = async (name) => {
  await click("选择演示场景");
  await click(name);
};
try {
  await p.goto(
    pathToFileURL((process.env.OUT || D) + "/曜核-对话栏-A6.html").href,
  );
  await q(".toolbar").waitFor();
  await p.mouse.move(1024, 36);
  await p.screenshot({ path: D + "/studio.png" });
  assert(await q(".send").isDisabled());
  for (const w of [600, 451, 390, 375, 317]) {
    await width(w);
    await p.mouse.move(1100, 30);
    await snap("idle-" + w, ".entry");
    await model.click();
    await ready();
    const panel = await q(".modelCard").boundingBox(),
      anchor = await model.boundingBox();
    assert(
      panel.x >= 10 &&
        panel.y > 0 &&
        Math.abs(
          panel.y + panel.height - (await q(".entry").boundingBox()).y + 8,
        ) < 2,
    );
    assert(
      Math.abs(panel.x - Math.max(12, anchor.x + anchor.width - panel.width)) <
        2,
    );
    assert(await search.evaluate((e) => e === document.activeElement));
    await snap("picker-" + w);
    if (w === 451) await p.screenshot({ path: D + "/studio-picker.png" });
    await exit();
    assert(
      await model.evaluate((e) => document.activeElement === e),
      "focus return",
    );
    await click("添加引用");
    assert.deepEqual(
      await q(".addList button").evaluateAll((bs) =>
        bs.map((b) => b.childNodes[1].textContent),
      ),
      ["添加附件", "引用素材", "选择技能", "剪辑设置"],
    );
    assert.equal(
      await q(
        ".toolbar .quick,.toolbar .paramsTrigger,.toolbar .modeRail",
      ).count(),
      0,
    );
    assert(await q(".voiceTrigger").isVisible());
    if (w === 451) await snap("menu");
    if (w === 317) await snap("compact");
    await exit();
  }
  console.log(
    "PASS five widths, anchored panels, overflow menu, focus, disabled",
  );
  await width(451);
  await edit.fill("保留原声，先看两个结尾。");
  await click("选择演示场景");
  await click("试用五项引用");
  await edit.focus();
  await edit.evaluate((e) =>
    getSelection().setBaseAndExtent(e.firstChild, 2, e.firstChild, 4),
  );
  await p.waitForTimeout(60);
  await model.hover();
  await snap("hover", ".entry");
  await model.click();
  await ready();
  await click("Anthropic");
  assert.equal(await q(".modelRows button").count(), 2);
  await search.fill("unlisted");
  await q(".empty4").waitFor();
  await snap("none");
  await search.fill("sonnet");
  await key("Enter");
  assert.match(await model.getAttribute("title"), /Sonnet/);
  assert(await q(".modelCard").isVisible());
  const level = q(".level4 input");
  await level.press("End");
  assert.equal(await level.getAttribute("aria-valuetext"), "高");
  await click("清空搜索");
  await opt("GPT-6.2 Sol").click();
  assert.equal(await level.count(), 0);
  await opt("GPT-6.1 Terra").click();
  assert.match(await q(".effort4").innerText(), /暂时/);
  await click("DeepSeek");
  await opt("V4 Pro").click();
  await p.getByRole("switch").click();
  assert.match(await model.getAttribute("title"), /关闭/);
  await exit();
  await q(".usageTrigger").click();
  assert.match(await q(".usageCard").innerText(), /8%/);
  await snap("capacity");
  await click("演示整理上下文");
  assert.match(await q(".usageCard").innerText(), /已演示整理/);
  await exit();
  assert.equal(await edit.textContent(), "保留原声，先看两个结尾。");
  await edit.focus();
  await p.waitForFunction(() => getSelection().toString() === "原声");
  assert.deepEqual(
    await edit.evaluate((e) => [
      getSelection().anchorOffset,
      getSelection().focusOffset,
    ]),
    [2, 4],
  );
  assert.equal(await q(".pending .fullref").count(), 5);
  await model.click();
  await search.fill("6.2");
  await key("ArrowDown");
  await key("Enter");
  assert.match(await model.getAttribute("title"), /Sol/);
  await q(".usageTrigger").click();
  assert.equal(await q(".card4").count(), 1);
  assert.match(await q(".usageCard").innerText(), /无法获取/);
  await exit();
  await model.click();
  await opt("Claude Sonnet").click();
  assert.equal(await level.getAttribute("aria-valuetext"), "高");
  await click("恢复模型默认强度");
  assert.equal(await level.getAttribute("aria-valuetext"), "中");
  const track = await level.boundingBox();
  await p.mouse.move(track.x + track.width / 2, track.y + 15);
  await p.mouse.down();
  await p.mouse.move(track.x + track.width - 6, track.y + 15, { steps: 5 });
  await p.mouse.up();
  assert.equal(await level.getAttribute("aria-valuetext"), "高");
  await exit();
  console.log(
    "PASS search, filter, keyboard, slider and switch, saved levels, capacity, preserved selection & 5 references",
  );
  await click("深色外观");
  await model.click();
  await ready();
  await snap("night");
  await exit();
  await scene("仅三个模型");
  await model.click();
  await ready();
  assert.equal(await q(".modelRows button").count(), 3);
  assert.equal(await search.count(), 0);
  await snap("few");
  await exit();
  await scene("模拟目录读取失败");
  await model.click();
  await ready();
  assert.match(await q(".modelCard").innerText(), /读取失败/);
  await snap("fail");
  await click("重新读取");
  await opt("Claude Sonnet").waitFor();
  assert.equal(
    await opt("Claude Sonnet").getAttribute("aria-selected"),
    "true",
  );
  await exit();
  await scene("完整目录");
  await click("浅色外观");
  await click("添加引用");
  await click("剪辑设置");
  await click("9:16");
  await click("中英双语");
  await snap("parameters");
  await exit();
  await click("先看效果");
  await btn("采用镜头").waitFor();
  assert.equal(await edit.textContent(), "保留原声，先看两个结尾。");
  assert.match(await q(".rightPane .bar").innerText(), /第 3 版/);
  await width(317);
  await click("语音输入");
  await click("模拟语音输入");
  await snap("voice");
  await click("结束并查看示例文字");
  await click("取消");
  assert.equal(await edit.textContent(), "保留原声，先看两个结尾。");
  await click("语音输入");
  await click("模拟语音输入");
  await click("结束并查看示例文字");
  await click("插入草稿");
  assert.match(await edit.textContent(), /先给我看两个版本/);
  await click("发送本地消息");
  assert.match(
    await q("article:last-child .saved6").getAttribute("title"),
    /Sonnet · 高 · 9:16 · 中英双语/,
  );
  await p.reload();
  assert.match(await model.getAttribute("title"), /Sonnet/);
  console.log(
    "PASS dark, small directory, failure, retry, preview only, settings snapshot, simulated voice, reload",
  );
  await click("选择演示场景");
  await click("回放选镜");
  assert(await model.isDisabled());
  assert(await q(".halt").isVisible());
  assert(!(await q(".send").isVisible()));
  await edit.fill("请再补上英文字幕");
  await snap("running", ".entry");
  assert((await q(".halt").isVisible()) && (await q(".send").isVisible()));
  await click("排队发送");
  await q(".queue summary").click();
  assert.match(await q(".queue").innerText(), /Sonnet/);
  await click("停止本轮回答");
  await q(".halt").waitFor({ state: "hidden" });
  assert(await model.isEnabled());
  await p.setViewportSize({ width: 320, height: 540 });
  await model.click();
  await ready();
  const mob = await q(".modelCard").boundingBox();
  assert(mob.x >= 0 && mob.x + mob.width <= 320 && mob.y >= 0);
  await p.screenshot({ path: D + "/small-window.png" });
  assert.deepEqual(issues, []);
  console.log(
    "PASS pause controls, queue, snapshot, 320px viewport, no external requests or page errors",
  );
} catch (e) {
  console.log(issues);
  await p.screenshot({ path: D + "/fault.png" });
  throw e;
} finally {
  await b.close();
}
