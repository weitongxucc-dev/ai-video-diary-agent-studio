import { chromium } from "playwright";
import fs from "node:fs";
const D = process.env.A,
  b = await chromium.launch({ channel: "chrome" }),
  p = await b.newPage({
    offline: true,
    viewport: { width: 1363, height: 908 },
    deviceScaleFactor: 2,
  });
const shot = (name, title) =>
  "<figure><figcaption>" +
  title +
  '</figcaption><img src="data:image/png;base64,' +
  fs.readFileSync(D + "/" + name + ".png").toString("base64") +
  '"></figure>';
await p.setContent(`<meta charset="utf-8"><style>
body{margin:26px 40px;background:#f3f4f6;color:#20242b;font:14px/22px system-ui,"PingFang SC",sans-serif}
header{display:flex;align-items:baseline;gap:15px;font-size:19px;font-weight:600;line-height:28px;margin-bottom:18px}
header small{font-size:13px;font-weight:400;color:#556073}
main{display:grid;grid-template-columns:451px 451px 317px;gap:32px}
figure{margin:0}figcaption{font-size:13px;height:30px;color:#505b69;font-weight:500}img{display:block;width:100%;border-radius:12px;box-shadow:0 0 0 1px #1621310e,0 3px 10px #192f5408}
section{display:flex;flex-direction:column;justify-content:space-between}</style>
<header>曜核 · 对话栏 A6<small>离线样板　/　实测画面</small></header><main>
${shot("default", "回答与候选镜头")}
<section>${shot("follow", "追问先写入草稿")}${shot("filter", "在句中查找镜头")}${shot("inline", "保留两个镜头的位置")}</section>
${shot("directory", "窄栏查找历史对话")}</main>`);
await p.screenshot({ path: D + "/对照.png", fullPage: true });
await p.screenshot({ path: D + "/small.png", fullPage: true, scale: "css" });
await b.close();
