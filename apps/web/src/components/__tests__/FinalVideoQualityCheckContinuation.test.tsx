import { useState } from "react";
import { webcrypto } from "node:crypto";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { CreationTaskQualityCheck } from "@/lib/types";
import { CreationPlanApiError } from "@/lib/api";
import { FinalVideoQualityCheck } from "../creation-task/FinalVideoQualityCheck";
import { InlineEditingDetails } from "../creation-task/EditingStatusTray";

const api = vi.hoisted(() => ({ read: vi.fn(), fresh: vi.fn(), resume: vi.fn(), scope: vi.fn() }));
vi.mock("@/lib/api", async original => ({ ...await original<typeof import("@/lib/api")>(), getCreationTaskQualityCheck: api.read, checkCreationTaskQuality: api.fresh }));
vi.mock("@/lib/api/creation-tasks", async original => ({ ...await original<typeof import("@/lib/api/creation-tasks")>(), continueCreationTaskQuality: api.resume }));
vi.mock("@/lib/preflight-draft", async original => ({ ...await original<typeof import("@/lib/preflight-draft")>(), readPreflightDraftScope: api.scope }));
function failed(): CreationTaskQualityCheck {
    return { check_state: "failed", result_status: null, stale: false, check_id: "check-original", timeline_version_id: "version",
        render_ref: "render", checked_at: null, error: null, findings: [], unavailable: [], clipping_summary: null, black_frame_summary: null,
        validation_scope: "deterministic_media_errors_only", continuation: { job_id: "job-original", failed_request_id: "failed-request",
            phase: "black_frames", completed_phases: ["metadata"], can_request: true, reason_code: null, release_check: "on_submit" } };
}
const props = { taskId: "task", versionId: "version", outputUrl: "/video", onLocate: vi.fn() };
const scope = { memberId: "local:member-a", workspaceId: "workspace-a" };
beforeEach(() => {
    vi.stubGlobal("crypto", webcrypto);
    sessionStorage.clear();
    api.scope.mockReset().mockResolvedValue(scope);
    api.read.mockReset().mockResolvedValue(failed());
    api.fresh.mockReset();
    api.resume.mockReset();
});
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); sessionStorage.clear(); });

it("only rereads a failed status until the original check is known, then allows an explicit fresh check", async () => {
    const rawRead = "TRACE_QUALITY_READ_PRIVATE";
    const rawRetry = "TRACE_QUALITY_RETRY_PRIVATE";
    const rawSaved = "TRACE_QUALITY_SAVED_FAILURE";
    api.read.mockRejectedValueOnce(new Error(rawRead)).mockRejectedValueOnce(new Error(rawRetry))
        .mockResolvedValue({ ...failed(), error: rawSaved });
    api.fresh.mockResolvedValue({ ...failed(), check_state:"checking", continuation:null });
    render(<FinalVideoQualityCheck {...props}/>);

    expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法读取成片检查结果，请重新查询。");
    expect(screen.queryByText(rawRead)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name:"重新检查成片" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name:"查询原检查状态" }));
    await waitFor(()=>expect(screen.getByRole("button", { name:"查询原检查状态" })).toBeEnabled());
    expect(api.read).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(rawRetry)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name:"查询原检查状态" }));
    await screen.findByRole("button", { name:"续检原失败阶段" });
    expect(api.read).toHaveBeenCalledTimes(3);
    expect(screen.getByRole("status", { name:"成片质量检查状态" })).toHaveTextContent("成片检查失败");
    expect(screen.queryByText(rawSaved)).not.toBeInTheDocument();
    expect(api.fresh).not.toHaveBeenCalled();
    expect(api.resume).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name:"重新检查成片" }));
    await waitFor(()=>expect(api.fresh).toHaveBeenCalledExactlyOnceWith("task"));
});

