import { chromium } from "playwright";
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import fs from "node:fs";
const b = await chromium.launch({ channel: "chrome" }),
  D = process.env.A;
try {
  const p = await b.newPage({
    offline: true,
    viewport: { width: 1280, height: 810 },
    deviceScaleFactor: 2,
  });
  p.setDefaultTimeout(4000);
  const problems = [];
  p.on("pageerror", (e) => problems.push(e.message));
  p.on("request", (r) => {
    if (/^http/.test(r.url())) problems.push("external");
  });
  await p.goto(
    pathToFileURL((process.env.OUT || D) + "/曜核-对话栏-A6.html").href,
  );
  const el = (s) => p.locator(s),
    click = (t) =>
      p.getByRole("button", { name: t, exact: true }).last().click(),
    assertFits = async () => {
      const bad = await p.evaluate(() =>
        [
          ...document.querySelectorAll(
            ".refs,.refline,.timecode,.bubble,.entry,.toolbar,.pending,.chat,.history",
          ),
        ]
          .filter((n) => n.clientWidth && n.scrollWidth > n.clientWidth + 1)
          .map((n) => n.className),
      );
      assert.deepEqual(bad, []);
    };
  const snap = async (filename) =>
    el(".chat").screenshot({ path: D + "/" + filename + ".png" });
  await click("调整对话栏宽度");
  await el(".width .popup button").first().click();
  await snap("narrow");
  const style = await el("article")
    .first()
    .evaluate((e) => [
      getComputedStyle(e).fontSize,
      getComputedStyle(e).lineHeight,
      e.querySelector(".refs").getBoundingClientRect().bottom <=
        e.querySelector(".userText").getBoundingClientRect().top,
    ]);
  assert.deepEqual(style, ["14px", "22px", true]);
  const rb = await el("article .refs").boundingBox(),
    body = await el("article .userText").boundingBox();
  assert.equal(rb.x, body.x + 6);
  assert.equal(body.y - rb.y - rb.height, 6);
  assert.equal(rb.height, 24);
  assert.deepEqual(
    await el("article .refname").evaluate((n) => [
      getComputedStyle(n).fontSize,
      getComputedStyle(n).fontWeight,
    ]),
    ["11.5px", "400"],
  );
  await el("article .look").click();
  await p.waitForFunction(() => {
    let e = document.querySelector(".viewer video");
    return e && e.readyState >= 2 && e.currentTime >= 12;
  });
  await p.keyboard.press("Escape");
  await el(".viewer").waitFor({ state: "hidden" });
  await click("选择演示场景");
  await click("试用五项引用");
  await el(".ProseMirror").fill("把这一段和解说稿、导轨图片对照一下。");
  await snap("draft");
  await assertFits();
  await click("展开全部 5 项引用");
  await assertFits();
  await snap("unfold");
  const pop = await el(".refPopup:popover-open").boundingBox(),
    chat = await el(".chat").boundingBox();
  assert(pop.x >= chat.x + 11 && pop.x + pop.width <= chat.x + chat.width - 11);
  assert(pop.y + pop.height < (await el(".entry").boundingBox()).y);
  assert.equal(await el(".refPopup:popover-open .fullref").count(), 5);
  await el(".refPopup:popover-open .look").nth(2).click();
  await el(".viewer img").evaluate((n) => n.decode());
  await click("下一项");
  assert.match(await el(".viewer").innerText(), /封箱完成/);
  await click("关闭引用");
  await click("展开全部 5 项引用");
  await el(".refPopup:popover-open")
    .getByRole("button", { name: "移除 导轨示意图.jpg" })
    .click();
  assert.equal(await el(".pending .fullref").count(), 4);
  await p.keyboard.press("Escape");
  assert.equal(await el(".pending .refline").count(), 2);
  await click("发送本地消息");
  assert.equal(await el(".pending").count(), 0);
  await el("article:last-child .count").click();
  assert.equal(
    await el("article:last-child .refPopup:popover-open .fullref").count(),
    4,
  );
  await p.keyboard.press("Escape");
  await assertFits();
  await snap("sent");
  await click("预览出箱近景");
  await click("采用镜头");
  await el("article:first-child .look").click();
  assert.match(await el(".viewer").innerText(), /第 3 版/);
  await click("关闭引用");
  await click("选择演示场景");
  await click("回放选镜");
  await click("选择演示场景");
  await click("试用五项引用");
  await el(".ProseMirror").fill("排队示例");
  await click("排队发送");
  await el(".queue summary").click();
  await el(".queue .count").click();
  assert.equal(await el(".queue .refPopup:popover-open .fullref").count(), 5);
  await p.keyboard.press("Escape");
  await assertFits();
  await el(".ProseMirror").fill("草稿未提交");
  await click("立即发送「排队示例」");
  assert.equal(await el(".ProseMirror").textContent(), "草稿未提交");
  await el("article:last-child .count").click();
  assert.equal(
    await el("article:last-child .refPopup:popover-open .fullref").count(),
    5,
  );
  await p.keyboard.press("Escape");
  await click("停止本轮回答");
  await click("添加引用");
  const fileEvent = p.waitForEvent("filechooser");
  await click("添加附件");
  const chooser = await fileEvent;
  assert(chooser.isMultiple());
  await chooser.setFiles([
    {
      name: "特别长的文件名用来检查在极窄的面板里会不会被挤到边框外.jpg",
      mimeType: "image/jpeg",
      buffer: fs.readFileSync(D + "/assets/2.jpg"),
    },
    {
      name: "图像说明.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("示例文字"),
    },
    {
      name: "试机.webm",
      mimeType: "video/webm",
      buffer: fs.readFileSync(D + "/assets/line.webm"),
    },
  ]);
  await el(".pending .count").click();
  assert.equal(await el(".refPopup:popover-open .fullref").count(), 3);
  await p.keyboard.press("Escape");
  await assertFits();
  await el(".pending .look").first().click();
  await el(".viewer img").evaluate((n) => n.decode());
  await click("下一项");
  await el(".viewer .plaintext").waitFor();
  assert.match(await el(".viewer").innerText(), /示例文字/);
  await click("下一项");
  await p.waitForFunction(
    () => document.querySelector(".viewer video")?.readyState > 1,
  );
  await click("关闭引用");
  await p.reload();
  await el(".pending .look").first().click();
  assert.match(await el(".viewer").innerText(), /仅保留文件名/);
  assert(await el(".send").isDisabled());
  await click("关闭引用");
  await assertFits();
  assert.deepEqual(problems, []);
  console.log(
    "PASS 317px, references, history, queue, previews, reload, offline",
  );
} finally {
  await b.close();
}
