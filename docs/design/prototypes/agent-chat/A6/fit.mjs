import { chromium } from "playwright";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
const D = process.env.A,
  b = await chromium.launch({ channel: "chrome" });
try {
  const p = await b.newPage({
    offline: true,
    viewport: { width: 1440, height: 840 },
  });
  await p.goto(pathToFileURL(D + "/曜核-对话栏-A6.html").href);
  const data = await p.evaluate(() => {
    const root = document.querySelector(".studio"),
      t = document.querySelector(".toolbar"),
      out = [],
      q = (s) => t.querySelector(s);
    function check() {
      for (let w = 317; w <= 600; w++) {
        root.style.setProperty("--column", w + "px");
        if (
          t.scrollWidth > t.clientWidth ||
          t.offsetHeight !== 32 ||
          q(".modeRail") ||
          !q(".modeTrigger").offsetWidth ||
          !q(".voiceTrigger").offsetWidth
        )
          out.push(["layout", w]);
        const label = q(".modelTrigger");
        if (
          [...label.children].some(
            (n) => n.offsetWidth && n.scrollWidth > n.clientWidth + 1,
          )
        )
          out.push([t.classList.contains("extra4") ? "busy" : "idle", w]);
      }
    }
    q(".grade4").textContent = "高";
    q(".abbr4").textContent = "GPT-6.3";
    check();
    t.classList.add("extra4", "live4");
    const stop = q(".send").cloneNode(true);
    stop.className = "tool halt";
    q(".send").before(stop);
    q(".tiny4").textContent = "GPT-6.3";
    check();
    q(".grade4").textContent = "最高";
    q(".grade4").classList.add("long4");
    check();
    stop.remove();
    t.classList.remove("extra4", "live4");
    check();
    return out;
  });
  const bounds = [];
  for (const [key, w] of data) {
    let last = bounds.at(-1);
    if (last && last.key === key && last.end + 1 === w) last.end = w;
    else bounds.push({ key, start: w, end: w });
  }
  console.log("Truncation or layout failures", bounds.slice(0, 20));
  assert.equal(data.length, 0);
  console.log(
    "PASS width sweep: 317–600, 284 widths, both idle and queue layouts including long labels",
  );
} finally {
  await b.close();
}