it("keeps a lost start unresolved until a different check is verified for the same output", async () => {
    const before = { ...failed(), check_state:"done", result_status:"clean", continuation:null } as const;
    const newCheck = { ...before, check_id:"check-new" };
    api.read.mockResolvedValueOnce(before)
        .mockResolvedValueOnce(before)
        .mockRejectedValueOnce(new Error("STATUS_READ_LOST"))
        .mockResolvedValueOnce({ ...newCheck, timeline_version_id:"other-version" })
        .mockResolvedValueOnce({ ...newCheck, render_ref:"other-output" })
        .mockResolvedValueOnce({ ...newCheck, check_id:null, render_ref:null })
        .mockResolvedValueOnce(newCheck);
    api.fresh.mockRejectedValueOnce(new Error("START_REPLY_LOST"));
    render(<FinalVideoQualityCheck {...props}/>);
    await screen.findByText("未发现确定性媒体问题");
    fireEvent.click(screen.getByRole("button", { name:"重新检查成片" }));
    await screen.findByText(/暂时无法确认成片检查是否已开始/);

    fireEvent.click(screen.getByRole("button", { name:"查询原检查状态" }));
    expect(await screen.findByText(/只查到启动前的检查记录/)).toBeVisible();
    expect(screen.queryByText("未发现确定性媒体问题")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name:"重新检查成片" })).not.toBeInTheDocument();
    for (const expectedReads of [3, 4, 5, 6]) {
        fireEvent.click(screen.getByRole("button", { name:"查询原检查状态" }));
        await waitFor(()=>expect(api.read).toHaveBeenCalledTimes(expectedReads));
        await waitFor(()=>expect(screen.getByRole("button", { name:"查询原检查状态" })).toBeEnabled());
        expect(screen.queryByRole("button", { name:"重新检查成片" })).not.toBeInTheDocument();
    }
    expect(api.fresh).toHaveBeenCalledExactlyOnceWith("task");
    expect(api.resume).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name:"查询原检查状态" }));
    expect(await screen.findByText("未发现确定性媒体问题")).toBeVisible();
    expect(screen.getByRole("button", { name:"重新检查成片" })).toBeEnabled();
    expect(api.fresh).toHaveBeenCalledTimes(1);
});

it("keeps the lost start scoped to its output when the view switches away and back", async () => {
    const before = failed();
    api.read.mockResolvedValueOnce(before)
        .mockResolvedValueOnce({ ...before, timeline_version_id:"other-version", check_state:"none", check_id:null, continuation:null })
        .mockResolvedValueOnce(before);
    api.fresh.mockRejectedValueOnce(new Error("START_REPLY_LOST"));
    const view = render(<FinalVideoQualityCheck {...props}/>);
    await screen.findByText("成片检查失败");
    fireEvent.click(screen.getByRole("button", { name:"重新检查成片" }));
    await screen.findByText(/暂时无法确认成片检查是否已开始/);
    view.rerender(<FinalVideoQualityCheck {...props} versionId="other-version" outputUrl="/other-output"/>);
    await screen.findByText("当前成片尚未检查");
    expect(screen.getByRole("button", { name:"重新检查成片" })).toBeEnabled();
    view.rerender(<FinalVideoQualityCheck {...props}/>);
    expect(await screen.findByText(/只查到启动前的检查记录/)).toBeVisible();
    expect(screen.queryByRole("button", { name:"重新检查成片" })).not.toBeInTheDocument();
    expect(api.fresh).toHaveBeenCalledExactlyOnceWith("task");
});

