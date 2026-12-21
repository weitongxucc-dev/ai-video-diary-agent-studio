import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { getAssistantConversation, getTaskJobProgress, listCreationTaskMediaJobs } from "@/lib/api";
import type { CreationTask, JobProgress, TaskMediaJob } from "@/lib/types";
import { JobProgressPanel, OriginalJobDetails } from "./TaskJobProgress";

vi.mock("@/lib/api", async importOriginal => ({
    ...await importOriginal<typeof import("@/lib/api")>(),
    getAssistantConversation: vi.fn(),
    getTaskJobProgress: vi.fn(),
    listCreationTaskMediaJobs: vi.fn(),
}));

it("keeps job results, versions and reread available without revealing internal records", async () => {
    const internal = "internal-record-D9GZ";
    const task = { id: "work", current_timeline_version_id: "current", timeline_sequence: 12,
        updated_at: "2026-12-16T00:02:00Z", recovery_point: internal } as CreationTask;
    const failed: JobProgress = {
        id: internal, kind: "creation_task_montage_render", status: "failed", progress: 40, attempt: 1,
        started_at: "2026-12-16T00:01:00Z", finished_at: task.updated_at, updated_at: task.updated_at,
        elapsed_seconds: 60, since_created_seconds: 120, failure_reason: internal, impact: internal,
        repair_action: internal, wait_estimate_seconds: null, processing_estimate_seconds: null, estimate_basis: null,
    };
    const historical = { ...failed, id: "historical-job" };
    vi.mocked(getTaskJobProgress).mockRejectedValueOnce(new Error(internal)).mockResolvedValue({
        task_id: task.id, current: failed, items: [failed, historical], total_count: 2,
    });
    vi.mocked(listCreationTaskMediaJobs).mockRejectedValue(new Error(internal));

    render(<JobProgressPanel task={task} taskId={task.id} refreshToken="saved" showLiveStatus
        pendingEditJobId={null} onEditSettled={vi.fn()} graphicEditor={null} mediaJob={null} onCancelMedia={vi.fn()}
        selectedRefs={[]} restoreBusy={false} onRestoreMedia={vi.fn()} recoveredMedia={null} />);
    fireEvent.click(screen.getByRole("button", { name: "运行详情" }));
    const dialog = within(await screen.findByRole("dialog", { name: "运行详情" }));
    expect(await dialog.findByText("暂时无法更新作业状态。")).toBeVisible();
    expect(await dialog.findByText("暂时无法读取预览记录。")).toBeVisible();
    fireEvent.click(dialog.getByRole("button", { name: "重读作业状态" }));

    expect(await dialog.findByRole("alert", { name: "当前作业失败信息" })).toHaveTextContent("当前作业失败");
    const current = within(dialog.getByRole("region", { name: "当前后台状态" }));
    expect(current.getByText(/自创建经过 2 分 · 最近一次启动后 1 分/)).toBeVisible();
    fireEvent.click(dialog.getByText("任务版本与时间"));
    expect(dialog.getByText("版本 12")).toBeVisible();
    fireEvent.click(dialog.getByText("查看历史作业（1 条）"));
    expect(dialog.getByRole("listitem")).toHaveTextContent("成片输出 · 失败");
    expect(screen.getByRole("dialog", { name: "运行详情" })).not.toHaveTextContent(internal);
});

