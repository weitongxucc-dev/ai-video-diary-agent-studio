import { chromium } from "playwright";
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
const b = await chromium.launch({ channel: "chrome" }),
  url = pathToFileURL(process.env.A + "/曜核-对话栏-A6.html").href;
async function test(name, fn, width = 1370, height = 820) {
  const p = await b.newPage({ viewport: { width, height }, offline: true });
  const errors = [];
  p.setDefaultTimeout(3500);
  p.on("pageerror", (e) => errors.push(e.message));
  p.on("request", (r) => {
    if (/^http/.test(r.url())) errors.push("external");
  });
  const el = (x) => p.locator(x),
    btn = (x) => p.getByRole("button", { name: x, exact: true }),
    click = async (x) => btn(x).last().click(),
    wait = (ms) => p.waitForTimeout(ms),
    key = (x) => p.keyboard.press(x),
    scenario = async (x) => {
      await click("选择演示场景");
      await p.locator(".scenes .popup button").filter({ hasText: x }).click();
    },
    snap = (x) => p.screenshot({ path: process.env.A + "/" + x + ".png" }),
    pos = () =>
      el(".history").evaluate((e) => [
        e.scrollTop,
        e.scrollHeight - e.clientHeight - e.scrollTop,
      ]);
  try {
    await p.goto(url);
    await p.waitForFunction(
      () => document.querySelector("video")?.readyState > 1,
    );
    await fn({ p, el, btn, click, wait, key, scenario, snap, pos });
    assert.deepEqual(errors, []);
    console.log("PASS", name);
  } catch (err) {
    console.log("FAIL", name, err.stack.slice(0, 520), errors);
    process.exitCode = 1;
    await snap("err-" + name);
  } finally {
    await p.close();
  }
}
try {
  await Promise.all([
    test(
      "keyboard",
      async ({ p, el, btn, click, wait, key, scenario, snap, pos }) => {
        await p.emulateMedia({ reducedMotion: "reduce" });
        const input = el(".ProseMirror");
        await input.focus();
        await input.fill("测");
        await input.dispatchEvent("compositionstart", { data: "测" });
        await key("Enter");
        assert.equal(await el("article").count(), 1);
        await input.dispatchEvent("compositionend", { data: "测" });
        await p.waitForTimeout(100);
        await input.fill("");
        await p.keyboard.insertText("/");
        await key("Enter");
        assert.equal(await el("article").count(), 1);
        await click("移除 比对镜头");
        await input.fill("");
        await click("调整对话栏宽度");
        await el(".width .popup button").first().click();
        await click("选择演示场景");
        await click("回放选镜");
        await wait(300);
        assert.equal(
          await el(".activity").evaluate(
            (e) => getComputedStyle(e).animationName,
          ),
          "none",
        );
        await input.fill("待撤回内容");
        await key("Enter");
        await click("撤回「待撤回内容」");
        assert.equal(await el(".queue").count(), 0);
        await wait(1000);
        await click("停止本轮回答");
        await wait(450);
        assert.equal(await el(".activity").count(), 0);
        await p.evaluate(() => {
          window.copied = [];
          Object.defineProperty(navigator, "clipboard", {
            configurable: true,
            value: { writeText: async (t) => window.copied.push(t) },
          });
        });
        await click("复制回答");
        const copied = await p.evaluate(() => window.copied[0]);
        assert.ok(
          copied.includes("出箱近景") &&
            copied.includes("00:08") &&
            !copied.includes("核对结尾") &&
            !copied.includes("交代整条线"),
        );
        await el(".modeTrigger").click();
        await el(".modeRail input").press("End");
        await el(".modeRail input").press("Enter");
        assert.ok(
          await el(".inspector")
            .innerText()
            .then((x) => x.includes("片段属性")),
        );
        await snap("keyboard");
      },
      1180,
      720,
    ),
    test("desktop", async ({
      p,
      el,
      btn,
      click,
      wait,
      key,
      scenario,
      snap,
      pos,
    }) => {
      await click("预览出箱近景");
      await wait(300);
      await snap("play");
      assert.match(await el(".timeline").innerText(), /试看中/);
      await click("播放");
      await wait(500);
      assert.ok(
        await el("video").evaluate(
          (v) => v.currentTime > 8.1 && v.currentTime < 11,
        ),
      );
      await click("暂停");
      await click("采用镜头");
      await wait(100);
      assert.match(await el(".receipt").innerText(), /第 4 版/);
      await click("撤销上一次换镜");
      assert.match(await el(".timeline").innerText(), /第 5 版/);
      await click("查看本轮轨迹");
      await snap("trace");
      await click("剪辑");
      await click("深色外观");
      await click("选择演示场景");
      await click("回放选镜");
      await wait(2150);
      await el("article:last-child summary").first().click();
      await wait(4000);
      await snap("run");
      await el("article:last-child .disclose").waitFor({ timeout: 6000 });
      assert.equal(
        await el("article:last-child .disclose").getAttribute("aria-expanded"),
        "true",
      );
      assert.ok(
        await el("article:last-child details")
          .first()
          .evaluate((e) => e.open),
      );
      await click("查看回答");
      await wait(2350);
      await snap("done");
    }),
    test(
      "compose",
      async ({ p, el, btn, click, wait, key, scenario, snap, pos }) => {
        const input = el(".ProseMirror"),
          box = el(".entry");
        const bounds = async () => {
          const { y, height } = await box.boundingBox();
          return [y + height, height];
        };
        const start = await bounds();
        await input.focus();
        await p.keyboard.insertText("@");
        await key("ArrowDown");
        await key("ArrowDown");
        await key("Enter");
        assert.match(await el(".composer .refs.pending").innerText(), /进箱/);
        await click("移除 进箱俯拍 · 00:04–00:08");
        await input.fill("甲");
        await key("Shift+Enter");
        assert.equal(await input.textContent(), "甲\n");
        await input.fill("");
        await p.keyboard.insertText("多行草稿\n".repeat(30));
        const bounds2 = await bounds();
        assert.equal(bounds2[0], start[0]);
        assert.ok(bounds2[1] > start[1]);
        assert.ok(
          await input.evaluate(
            (e) =>
              e.scrollHeight > e.clientHeight &&
              getComputedStyle(e).outlineStyle === "none",
          ),
        );
        await input.fill("");
        assert.deepEqual(await bounds(), start);
        await scenario("一句话回答");
        await wait(1050);
        assert.equal(await el("article:last-child details").count(), 0);
        await input.fill("不会丢失的草稿");
        await p.reload();
        assert.equal(await input.textContent(), "不会丢失的草稿");
        await input.focus();
        await key("Enter");
        await wait(120);
        assert.equal(await input.textContent(), "");
        await scenario("运行中追加");
        await input.fill("独立的草稿丁");
        await el(".queue .items .row").last().getByText("立即发送").click();
        assert.equal(await el(".queue .items .row").count(), 1);
        assert.equal(await input.textContent(), "独立的草稿丁");
        await snap("queue");
        await click("停止本轮回答");
        await wait(440);
        await click("继续处理");
        await wait(1050);
        assert.equal(await el(".queue").count(), 0);
        assert.equal(await input.textContent(), "独立的草稿丁");
      },
      1000,
      712,
    ),
    test(
      "recover",
      async ({ p, el, btn, click, wait, key, scenario, snap, pos }) => {
        await scenario("断开与恢复");
        await el("article:last-child .warning").waitFor({ timeout: 9000 });
        await p.reload();
        await click("继续本轮");
        await wait(4700);
        assert.equal(await el("article").count(), 2);
        assert.equal(
          await el("article:last-child .disclose").getAttribute(
            "aria-expanded",
          ),
          "false",
        );
        await scenario("版本冲突");
        await el("article:last-child .warning").waitFor({ timeout: 13000 });
        assert.equal(await el(".choice").count(), 0);
        await snap("stale");
      },
      375,
      730,
    ),
    test(
      "mobile",
      async ({ p, el, btn, click, wait, key, scenario, snap, pos }) => {
        assert.equal((await pos())[0], 0);
        await snap("initial");
        await click("回到最新");
        await click("预览出箱近景");
        await wait(200);
        await snap("mobile");
        assert.ok(await btn("采用镜头").last().isVisible());
        await click("采用镜头");
        await click("返回对话");
        await wait(130);
        assert.ok(await el(".receipt").isVisible());
        await scenario("长文与表格");
        await wait(9350);
        await snap("long");
        await wait(900);
        await el(".ProseMirror").focus();
        await p.keyboard.insertText("长内容\n".repeat(30));
        await wait(150);
        assert.ok((await pos())[1] < 2, "Follow after height change");
        await el(".ProseMirror").fill("");
        await wait(350);
        const h = el(".history");
        await h.hover();
        await p.mouse.wheel(0, -24);
        await wait(280);
        const before = await pos();
        await wait(600);
        assert.equal(before[0], (await pos())[0]);
        await click("回到最新");
        await wait(700);
        const prev = await pos();
        const selection = () =>
          p.evaluate(() => {
            const e = document.querySelector("article:last-child .prose");
            const list = [...e.querySelectorAll("p,th,td,li")];
            const box = document
              .querySelector(".history")
              .getBoundingClientRect();
            const hit = list.find(
              (item) => item.getBoundingClientRect().y > box.y + 22,
            );
            getSelection().selectAllChildren(hit);
            return getSelection().toString();
          });
        const text = await selection();
        await wait(1600);
        assert.equal(await p.evaluate(() => getSelection().toString()), text);
        assert.equal((await pos())[0], prev[0]);
        await snap("selection");
        await el("article:last-child footer").waitFor({ timeout: 12000 });
        assert.equal(await p.evaluate(() => getSelection().toString()), text);
        assert.equal((await pos())[0], prev[0]);
        assert.match(await el("article:last-child").innerText(), /1920\*1080/);
        await click("回到最新");
        assert.ok((await pos())[1] < 2);
        await snap("final");
      },
      320,
      550,
    ),
  ]);
} finally {
  await b.close();
}