it("restores only the matching pending check after remount and releases it after a verified new record", async () => {
    api.fresh.mockRejectedValueOnce(new Error("START_REPLY_LOST"));
    const first = render(<FinalVideoQualityCheck {...props}/>);
    await screen.findByText("成片检查失败");
    fireEvent.click(screen.getByRole("button", { name:"重新检查成片" }));
    await screen.findByText(/暂时无法确认成片检查是否已开始/);
    const key = sessionStorage.key(0)!;
    expect(sessionStorage.length).toBe(1);
    expect(key).toMatch(/^quality-check-start:v1:[a-f0-9]{64}$/);
    expect(sessionStorage.getItem(key)).not.toContain(props.outputUrl);
    first.unmount();

    const second = render(<FinalVideoQualityCheck {...props}/>);
    await screen.findByText(/只查到启动前的检查记录/);
    expect(screen.queryByRole("button", { name:"重新检查成片" })).not.toBeInTheDocument();
    api.read.mockResolvedValue({ ...failed(), check_id:"new-check" });
    fireEvent.click(screen.getByRole("button", { name:"查询原检查状态" }));
    await waitFor(()=>expect(screen.getByRole("button", { name:"重新检查成片" })).toBeEnabled());
    expect(sessionStorage.getItem(key)).toBeNull();
    second.unmount();
    render(<FinalVideoQualityCheck {...props}/>);
    expect(await screen.findByRole("button", { name:"续检原失败阶段" })).toBeEnabled();
    expect(api.fresh).toHaveBeenCalledExactlyOnceWith("task");
});

it("does not open a stored check when task access fails or another member or workspace opens the same output", async () => {
    api.fresh.mockRejectedValueOnce(new Error("START_REPLY_LOST"));
    const first = render(<FinalVideoQualityCheck {...props}/>);
    await screen.findByText("成片检查失败");
    fireEvent.click(screen.getByRole("button", { name:"重新检查成片" }));
    await screen.findByText(/暂时无法确认成片检查是否已开始/);
    const key = sessionStorage.key(0)!;
    first.unmount();
    const get = vi.spyOn(Storage.prototype, "getItem");

    api.read.mockRejectedValueOnce(new CreationPlanApiError(403,null,"PRIVATE_TASK"));
    const forbidden = render(<FinalVideoQualityCheck {...props}/>);
    await screen.findByText(/暂时无法读取成片检查结果/);
    expect(get).not.toHaveBeenCalledWith(key);
    expect(screen.queryByText("PRIVATE_TASK")).not.toBeInTheDocument();
    forbidden.unmount();

    api.scope.mockRejectedValueOnce(new Error("UNVERIFIED_MEMBER"));
    const unverified = render(<FinalVideoQualityCheck {...props}/>);
    await screen.findByText(/暂时无法核对原检查记录/);
    expect(get).not.toHaveBeenCalledWith(key);
    expect(screen.queryByRole("button", { name:"重新检查成片" })).not.toBeInTheDocument();
    unverified.unmount();

    for (const other of [{ ...scope, memberId:"local:member-b" }, { ...scope, workspaceId:"workspace-b" }]) {
        api.scope.mockResolvedValue(other);
        const next = render(<FinalVideoQualityCheck {...props}/>);
        expect(await screen.findByRole("button", { name:"续检原失败阶段" })).toBeEnabled();
        expect(get).not.toHaveBeenCalledWith(key);
        expect(screen.queryByText(/只查到启动前的检查记录/)).not.toBeInTheDocument();
        next.unmount();
    }
    expect(sessionStorage.getItem(key)).not.toBeNull();
    expect(api.fresh).toHaveBeenCalledExactlyOnceWith("task");
});

it("does not submit a new check if the pending locator cannot be saved", async () => {
    render(<FinalVideoQualityCheck {...props}/>);
    await screen.findByText("成片检查失败");
    vi.spyOn(Storage.prototype, "setItem").mockImplementationOnce(()=>{ throw new Error("STORAGE_DENIED"); });
    fireEvent.click(screen.getByRole("button", { name:"重新检查成片" }));
    await screen.findByText(/暂时无法核对原检查记录/);
    expect(api.fresh).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name:"重新检查成片" })).not.toBeInTheDocument();
});