it("rereads the exact original job while keeping its identifiers out of the ordinary view", async () => {
    const target = { conversationId: "conversation", workspaceId: "workspace", taskId: "work",
        turnId: "original-turn", jobId: "original-job", versionId: "delivery-version", outputNotChecked: true };
    const at = "2026-12-16T00:02:00Z";
    const job: JobProgress = { id: target.jobId, kind: "creation_task_execution", status: "succeeded", progress: 100,
        attempt: 1, started_at: null, finished_at: at, updated_at: at, elapsed_seconds: null, failure_reason: null,
        impact: null, repair_action: null, wait_estimate_seconds: null, processing_estimate_seconds: null, estimate_basis: null };
    const replacement = { ...job, id: "replacement-job", progress: 27, status: "failed" as const };
    vi.mocked(getAssistantConversation).mockResolvedValue({
        id: target.conversationId, workspace_id: target.workspaceId, scope_kind: "task", scope_id: target.taskId,
        title: "剪辑视频", draft_text: "", draft_version: 1, created_at: at, updated_at: at,
        turns: [{ id: target.turnId, sequence: 1, status: "completed", user_message: "剪辑这条视频",
            assistant_text: "成片已生成。", events: [], created_at: at, updated_at: at,
            result: { kind: "task_turn", goal_continuation: { original_turn_id: target.turnId, current_turn_id: target.turnId,
                conversation_id: target.conversationId, workspace_id: target.workspaceId, task_id: target.taskId,
                status: "production_completed", waiting_reason: "output_not_checked", production_result: {
                    scope: "production", status: "succeeded", job_id: job.id, timeline_version_id: target.versionId, video_ready: true,
                } } } }],
    });
    vi.mocked(getTaskJobProgress)
        .mockResolvedValueOnce({ task_id: target.taskId, current: replacement, items: [replacement, job], total_count: 2 })
        .mockResolvedValueOnce({ task_id: target.taskId, current: replacement, items: [replacement], total_count: 1 });

    render(<OriginalJobDetails target={target} />);
    const details = await screen.findByRole("region", { name: "本次作业" });
    expect(await within(details).findByText(/已完成 · 进度 100%/)).toBeVisible();
    expect(within(details).getByText("本次成片已生成，原对话尚无完整的助手抽查结论。")).toBeVisible();
    expect(details).not.toHaveTextContent(/original-job|delivery-version|作业与版本标识/);
    fireEvent.click(within(details).getByRole("button", { name: "重读作业记录" }));
    expect(await within(details).findByRole("alert")).toHaveTextContent("这次的原作业已找不到，或你已无权查看。");
    expect(within(details).queryByText(/进度 27%/)).not.toBeInTheDocument();
});

it("keeps a job-status retry available without opening the details dialog", async () => {
    const task = { id: "work", current_timeline_version_id: "current", timeline_sequence: 12,
        updated_at: "2026-12-16T00:02:00Z" } as CreationTask;
    const job: JobProgress = {
        id: "job-1", kind: "creation_task_montage_render", status: "failed", progress: 40, attempt: 1,
        started_at: "2026-12-16T00:01:00Z", finished_at: task.updated_at, updated_at: task.updated_at,
        elapsed_seconds: 60, since_created_seconds: 120, failure_reason: null, impact: null,
        repair_action: null, wait_estimate_seconds: null, processing_estimate_seconds: null, estimate_basis: null,
    };
    vi.mocked(getTaskJobProgress).mockRejectedValueOnce(new Error("temporary read failure")).mockResolvedValue({
        task_id: task.id, current: job, items: [job], total_count: 1,
    });
    render(<JobProgressPanel task={task} taskId={task.id} refreshToken="saved" showLiveStatus
        pendingEditJobId={null} onEditSettled={vi.fn()} graphicEditor={null} mediaJob={null} onCancelMedia={vi.fn()}
        selectedRefs={[]} restoreBusy={false} onRestoreMedia={vi.fn()} recoveredMedia={null} />);
    expect(await screen.findByText("暂时无法更新作业状态。")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "重新读取作业状态" }));
    expect(await screen.findByText("制作未完成，可打开运行详情查看。")).toBeVisible();
    expect(screen.queryByRole("dialog", { name: "运行详情" })).not.toBeInTheDocument();
});

