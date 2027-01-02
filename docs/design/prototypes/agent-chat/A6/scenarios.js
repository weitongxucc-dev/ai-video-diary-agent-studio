export const shots = ["输送线全景", "进箱俯拍", "出箱近景", "整线远景"];
export const notes = [
  "纸箱沿输送线进入设备。",
  "两侧导轨将纸箱引向机头。",
  "纸箱从机头下方通过。",
  "封箱完成，纸箱送往下一站。",
];
export const stamp = (s) => "00:" + String(Math.floor(s)).padStart(2, "0");
export const span = (i) => stamp(4 * i) + "–" + stamp(4 * i + 4);
export const label = (i) => shots[i] + " · " + span(i);
export const prompts = {
  pick: "结尾想回放一次出箱动作。从片里找两个镜头，先别换。",
  short: "这段片子一共多长？",
  why: "为什么选近景？",
  long: "帮我逐镜核对这条片子，整理出双语文稿和画面建议。",
  stale: "先给我看两个收尾镜头。期间模拟另一位同事修改了结尾。",
  lost: "帮我比较两个镜头，模拟中途断开连接。",
  batch: "先逐镜核对，再排队两条补充要求。",
};
export const names = {
  pick: "回放选镜",
  short: "一句话回答",
  why: "追问选镜理由",
  long: "长文与表格",
  batch: "运行中追加",
  lost: "断开与恢复",
  stale: "版本冲突",
};
export const isPick = (k) => ["pick", "stale", "lost"].includes(k);
export const checks = [
  {
    id: 1,
    desc: "先看结尾在交代什么，再找能看清出箱动作的画面。",
    title: "核对结尾",
    rows: [3],
  },
  {
    id: 2,
    desc: "全景能交代整条线，但机头太小。我会对照纸箱通过机头前后的两个角度。",
    title: "比较候选镜头",
    rows: [1, 2],
  },
];
export function answer(k) {
  if (k === "short") return "整条片子 **16 秒**，共 4 个镜头。";
  if (k === "why")
    return "近景能同时看清**出口和箱体**，观众能看到纸箱完整出来。俯拍在纸箱进入机头后就切走了。";
  if (isPick(k))
    return "建议用**出箱近景**。纸箱从机头下方出来时，箱体和出口能同时看清。\n\n原片还没改。可以先看两段的差别。";
  return (
    "这条片子共 **16 秒**。建议把最后一句留给结果，让前面三句跟着纸箱的动作走。\n\n### 镜头与文稿\n\n| 时间 | 画面 | 字幕建议 |\n| --- | --- | --- |\n" +
    shots
      .map((s, i) => "| " + stamp(i * 4) + " | " + s + " | " + notes[i] + " |")
      .join("\n") +
    "\n\n### 英文字幕\n\n1. Boxes move along the conveyor.\n2. Side guides align each box.\n3. Each box passes under the sealing head.\n4. The sealed box moves to the next station.\n\n### 哪些地方值得改\n\n**开场**先留出半秒给观众看清输送方向，减少画面与讲解同时起步的压力。\n\n**中段**让“导轨”跟俯拍一起出现。切到近景时，观众已经知道应该看哪里。\n\n**结尾**可以保留全景说明去向。如果更在意动作细节，就在近景上多停一会儿。\n\n> 字幕只描述示例画面。设备参数仍需对照产品手册。\n\n### 交付前再看两点\n\n- 在 1920*1080 和手机预览里各查一次双语断行。\n- 保留产品代号，例如 `FX_20`，不要把下划线当成排版标记。"
  );
}
// Only explicit scenarios enter playback. No language classification or service calls.
export function script(k) {
  const events = [],
    push = (ms, value) => events.push({ ms, value });
  if (k !== "short" && k !== "why") {
    const long = !isPick(k);
    push(900, {
      phase: "正在核对结尾",
      intro: long
        ? "我会按时间顺序核对每个镜头，再给出中英文文稿。"
        : checks[0].desc,
    });
    push(850, {
      groups: [{ ...checks[0], done: [] }],
      phase: "正在查看原镜头",
    });
    push(1450, { groups: [{ ...checks[0], done: [3] }], phase: "正在思考" });
    push(900, {
      finding: long
        ? "结尾交代了纸箱的去向。接着看前面三个动作有没有和字幕对齐。"
        : checks[1].desc,
    });
    const rows = long ? [0, 1, 2] : [1, 2],
      order = long ? [2, 0, 1] : [2, 1];
    for (let i = 0; i <= rows.length; i++) {
      push(i ? 1200 : 800, {
        groups: [
          { ...checks[0], done: [3] },
          {
            ...checks[1],
            title: long ? "核对前三段" : checks[1].title,
            rows,
            done: order.slice(0, i),
          },
        ],
        phase:
          i === rows.length
            ? "正在整理建议"
            : "正在核对 " + rows.length + " 段画面",
        disconnect: k === "lost" && i === 1,
      });
    }
  }
  const chunks = Array.from(answer(k));
  for (let i = 0; i < chunks.length; i += isPick(k) ? 2 : 4) {
    const count = isPick(k) ? 2 : 4;
    push(i ? 74 : k === "short" ? 100 : 850, {
      phase: "",
      final: chunks.slice(0, i + count).join(""),
    });
  }
  push(120, { state: "done" });
  return events;
}