it("does not replace a newer recovery record when a late start response arrives", async () => {
    let finish!: (result: CreationTaskQualityCheck) => void;
    api.fresh.mockReturnValue(new Promise(resolve=>{ finish=resolve; }));
    render(<FinalVideoQualityCheck {...props}/>);
    await screen.findByText("成片检查失败");
    fireEvent.click(screen.getByRole("button", { name:"重新检查成片" }));
    await waitFor(()=>expect(api.fresh).toHaveBeenCalledOnce());
    const key = sessionStorage.key(0)!;
    const newer = JSON.stringify({ ...JSON.parse(sessionStorage.getItem(key)!), id:webcrypto.randomUUID() });
    sessionStorage.setItem(key,newer);
    await act(async()=>{finish({ ...failed(), check_id:"late-check" });});
    expect(sessionStorage.getItem(key)).toBe(newer);
    expect(screen.queryByRole("button", { name:"重新检查成片" })).not.toBeInTheDocument();
});

it("continues only the original failed phase, preserves its completed prefix and reads actual progress rather than claiming admission", async () => {
    api.read.mockResolvedValueOnce(failed()).mockResolvedValue({ ...failed(), check_state: "checking", continuation: { ...failed().continuation!, can_request: false, reason_code: "request_in_flight" } });
    api.resume.mockResolvedValue({ check_id: "check-original", job_id: "job-original", request_id: "successor-request" });
    render(<FinalVideoQualityCheck {...props}/>);
    const button = await screen.findByRole("button", { name: "续检原失败阶段" });
    expect(screen.getByText(/失败阶段：黑帧检查。已完成阶段：媒体信息/)).toBeInTheDocument();
    expect(screen.getByText("可以请求续检。提交后以原检查的实际进度为准。")).toBeInTheDocument();
    fireEvent.click(button);
    await screen.findByText("已收到续检确认，进度以原检查为准。");
    expect(screen.queryByText(/successor-request|job-original/)).not.toBeInTheDocument();
    expect(api.resume).toHaveBeenCalledWith("task", { job_id: "job-original", failed_request_id: "failed-request" });
    expect(await screen.findByRole("status", { name: "成片质量检查状态" })).toHaveTextContent("成片检查中");
    expect(api.fresh).not.toHaveBeenCalled();
});

it("shows a denied continuation reason without offering a grant or a fresh-check substitution", async () => {
    api.read.mockResolvedValue({ ...failed(), continuation: { ...failed().continuation!, can_request: false, reason_code: "original_actor_required" } });
    render(<FinalVideoQualityCheck {...props}/>);
    expect(await screen.findByText("仅原执行身份可以续检")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "续检原失败阶段" })).toBeDisabled();
    expect(api.resume).not.toHaveBeenCalled();
    expect(api.fresh).not.toHaveBeenCalled();
});