it("renders editor job details inline instead of covering the work area", async () => {
    const task = { id: "work", current_timeline_version_id: "current", timeline_sequence: 12,
        updated_at: "2026-12-16T00:02:00Z" } as CreationTask;
    const job: JobProgress = {
        id: "job-1", kind: "creation_task_montage_render", status: "failed", progress: 0, attempt: 1,
        started_at: "2026-12-16T00:01:00Z", finished_at: task.updated_at, updated_at: task.updated_at,
        elapsed_seconds: 60, since_created_seconds: 120, failure_reason: null, impact: null, repair_action: null,
        wait_estimate_seconds: null, processing_estimate_seconds: null, estimate_basis: null,
    };
    const inlineHost = document.createElement("div");
    document.body.appendChild(inlineHost);
    vi.mocked(listCreationTaskMediaJobs).mockResolvedValue({ items: [], next_cursor: null });
    vi.mocked(getTaskJobProgress).mockResolvedValue({ task_id: task.id, current: job, items: [job], total_count: 1 });

    render(<JobProgressPanel task={task} taskId={task.id} refreshToken="saved" showLiveStatus
        pendingEditJobId={null} onEditSettled={vi.fn()} graphicEditor={null} mediaJob={null} onCancelMedia={vi.fn()}
        selectedRefs={[]} restoreBusy={false} onRestoreMedia={vi.fn()} recoveredMedia={null}
        inlineDetailsContainer={inlineHost} />);
    fireEvent.click(await screen.findByRole("button", { name: "运行详情" }));
    expect(screen.queryByRole("dialog", { name: "运行详情" })).not.toBeInTheDocument();
    expect(await within(inlineHost).findByRole("region", { name: "当前后台状态" })).toBeVisible();
    inlineHost.remove();
});

it("shows the original preview resource check as history after cancellation", async () => {
    const task = { id: "work", current_timeline_version_id: "current", timeline_sequence: 12,
        updated_at: "2026-12-16T00:02:00Z" } as CreationTask;
    const check: NonNullable<TaskMediaJob["resource_wait"]> = {
        observation_id: "first-check", device_request_id: "device-request", task_id: task.id, job_id: "preview-job",
        input_digest: "private-digest", base_version_id: "current", attempt_number: 1, last_grant_generation: null,
        phase: "admission", observation_kind: "first_refused", checked_at: task.updated_at,
        observed_interval_seconds: 1, context: "pending_request", admitted: false, checks: [],
        summary: "首次检查时，可用内存不足。", repair_action: "请关闭其他应用，等待继续预览。",
    };
    const job: TaskMediaJob = {
        operation: "exact_edit_preview", result_kind: "edit_preview", target_refs: [], created_at: check.checked_at,
        input_digest: check.input_digest, job_id: check.job_id, device_request_id: check.device_request_id,
        base_version_id: check.base_version_id, result_url: "/preview", result: null, status: "queued",
        waiting_reason: "resource_busy", failure_reason: null, repair_action: null, resource_wait: check,
    };
    vi.mocked(getTaskJobProgress).mockResolvedValue({ task_id: task.id, current: null, items: [], total_count: 0 });
    vi.mocked(listCreationTaskMediaJobs).mockResolvedValue({ items: [], next_cursor: null });
    const panel = (mediaJob: TaskMediaJob) => <JobProgressPanel task={task} taskId={task.id} refreshToken="saved"
        showLiveStatus pendingEditJobId={null} onEditSettled={vi.fn()} graphicEditor={null} mediaJob={mediaJob}
        onCancelMedia={vi.fn()} selectedRefs={[]} restoreBusy={false} onRestoreMedia={vi.fn()} recoveredMedia={null} />;
    const { rerender } = render(panel(job));
    fireEvent.click(screen.getByRole("button", { name: "运行详情" }));
    const current = within(await screen.findByRole("region", { name: "当前后台状态" }));
    expect(current.getByText(check.repair_action)).toBeVisible();
    rerender(panel({ ...job, status: "cancelled", waiting_reason: null, resource_wait: { ...check, context: "history" } }));
    expect(current.getByText("预览已取消")).toBeVisible();
    const history = current.getByText("历史资源检查");
    expect(history.closest("details")).not.toHaveAttribute("open");
    fireEvent.click(history);
    expect(current.getByText(check.summary)).toBeVisible();
    expect(current.queryByText(check.repair_action)).not.toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(check.input_digest);
});
