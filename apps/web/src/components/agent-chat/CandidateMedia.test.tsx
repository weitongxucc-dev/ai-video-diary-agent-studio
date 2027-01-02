import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { CreationTaskEditPreviewResponse } from "@/lib/types";
import { CandidateMedia } from "./CandidateMedia";

vi.mock("../workbench/WorkspaceMedia", () => ({ WorkspaceAudio: "audio", WorkspaceVideo: "video" }));

it("opens the received candidate for listening without submitting or exposing an outside source", () => {
  const submit = vi.fn();
  const preview = {
    proposal: {
      preview: {
        before: { label: "原片", video_url: "https://example.com/clip" },
        after: { label: "室内", detail: "保留同期声", audio_url: "/api/audio/sample" },
      },
    },
  } as CreationTaskEditPreviewResponse;
  render(
    <form onSubmit={submit}>
      <CandidateMedia preview={preview} />
    </form>,
  );
  expect(screen.queryByText("原片")).toBeNull();
  const open = screen.getByRole("button", { name: /室内.*试听/ });
  fireEvent.click(open);
  expect(screen.getByLabelText("候选声音")).toHaveAttribute("src", "/api/audio/sample");
  fireEvent.click(open);
  expect(screen.queryByLabelText("候选声音")).toBeNull();
  fireEvent.click(open);
  expect(submit).not.toHaveBeenCalled();
});