it("does not treat can_request as release approval when submission is rejected by the original unit", async () => {
    api.resume.mockRejectedValue(new CreationPlanApiError(409, null, "原阶段资源尚未释放"));
    render(<FinalVideoQualityCheck {...props}/>);
    fireEvent.click(await screen.findByRole("button", { name: "续检原失败阶段" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("这次续检未获受理，请查询原检查状态。");
    expect(screen.queryByText("原阶段资源尚未释放")).not.toBeInTheDocument();
    expect(screen.getByText(/已完成阶段：媒体信息/)).toBeInTheDocument();
    expect(screen.queryByText(/已收到续检确认/)).not.toBeInTheDocument();
    expect(api.fresh).not.toHaveBeenCalled();
});

it("keeps an unknown continuation on its original identity and uses a read to resolve progress without reposting", async () => {
    api.resume.mockRejectedValue(new Error("续检回包中断"));
    api.read.mockResolvedValueOnce(failed()).mockResolvedValue({ ...failed(), check_state: "checking", continuation: { ...failed().continuation!, can_request: false, reason_code: "request_in_flight" } });
    render(<FinalVideoQualityCheck {...props}/>);
    fireEvent.click(await screen.findByRole("button", { name: "续检原失败阶段" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法确认是否已继续检查，请查询原检查状态。");
    expect(screen.queryByText("续检回包中断")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "续检原失败阶段" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "重新检查成片" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "查询原检查状态" }));
    await screen.findByText("原检查最新状态已读回，进度以该检查记录为准。");
    expect(api.resume).toHaveBeenCalledTimes(1);
    expect(api.fresh).not.toHaveBeenCalled();
});

it("ignores a late continuation receipt after the timeline identity changes", async () => {
    let finish!: (value: { check_id: string; job_id: string; request_id: string }) => void;
    api.resume.mockReturnValue(new Promise(resolve => { finish = resolve; }));
    const view = render(<FinalVideoQualityCheck {...props}/>);
    fireEvent.click(await screen.findByRole("button", { name: "续检原失败阶段" }));
    await waitFor(() => expect(api.resume).toHaveBeenCalled());
    api.read.mockResolvedValue({ ...failed(), check_id: "new-check", timeline_version_id: "new-version", continuation: null });
    view.rerender(<FinalVideoQualityCheck {...props} versionId="new-version" outputUrl="/new-video"/>);
    await act(async () => { finish({ check_id: "check-original", job_id: "job-original", request_id: "old-successor" }); });
    expect(screen.queryByText(/已收到续检确认/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "续检原失败阶段" })).not.toBeInTheDocument();
    expect(api.fresh).not.toHaveBeenCalled();
});

it('clears the old continuation receipt only when the user deliberately starts a separate fresh check',async()=>{
    api.resume.mockResolvedValue({check_id:'check-original',job_id:'job-original',request_id:'known-successor'});
    api.fresh.mockResolvedValue({...failed(),check_id:'new-check',check_state:'checking',continuation:null});
    render(<FinalVideoQualityCheck {...props}/>);
    fireEvent.click(await screen.findByRole('button',{name:'续检原失败阶段'}));
    await screen.findByText("已收到续检确认，进度以原检查为准。");
    await waitFor(()=>expect(screen.getByRole('button',{name:'重新检查成片'})).toBeEnabled());
    fireEvent.click(screen.getByRole('button',{name:'重新检查成片'}));
    await waitFor(()=>expect(api.fresh).toHaveBeenCalledWith('task'));
    expect(screen.queryByText(/已收到续检确认/)).not.toBeInTheDocument();
    expect(screen.queryByRole('button',{name:'续检原失败阶段'})).not.toBeInTheDocument();
});

it('shows the backend failed_request_unavailable reason instead of a blank continuation refusal',async()=>{
    api.read.mockResolvedValue({...failed(),continuation:{...failed().continuation!,failed_request_id:null,can_request:false,reason_code:'failed_request_unavailable'}});
    render(<FinalVideoQualityCheck {...props}/>);
    expect(await screen.findByText('原失败执行请求不可用，当前不能续检')).toBeInTheDocument();
    expect(screen.getByRole('button',{name:'续检原失败阶段'})).toBeDisabled();
    expect(api.resume).not.toHaveBeenCalled();
    expect(api.fresh).not.toHaveBeenCalled();
});

it("keeps the current quality status at the inline entry when the check finishes after closing", async () => {
    const checking = { ...failed(), check_state: "checking", continuation: null } as const;
    const findings = { ...checking, check_state: "done", result_status: "issues_found" } as const;
    api.read.mockResolvedValueOnce(checking).mockResolvedValue(findings);
    function InlineCheck() {
        const [open, setOpen] = useState(false);
        return <FinalVideoQualityCheck {...props} renderInlineDetails={(renderContent, summary) =>
            <InlineEditingDetails open={open} onOpenChange={setOpen} title="成片检查" actionLabel="成片检查"
                closeLabel="收起成片检查" summary={summary}>{renderContent}</InlineEditingDetails>
        } />;
    }
    render(<InlineCheck />);
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("成片检查中"));
    const entry = screen.getByRole("button", { name: "成片检查" });
    fireEvent.click(entry);
    fireEvent.click(screen.getByRole("button", { name: "收起成片检查" }));
    expect(entry).toHaveFocus();
    expect(entry).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("status")).toHaveTextContent("成片检查中");
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("成片发现问题"), { timeout: 2000 });
    expect(screen.queryByRole("region", { name: "成片质量检查" })).not.toBeInTheDocument();
    expect(api.fresh).not.toHaveBeenCalled();
    expect(api.resume).not.toHaveBeenCalled();
});
