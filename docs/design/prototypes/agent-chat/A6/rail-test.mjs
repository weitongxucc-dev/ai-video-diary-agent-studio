import { chromium } from "playwright";
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
const b = await chromium.launch({ channel: "chrome" }),
  D = process.env.A;
try {
  const p = await b.newPage({
    offline: true,
    viewport: { width: 1380, height: 830 },
    deviceScaleFactor: 2,
  });
  p.setDefaultTimeout(3500);
  const errors = [];
  p.on("pageerror", (e) => errors.push(e.message));
  p.on("request", (r) => {
    if (/^http/.test(r.url())) errors.push("external");
  });
  await p.goto(
    pathToFileURL((process.env.OUT || D) + "/曜核-对话栏-A6.html").href,
  );
  const q = (x) => p.locator(x),
    slider = q(".modeRail input"),
    rail = q(".modeRail"),
    entry = q(".entry"),
    edit = q(".ProseMirror");
  const check = async (n) => assert.equal(await slider.inputValue(), String(n));
  const snap = async (name) =>
    entry.screenshot({ path: D + "/" + name + ".png" });
  const trigger = q(".modeTrigger");
  const open = async () => {
    await trigger.click();
    await rail.waitFor();
    await p.waitForTimeout(210);
  };
  const closed = async (n) => {
    await rail.waitFor({ state: "hidden" });
    assert.equal(await trigger.textContent(), ["快捷", "Auto", "专业"][n]);
  };
  await closed(1);
  assert(
    await q(".sent .refname")
      .first()
      .evaluate((el) => el.clientWidth >= el.scrollWidth),
  );
  const bad = await p.evaluate(() => {
    const $ = (x) => document.querySelector(x);
    let bad = [];
    for (let w = 317; w <= 451; w++) {
      $(".studio").style.setProperty("--column", w + "px");
      const t = $(".toolbar"),
        r = $(".modeTrigger");
      if (
        t.scrollWidth > t.clientWidth ||
        r.offsetWidth > 70 ||
        r.offsetWidth < 50 ||
        r.offsetHeight !== 30 ||
        t.offsetHeight !== 32 ||
        $(".entry").offsetHeight !== 94 ||
        $(".chat").offsetWidth !== w
      )
        bad.push([w, t.scrollWidth - t.clientWidth]);
    }
    return bad;
  });
  assert.deepEqual(bad, []);
  console.log("PASS 317–451 px widths, input height 94, toolbar height 32");
  await edit.fill("保留结尾，先预览另一种剪法。");
  await edit.focus();
  await edit.evaluate((e) =>
    getSelection().setBaseAndExtent(e.firstChild, 2, e.firstChild, 4),
  );
  await p.waitForTimeout(60);
  await open();
  await check(1);
  const r = await rail.boundingBox();
  assert.equal(r.width, 128);
  assert.equal(r.height, 30);
  const x = (i) => r.x + (r.width * (i + 0.5)) / 3,
    y = r.y + 24;
  const click = async (i, dy = 9) => {
    await p.mouse.click(x(i), r.y + dy);
    await closed(i);
  };

  await snap("light");
  await edit.focus();
  await edit.evaluate((e) =>
    getSelection().setBaseAndExtent(e.firstChild, 2, e.firstChild, 4),
  );
  await p.waitForTimeout(60);
  await click(0);
  assert.equal(
    await edit.evaluate(
      (e) =>
        document.activeElement === document.querySelector(".modeTrigger") &&
        (e.focus(),
        getSelection().anchorOffset === 2 && getSelection().focusOffset === 4),
    ),
    true,
  );
  await p.waitForTimeout(190);
  await snap("quick");
  await open();
  await click(2, 24);
  await open();
  await p.waitForTimeout(210);
  const thumb = await q(".trackLine b").boundingBox();
  assert.equal(thumb.width, 9);
  assert(Math.abs(thumb.x + 4.5 - x(2)) < 1);
  await p.mouse.move(x(2), y);
  await p.mouse.down();
  await p.mouse.move(x(0.4), y, { steps: 9 });
  const midway = await q(".trackLine b").boundingBox();
  assert(Math.abs(midway.x + 4.5 - x(0.4)) < 1);
  await p.mouse.up();
  await closed(0);
  await open();
  await p.mouse.move(x(0), y);
  await p.mouse.down();
  await p.mouse.move(x(2) + 40, y + 42, { steps: 9 });
  await p.mouse.up();
  await closed(2);
  await open();
  await slider.focus();
  for (const [key, n] of [
    ["ArrowLeft", 1],
    ["Home", 0],
    ["End", 2],
    ["ArrowLeft", 1],
    ["ArrowRight", 2],
  ]) {
    await slider.press(key);
    await check(n);
  }
  assert.equal(await edit.textContent(), "保留结尾，先预览另一种剪法。");
  await slider.press("Enter");
  await closed(2);
  await p.getByTitle("深色外观").click();
  await open();
  await p.waitForTimeout(220);
  await snap("dark");
  await p.emulateMedia({ reducedMotion: "reduce" });
  assert.match(
    await q(".trackLine b").evaluate(
      (e) => getComputedStyle(e).transitionDuration,
    ),
    /^0s/,
  );
  await click(1, 24);
  await p.getByTitle("选择演示场景").click();
  await p.getByText("试用五项引用", { exact: true }).click();
  await open();
  const box = await rail.boundingBox();
  await p.mouse.click(box.x + 106, box.y + 8);
  await closed(2);
  assert.equal(await q(".pending .fullref").count(), 5);
  assert.equal(await edit.textContent(), "保留结尾，先预览另一种剪法。");
  console.log(
    "PASS default, label, track, drag, overshoot, arrows, Home/End, selection, draft, theme, reduced motion",
  );
  await q(".pending .count").click();
  await q(".refPopup:popover-open").waitFor();
  await q(".pending .count").click();
  await q(".refPopup:popover-open").waitFor({ state: "hidden" });
  await q(".chat").screenshot({ path: D + "/dark-chat.png" });
  for (const [w, n] of [
    [200, 1],
    [280, 1],
    [320, 2],
    [400, 2],
    [440, 3],
    [520, 3],
    [570, 4],
    [600, 4],
    [660, 5],
  ]) {
    await q(".composer").evaluate((e, w) => {
      e.style.width = w + "px";
      e.style.boxSizing = "content-box";
    }, w);
    await p.waitForFunction(
      ({ n, width }) => {
        const rows = document.querySelectorAll(".pending .refline");
        return (
          rows.length === n && rows[0].getBoundingClientRect().width === width
        );
      },
      { n, width: w < 330 ? 108 : 120 },
    );
    if (n !== 5)
      assert.equal(await q(".pending .count").textContent(), "+" + (5 - n));
    else assert.equal(await q(".pending .count").count(), 0);
    assert.equal(
      (await q(".pending .refline").first().boundingBox()).width,
      w < 330 ? 108 : 120,
    );
    assert.equal((await q(".pending").boundingBox()).height, 24);
  }
  assert.deepEqual(errors, []);
  console.log(
    "PASS 5 reference items at 200–660 px, 108/120 x 24, no external request",
  );
} finally {
  await b.close();
}
