import { expect, it, vi } from "vitest";
import { assistantStreamRequest } from "../creation-transport";
import { authorizedFetch } from "../transport";

vi.mock("../transport", () => ({ API_BASE: "", authorizedFetch: vi.fn() }));
vi.mock("../../auth/routing", () => ({ isLocalAuthMode: () => false }));

it("reconstructs only explicitly boolean final_answer on public text", async () => {
  const frames = [
    { type: "assistant_text", text: "说明", final_answer: false },
    { type: "text_delta", delta: "中间", final_answer: "true" },
    { type: "text_delta", delta: "正文", final_answer: true },
    { type: "assistant_text", text: "完成", final_answer: true },
    { type: "result", result: {} },
  ];
  vi.mocked(authorizedFetch).mockResolvedValueOnce(
    new Response(frames.map((frame) => "data: " + JSON.stringify(frame) + "\n\n").join("")),
  );
  const receive = vi.fn();
  await assistantStreamRequest("/turn", {}, receive);
  expect(receive.mock.calls.map(([item]) => item)).toEqual([
    frames[0],
    { type: "text_delta", delta: "中间" },
    frames[2],
    frames[3],
  ]);
});
