"use client";

import { AppSelect, AppSelectOption } from "@/components/AppSelect";
import Link from "next/link";
import { ArrowRight, ChevronRight, Film, FolderOpen, Globe, Plus, RefreshCw, Search, Send, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AppShell } from "@/components/AppShell";
import { HomeCardDialog } from "@/components/HomeCardDialog";
import { connectPublishingAccount, createPlatformPublishJob, getCreationTaskTimelineVersion, listCreationTasks, listPlatformPublishJobs, listPublishingAccounts, listPublishingPlatforms, verifyPublishingAccount } from "@/lib/api";
import { ApiRequestError } from "@/lib/api/transport";
import { closeUnsubmittedPublishRequest, readPlatformPublishRequest } from "@/lib/api/publishing";
import { subscribeLocalMemberTokenChanges } from "@/lib/local-member-auth";
import { readPreflightDraftScope, sameDraftScope, type DraftScope } from "@/lib/preflight-draft";
import type { CreationTask, CreationTaskTimelineVersionDetail, PlatformBrowserAccount, PlatformPublishJob, PublishPlatform, PublishPlatformCapability } from "@/lib/types";
import styles from "./PublishingWorkspace.module.css";


const statusLabels: Record<PlatformPublishJob["status"], string> = {
  queued: "等待本机发布队列", running: "正在提交", succeeded: "平台已返回发布结果",
  failed: "发布失败", cancelled: "已取消", interrupted: "结果待核对（不会自动重发）",
};
const platformNames: Record<string, string> = { douyin: "抖音", wechat: "微信视频号", xiaohongshu: "小红书" };
const publishEventLabels: Record<string, string> = {
  platform_publish_prepared: "发布内容已确认",
  platform_publish_submission_started: "开始提交到平台",
  platform_publish_succeeded: "已收到平台发布结果",
  platform_publish_unknown: "平台结果待核对",
  platform_publish_safe_retry: "未提交到平台",
  platform_publish_queue_failure: "未能进入本机发布队列",
  platform_publish_recovered: "已恢复本机发布记录",
};
export { statusLabels as publishStatusLabels, platformNames as publishingPlatformNames, formatTime as formatPublishingTime };
type PublishDraft = { title: string; description: string; topics: string };
type PublishConfirmation = PublishDraft & { taskId: string; taskName: string; versionId: string; accountRef: string; scope: DraftScope };
type PendingPublish = { taskId: string; key: string; scope: DraftScope };

function publishRequestStorageKey(scope: DraftScope, taskId: string) {
  return `ai-video-diary.publish-pending:${[scope.workspaceId, scope.memberId, taskId].map(encodeURIComponent).join(":")}`;
}

function forgetPublishRequest(pending: PendingPublish) {
  const storageKey = publishRequestStorageKey(pending.scope, pending.taskId);
  try {
    if (window.localStorage.getItem(storageKey) === pending.key) window.localStorage.removeItem(storageKey);
  } catch {
    // If the marker could not be removed, the next open can only look up this same request.
  }
}

const emptyDraft: PublishDraft = { title: "", description: "", topics: "" };
const rejectedPublishMessages: Partial<Record<number, string>> = {
  400: "发布请求未受理，请核对填写的内容。",
  401: "发布请求未受理，请登录后重新核对。",
  403: "当前账号无权提交此作品发布。",
  404: "当前作品或成片已不可用，请回到作品核对。",
  409: "本次没有创建新的发布记录。请先查看已有发布记录，再核对成片和账号。",
  422: "发布内容未通过检查，请核对标题、描述与话题。",
};

function publishReceiptMessage(status: PlatformPublishJob["status"], taskName: string) {
  return `“${taskName}” · ${statusLabels[status]}。请查看发布记录。`;
}

function PlatformBrandIcon({ platform }: { platform: string }) {
  if (platform === "douyin") {
    return <span className={`${styles.brandBadge} ${styles.brandDouyin}`} aria-hidden>
      <svg viewBox="0 0 24 24" width="20" height="20" fill="none"><path d="M15.2 4.5c.6 1.8 1.9 3 3.6 3.3v2.5c-1.4-.1-2.6-.6-3.6-1.4v5.7a5 5 0 1 1-4.3-4.9v2.7a2.4 2.4 0 1 0 1.7 2.3V4.5h2.6Z" fill="currentColor"/></svg>
    </span>;
  }
  if (platform === "wechat") {
    return <span className={`${styles.brandBadge} ${styles.brandWechat}`} aria-hidden>
      <svg viewBox="0 0 24 24" width="20" height="20" fill="none"><path d="M7.8 9.2c-1.7 0-3 1.3-3 2.8s1.3 2.8 3 2.8c1.5 0 2.6-.9 4.2-2.8 1.6-1.9 2.7-2.8 4.2-2.8 1.7 0 3 1.3 3 2.8s-1.3 2.8-3 2.8c-1.5 0-2.6-.9-4.2-2.8-1.6-1.9-2.7-2.8-4.2-2.8Z" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round"/></svg>
    </span>;
  }
  if (platform === "xiaohongshu") {
    return <span className={`${styles.brandBadge} ${styles.brandXhs}`} aria-hidden>红</span>;
  }
  return <span className={styles.brandBadge} aria-hidden><Globe size={18} /></span>;
}

function formatTime(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "时间未知" : new Intl.DateTimeFormat("zh-CN", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(date);
}

function accountStatus(platform: PublishPlatformCapability, account: PlatformBrowserAccount | undefined, verifiedAccountRef: string | null) {
  if (!platform.browser_connect || platform.status === "not_connected") return "尚未接通";
  if (!account) return "待核验账号";
  return platform.platform === "douyin" && account.account_ref === verifiedAccountRef ? "本轮已核验" : "需重新核验";
}

export function PublishingWorkspace() {
  const [view, setView] = useState<"videos"|"jobs"|"accounts">("videos");
  const [card, setCard] = useState<"prepare"|"account"|"job"|null>(null);
  const [query, setQuery] = useState("");
  const [selectedPlatform, setSelectedPlatform] = useState<PublishPlatform>("douyin");
  const [selectedJobId, setSelectedJobId] = useState<string|null>(null);
  const [jobsErrors, setJobsErrors] = useState<Record<string,string|null>>({});
  const [jobsLoading, setJobsLoading] = useState<Record<string,boolean>>({});
  const [jobsReadAt, setJobsReadAt] = useState<Record<string, string>>({});
  const publishingRequest = useRef(0);
  const [publishingError, setPublishingError] = useState<string|null>(null);
  const [tasks, setTasks] = useState<CreationTask[]>([]);
  const [readAt, setReadAt] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [accounts, setAccounts] = useState<PlatformBrowserAccount[]>([]);
  const [platforms, setPlatforms] = useState<PublishPlatformCapability[]>([]);
  const [jobsByTask, setJobsByTask] = useState<Record<string, PlatformPublishJob[]>>({});
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pendingPublish, setPendingPublish] = useState<PendingPublish | null>(null);
  const [publishRecovery, setPublishRecovery] = useState<"lookup" | "close" | null>(null);
  const [unlocatedPublishKey, setUnlocatedPublishKey] = useState<string | null>(null);
  const [publishLookupMessage, setPublishLookupMessage] = useState<string | null>(null);
  const publishLookupRevision = useRef(0);
  const [drafts, setDrafts] = useState<Record<string, PublishDraft>>({});
  const [verifiedAccountRef, setVerifiedAccountRef] = useState<string | null>(null);
  const [versionDetail, setVersionDetail] = useState<CreationTaskTimelineVersionDetail | null>(null);
  const [versionError, setVersionError] = useState<string | null>(null);
  const [versionLoading, setVersionLoading] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmation, setConfirmation] = useState<PublishConfirmation | null>(null);
  const latestRequest = useRef(0);
  const latestJobsRequest = useRef(new Map<string, number>());
  const latestVersionRequest = useRef(0);
  const operationRevision = useRef(0);
  const memberRevision = useRef(0);
  const [memberGeneration, setMemberGeneration] = useState(0);
  const busyOperation = useRef<number | null>(null);
  const sendInFlight = useRef<number | null>(null);

  const refreshTasks = useCallback(async () => {
    const requestId = ++latestRequest.current;
    setLoading(true); setError(null);
    try {
      const response = await listCreationTasks();
      if (requestId !== latestRequest.current) return;
      setTasks(response.items);
      setReadAt(new Date().toISOString());
      setSelectedId((current) => response.items.some((task) => task.id === current) ? current : response.items[0]?.id ?? null);
    } catch {
      if (requestId !== latestRequest.current) return;
      setError("暂时无法读取创作记录，请重新读取。");
    } finally { if (requestId === latestRequest.current) setLoading(false); }
  }, []);

  const refreshPublishing = useCallback(async () => {
    const revision=++publishingRequest.current;
    setPublishingError(null);
    try {
      const [platformResponse, accountResponse] = await Promise.all([listPublishingPlatforms(), listPublishingAccounts()]);
      if (revision !== publishingRequest.current) return;
      setPlatforms(platformResponse.items); setAccounts(accountResponse.items);
    } catch { if (revision === publishingRequest.current) setPublishingError("暂时无法读取发布账号。"); }
  }, []);

  const refreshJobs = useCallback(async (taskId: string | null) => {
    if (!taskId) return;
    const memberAtRead = memberRevision.current;
    const requestId = (latestJobsRequest.current.get(taskId) ?? 0) + 1;
    latestJobsRequest.current.set(taskId, requestId);
    const isCurrentRead = () => memberAtRead === memberRevision.current && requestId === latestJobsRequest.current.get(taskId);
    setJobsLoading(current=>({...current,[taskId]:true}));
    setJobsErrors(current=>({...current,[taskId]:null}));
    try {
      const response = await listPlatformPublishJobs(taskId);
      if (isCurrentRead()) {
        setJobsByTask((current) => ({ ...current, [taskId]: response.items }));
        setJobsReadAt(current => ({ ...current, [taskId]: new Date().toISOString() }));
      }
    } catch {
      if (isCurrentRead()) setJobsErrors(current=>({...current,[taskId]:"暂时无法读取发布记录。"}));
    } finally { if (isCurrentRead()) setJobsLoading(current=>({...current,[taskId]:false})); }
  }, []);

  useEffect(() => {
    const memberLifetime = memberRevision;
    const unsubscribe = subscribeLocalMemberTokenChanges(() => {
      ++operationRevision.current;
      ++publishLookupRevision.current;
      ++publishingRequest.current;
      ++latestRequest.current;
      ++latestVersionRequest.current;
      sendInFlight.current = null;
      busyOperation.current = null;
      setMemberGeneration(++memberLifetime.current);
      setBusy(null); setError(null); setNotice(null);
      setCard(null); setConfirmOpen(false); setConfirmation(null);
      setVerifiedAccountRef(null); setDrafts({});
      setTasks([]); setReadAt(null); setAccounts([]); setPlatforms([]);
      setVersionDetail(null); setSelectedJobId(null);
      setJobsByTask({}); setJobsErrors({}); setJobsLoading({}); setJobsReadAt({});
    });
    return () => { ++memberLifetime.current; unsubscribe(); };
  }, []);

  useEffect(() => { void refreshTasks(); void refreshPublishing(); }, [memberGeneration, refreshTasks, refreshPublishing]);

  const filtered = useMemo(() => tasks.filter(task=>task.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())), [tasks,query]);
  const selected = tasks.find((task) => task.id === selectedId) ?? null;
  const jobs = selected ? jobsByTask[selected.id] ?? [] : [];
  const connectedDouyin = accounts.find((account) => account.platform === "douyin");
  const douyinCapability = platforms.find(platform=>platform.platform === "douyin");
  const versionId = selected?.current_timeline_version_id ?? null;
  const draftKey = selected && versionId ? `${selected.id}:${versionId}` : null;
  const currentDraft = draftKey ? drafts[draftKey] ?? emptyDraft : emptyDraft;
  const videoArtifact = versionDetail?.artifacts.find((artifact) => artifact.kind === "video");
  const currentOutputReady = Boolean(selected?.output_ready && versionId && versionDetail?.task_id === selected.id
    && versionDetail.version.id === versionId && versionDetail.version.is_current && videoArtifact?.status === "available" && videoArtifact.url);
  const accountReady = Boolean(verifiedAccountRef);
  const submissionUnconfirmed = Boolean(selected && pendingPublish?.taskId === selected.id);

  useEffect(() => {
    const lookupReads = publishLookupRevision;
    const revision = ++lookupReads.current;
    setPendingPublish(null);
    setPublishRecovery(null);
    setUnlocatedPublishKey(null);
    setPublishLookupMessage(null);
    if (selectedId) {
      void readPreflightDraftScope().then(scope => {
        if (revision !== lookupReads.current) return;
        const key = window.localStorage.getItem(publishRequestStorageKey(scope, selectedId));
        if (key) setPendingPublish({ taskId: selectedId, key, scope });
      }).catch(() => {
        // Submission checks the authenticated scope and durable storage again before sending.
      });
    }
    return () => { ++lookupReads.current; };
  }, [memberGeneration, selectedId]);

  async function readOriginalPublish() {
    const original = pendingPublish;
    if (!original || original.taskId !== selected?.id || publishRecovery) return;
    const revision = ++publishLookupRevision.current;
    setPublishRecovery("lookup");
    setUnlocatedPublishKey(null);
    setPublishLookupMessage(null);
    try {
      const scope = await readPreflightDraftScope();
      if (revision !== publishLookupRevision.current || !sameDraftScope(scope, original.scope)) return;
      const job = await readPlatformPublishRequest(original.taskId, original.key);
      if (revision !== publishLookupRevision.current) return;
      if (!job) {
        setUnlocatedPublishKey(original.key);
        setPublishLookupMessage("暂未查到本次发布记录，结果仍待确认。请先在平台后台核对，避免重复发布。");
        return;
      }
      if (!sameDraftScope(await readPreflightDraftScope(), original.scope) || revision !== publishLookupRevision.current) return;
      forgetPublishRequest(original);
      setPendingPublish(null);
      showPublishReceipt(job);
      setSelectedJobId(job.id);
      setCard("job");
      setView("jobs");
    } catch {
      if (revision === publishLookupRevision.current) setPublishLookupMessage("暂时无法核对本次发布。请重新查看本次发布结果。");
    } finally {
      if (revision === publishLookupRevision.current) setPublishRecovery(null);
    }
  }

  async function closeOriginalPublish() {
    const original = pendingPublish;
    if (!original || original.taskId !== selected?.id || original.key !== unlocatedPublishKey || publishRecovery) return;
    const revision = ++publishLookupRevision.current;
    setPublishRecovery("close");
    try {
      const scope = await readPreflightDraftScope();
      if (revision !== publishLookupRevision.current || !sameDraftScope(scope, original.scope)) return;
      await closeUnsubmittedPublishRequest(original.taskId, original.key);
      if (revision !== publishLookupRevision.current) return;
      const currentScope = await readPreflightDraftScope();
      if (revision !== publishLookupRevision.current || !sameDraftScope(currentScope, original.scope)) return;
      forgetPublishRequest(original);
      setPendingPublish(null);
      setNotice("本次未受理的发布已结束。");
    } catch {
      if (revision === publishLookupRevision.current) {
        setPublishLookupMessage("暂时无法确认本次发布已结束。请重新查看本次发布结果。");
      }
    } finally {
      if (revision === publishLookupRevision.current) {
        setUnlocatedPublishKey(null);
        setPublishRecovery(null);
      }
    }
  }

  function showPublishReceipt(job: PlatformPublishJob) {
    latestJobsRequest.current.set(job.task_id, (latestJobsRequest.current.get(job.task_id) ?? 0) + 1);
    setJobsByTask(current => ({ ...current, [job.task_id]: [job, ...(current[job.task_id] ?? []).filter(item => item.id !== job.id)] }));
    setJobsErrors(current => ({ ...current, [job.task_id]: null }));
    setJobsLoading(current => ({ ...current, [job.task_id]: false }));
  }

  function invalidatePendingOperation() {
    operationRevision.current += 1;
    if (sendInFlight.current === null) { busyOperation.current = null; setBusy(null); }
  }

  const readVersionDetail = useCallback((taskId: string | null, selectedVersionId: string | null) => {
    const requestId = ++latestVersionRequest.current;
    if (!taskId || !selectedVersionId) {
      setVersionDetail(null);
      setVersionError(null);
      setVersionLoading(false);
      return;
    }
    setVersionDetail(null);
    setVersionError(null);
    setVersionLoading(true);
    getCreationTaskTimelineVersion(taskId, selectedVersionId)
      .then((detail) => { if (requestId === latestVersionRequest.current) setVersionDetail(detail); })
      .catch(() => { if (requestId === latestVersionRequest.current) setVersionError("暂时无法核对当前成片版本。"); })
      .finally(() => { if (requestId === latestVersionRequest.current) setVersionLoading(false); });
  }, []);

  useEffect(() => {
    readVersionDetail(selected?.output_ready ? selected.id : null, selected?.output_ready ? versionId : null);
    return () => { latestVersionRequest.current += 1; };
  }, [memberGeneration, readVersionDetail, selected?.id, selected?.output_ready, versionId]);

  useEffect(() => {
    if (confirmation && (confirmation.taskId !== selected?.id || confirmation.versionId !== versionId)) {
      setConfirmOpen(false); setConfirmation(null);
    }
  }, [confirmation, selected?.id, versionId]);

  useEffect(() => {
    const requests=latestJobsRequest.current;
    const id=selected?.id;
    void refreshJobs(id ?? null);
    return () => { if (id) requests.set(id, (requests.get(id) ?? 0) + 1); };
  }, [memberGeneration, refreshJobs, selected?.id]);

  async function refreshAll() {
    invalidatePendingOperation();
    setError(null); setVerifiedAccountRef(null); setConfirmOpen(false); setConfirmation(null);
    readVersionDetail(selected?.output_ready ? selected.id : null, selected?.output_ready ? versionId : null);
    await Promise.all([refreshTasks(), refreshPublishing(), refreshJobs(selected?.id ?? null)]);
  }

  async function connectDouyin() {
    const operationId = ++operationRevision.current;
    busyOperation.current = operationId;
    setBusy("connect"); setError(null); setNotice(null); setVerifiedAccountRef(null); setConfirmOpen(false); setConfirmation(null);
    try {
      await connectPublishingAccount("douyin");
      if (operationId === operationRevision.current) setNotice("已打开专用浏览器。请登录后返回核验账号。");
    } catch { if (operationId === operationRevision.current) setError("暂时无法打开专用浏览器，请重试。"); }
    finally { if (busyOperation.current === operationId) { busyOperation.current = null; setBusy(null); } }
  }

  async function verifyDouyin() {
    const operationId = ++operationRevision.current;
    busyOperation.current = operationId;
    setBusy("verify"); setError(null); setNotice(null); setVerifiedAccountRef(null); setConfirmOpen(false); setConfirmation(null);
    try {
      const result = await verifyPublishingAccount("douyin");
      if (operationId !== operationRevision.current) return;
      if (result.connected && result.account_ref) {
        setVerifiedAccountRef(result.account_ref);
        setNotice(`已从独立浏览器读取账号 ${result.account_ref}；请提交前再次核对。`);
        await refreshPublishing();
      } else { setVerifiedAccountRef(null); setNotice("未读到当前登录账号。请检查专用浏览器的登录状态后重新核验。"); }
    } catch { if (operationId === operationRevision.current) setError("暂时无法核验账号，请检查登录状态后重新核验。"); }
    finally { if (busyOperation.current === operationId) { busyOperation.current = null; setBusy(null); } }
  }

  function updateDraft(field: keyof PublishDraft, value: string) {
    if (!draftKey) return;
    invalidatePendingOperation();
    if (confirmOpen) { setConfirmOpen(false); setConfirmation(null); }
    setDrafts((current) => ({ ...current, [draftKey]: { ...(current[draftKey] ?? emptyDraft), [field]: value } }));
  }

  function selectTask(taskId: string | null) {
    if (taskId === selectedId) return;
    invalidatePendingOperation();
    setSelectedId(taskId);
    setConfirmOpen(false); setConfirmation(null); setNotice(null); setError(null);
  }

  function closeConfirmation() {
    invalidatePendingOperation();
    setConfirmOpen(false); setConfirmation(null);
    setNotice(sendInFlight.current !== null
      ? "发布作业请求已发出；关闭确认卡不会撤回，请在对应任务的发布记录中查看结果。"
      : null);
  }

  function retryVersionDetail() {
    if (!selected || !versionId) return;
    invalidatePendingOperation();
    readVersionDetail(selected.id, versionId);
  }

  async function openPublishConfirmation() {
    if (!selected || !versionId || !currentOutputReady || !verifiedAccountRef || !douyinCapability?.browser_publish || submissionUnconfirmed || busy !== null) return;
    const operationId = ++operationRevision.current;
    const target = { taskId: selected.id, versionId, accountRef: verifiedAccountRef };
    const copy = { ...currentDraft };
    busyOperation.current = operationId;
    setBusy("preflight"); setError(null); setNotice(null); setConfirmOpen(false); setConfirmation(null);
    try {
      const [taskResponse, accountCheck, detail, scope] = await Promise.all([
        listCreationTasks(), verifyPublishingAccount("douyin"), getCreationTaskTimelineVersion(selected.id, versionId), readPreflightDraftScope(),
      ]);
      if (operationId !== operationRevision.current) return;
      const freshTask = taskResponse.items.find((task) => task.id === selected.id);
      setTasks(taskResponse.items);
      if (!freshTask?.output_ready || freshTask.current_timeline_version_id !== versionId
        || detail.task_id !== selected.id || detail.version.id !== versionId || detail.version.sequence !== freshTask.timeline_sequence || !detail.version.is_current
        || !detail.artifacts.some((artifact) => artifact.kind === "video" && artifact.status === "available" && artifact.url)
        || !accountCheck.connected || accountCheck.account_ref !== target.accountRef) {
        setVerifiedAccountRef(null);
        setNotice(accountCheck.connected && accountCheck.account_ref !== target.accountRef
          ? "当前账号与本轮选择不同；原确认已取消，请先手动核验并选择当前账号。"
          : "发布目标或账号状态已变化；请重新选择并核验后再编辑。");
        return;
      }
      setVersionDetail(detail);
      setConfirmation({ taskId: target.taskId, taskName: freshTask.name, versionId: target.versionId, accountRef: target.accountRef, scope, ...copy });
      setConfirmOpen(true);
    } catch {
      if (operationId === operationRevision.current) { setVerifiedAccountRef(null); setError("暂时无法核对发布目标，请重新读取任务和账号。"); }
    } finally { if (busyOperation.current === operationId) { busyOperation.current = null; setBusy(null); } }
  }

  async function submitPublish() {
    if (!confirmation || !selected || !douyinCapability?.browser_publish || submissionUnconfirmed || busy !== null) return;
    const operationId = ++operationRevision.current;
    const memberAtSubmit = memberRevision.current;
    const snapshot = { ...confirmation };
    let submitted: PendingPublish | null = null;
    busyOperation.current = operationId;
    setBusy("publish"); setError(null); setNotice(null);
    try {
      const [taskResponse, accountCheck, detail, scope] = await Promise.all([
        listCreationTasks(), verifyPublishingAccount("douyin"), getCreationTaskTimelineVersion(snapshot.taskId, snapshot.versionId), readPreflightDraftScope(),
      ]);
      if (operationId !== operationRevision.current) return;
      const freshTask = taskResponse.items.find((task) => task.id === snapshot.taskId);
      setTasks(taskResponse.items);
      if (selected.id !== snapshot.taskId || selected.current_timeline_version_id !== snapshot.versionId
        || !freshTask?.output_ready || freshTask.current_timeline_version_id !== snapshot.versionId
        || detail.task_id !== snapshot.taskId || detail.version.id !== snapshot.versionId || detail.version.sequence !== freshTask.timeline_sequence || !detail.version.is_current
        || !detail.artifacts.some((artifact) => artifact.kind === "video" && artifact.status === "available" && artifact.url)
        || !accountCheck.connected || accountCheck.account_ref !== snapshot.accountRef) {
        setVerifiedAccountRef(null);
        setConfirmOpen(false); setConfirmation(null);
        setNotice(accountCheck.connected && accountCheck.account_ref !== snapshot.accountRef
          ? "当前账号与确认账号不同；未提交发布作业，请手动核验后重新确认。"
          : "确认期间任务版本或账号已变化，未提交发布作业；请重新核对。");
        return;
      }
      if (operationId !== operationRevision.current) return;
      const normalizedTopics = snapshot.topics.split(/[，,\n]/).map((topic) => topic.trim().replace(/^#/, "")).filter(Boolean);
      if (!sameDraftScope(scope, snapshot.scope) || scope.workspaceId !== freshTask.workspace_id) {
        setConfirmOpen(false); setConfirmation(null);
        setError("当前成员或工作区已变化。本次未提交发布，请重新核对。");
        return;
      }
      const storageKey = publishRequestStorageKey(scope, snapshot.taskId);
      const existingKey = window.localStorage.getItem(storageKey);
      if (existingKey) {
        setPendingPublish({ taskId: snapshot.taskId, key: existingKey, scope });
        setConfirmOpen(false); setConfirmation(null); setCard(null); setView("jobs");
        return;
      }
      const key = crypto.randomUUID();
      window.localStorage.setItem(storageKey, key);
      submitted = { taskId: snapshot.taskId, key, scope };
      sendInFlight.current = operationId;
      const job = await createPlatformPublishJob(snapshot.taskId, {
        platform: "douyin", account_ref: snapshot.accountRef,
        timeline_version_id: snapshot.versionId,
        title: snapshot.title, description: snapshot.description, topics: normalizedTopics,
        idempotency_key: key, confirmed: true,
      });
      if (memberAtSubmit !== memberRevision.current) return;
      forgetPublishRequest(submitted);
      setPendingPublish(current => current?.key === key ? null : current);
      showPublishReceipt(job);
      if (operationId === operationRevision.current) {
        setConfirmOpen(false); setConfirmation(null);
        setCard(null); setView("jobs"); setNotice(publishReceiptMessage(job.status, snapshot.taskName));
      }
    } catch (cause) {
      if (memberAtSubmit !== memberRevision.current) return;
      const rejected = cause instanceof ApiRequestError ? rejectedPublishMessages[cause.status] : undefined;
      if (submitted && rejected) forgetPublishRequest(submitted);
      if (operationId === operationRevision.current) {
        setVerifiedAccountRef(null); setConfirmOpen(false); setConfirmation(null);
        if (submitted && !rejected) {
          setPendingPublish(submitted);
          setCard(null); setView("jobs");
        } else {
          setError(submitted ? rejected ?? "暂时无法读取本次发布结果。" : "暂时无法完成发布前检查。本次未提交，请重新核对。");
        }
      } else if (submitted && !rejected) {
        // The original record remains scoped in storage even if the user has left the confirmation.
        const lookup = publishLookupRevision.current;
        const original = submitted;
        void readPreflightDraftScope().then(scope => {
          if (memberAtSubmit === memberRevision.current && lookup === publishLookupRevision.current && sameDraftScope(scope, original.scope)) {
            setPendingPublish(current => current ?? original);
          }
        }).catch(() => {});
      }
    } finally {
      if (sendInFlight.current === operationId) sendInFlight.current = null;
      if (busyOperation.current === operationId) { busyOperation.current = null; setBusy(null); }
    }
  }

  const selectedJob = jobs.find(job=>job.id===selectedJobId) ?? null;
  const jobFacts=selectedJob?.events.find(event=>event.type==='platform_publish_prepared')?.payload;
  const jobAccount=selectedJob?.events.find(event=>typeof event.payload.account_ref==='string')?.payload.account_ref;
  const jobPlatform=selectedJob?.events.find(event=>typeof event.payload.platform==='string')?.payload.platform;
  const activePlatform = platforms.find(platform=>platform.platform===selectedPlatform);
  const activeAccount = accounts.find(account=>account.platform===selectedPlatform);
  const visibleVideos = filtered.filter(task=>task.output_ready);
  const queueReasons:Record<string,string> = {resource_unknown:"本机资源条件当前不可确认，尚未开始提交。",resource_busy:"本机资源正被其他工作占用，发布仍在等待。",owner_unknown:"暂时不能复核任务归属，发布尚未执行。",input_stale:"当前成片版本已变化，请重新检查并确认。"};
  const queueReason = (job:PlatformPublishJob) => queueReasons[job.queue_wait_reason ?? ""] ?? null;
  function closeCard() { closeConfirmation(); setCard(null); }
  function changeView(next:typeof view) { closeCard(); setView(next); setQuery(""); }
  const feedback = <>{selected && submissionUnconfirmed ? <div role="alert" className={styles.gate}>
    <p>{publishLookupMessage ?? "这次发布是否已受理还不能确认。请先查看本次发布结果，避免重复提交。"}</p>
    <button className={styles.secondaryButton} type="button" disabled={publishRecovery !== null} onClick={() => void readOriginalPublish()}>
      {publishRecovery === "lookup" ? "正在核对…" : "查看本次发布结果"}
    </button>
    {unlocatedPublishKey === pendingPublish?.key ? <>
      <p>此操作仅阻止尚未受理的发布，已经受理的发布不会撤回。</p>
      <button className={styles.secondaryButton} type="button" disabled={publishRecovery !== null} onClick={() => void closeOriginalPublish()}>
        {publishRecovery === "close" ? "正在核对能否结束…" : "结束未受理的发布"}
      </button>
    </> : null}
  </div> : null}{error ? <div className={styles.gate} role="alert"><p>{error}</p><button type="button" className={styles.secondaryButton} onClick={()=>void refreshAll()}>重新读取</button></div> : null}{notice ? <p role="status" className={styles.muted}>{notice}</p> : null}</>;
  const targetSelector = <label className={styles.field}>任务与成片版本<AppSelect aria-label="发布目标（任务与成片版本）" value={selected?.id ?? ""} onValueChange={newValue =>selectTask(newValue || null)}>
    <AppSelectOption value="" disabled>选择创作任务</AppSelectOption>{tasks.map(task=><AppSelectOption key={task.id} value={task.id}>{task.name} · {task.current_timeline_version_id ? `V${task.timeline_sequence}` : "无当前版本"} · {task.output_ready ? "待核对成片" : "未就绪"}</AppSelectOption>)}
  </AppSelect></label>;
  const confirmCard = confirmOpen && selected && confirmation ? <HomeCardDialog kind="confirmation" title="确认抖音发布内容" onClose={closeConfirmation} footer={<><button className={styles.secondaryButton} data-card-cancel onClick={closeConfirmation} type="button">返回修改</button><button className={styles.primaryButton} disabled={busy !== null || !douyinCapability?.browser_publish} onClick={()=>void submitPublish()} type="button">{busy === "publish" ? "正在重新核验…" : "我已核对，创建发布作业"}</button></>}>
    <dl className={styles.properties}><div><dt>平台</dt><dd>抖音</dd></div><div><dt>账号</dt><dd>账号：{confirmation.accountRef}</dd></div><div><dt>成片</dt><dd>{confirmation.taskName} · 当前版本 V{selected.timeline_sequence}</dd></div><div><dt>标题</dt><dd>{confirmation.title}</dd></div><div><dt>描述</dt><dd>{confirmation.description || "（空）"}</dd></div><div><dt>话题</dt><dd>{confirmation.topics || "（无）"}</dd></div></dl>
    <p className={styles.gate}>将视频和文案发送到上述平台账号。提交前再次复核版本与账号；创建本机发布作业后，以平台返回结果判断发布是否完成。</p>
  </HomeCardDialog> : null;

  return <AppShell creationTasks={tasks}>
    <div className={styles.page}>
      <header className={styles.pageHero}>
        <div>
          <div className={styles.pageHeroTitle}>发布与数据</div>
        </div>
        <div className={styles.heroActions}>
          <button type="button" className={styles.iconButton} title="刷新本机记录" aria-label="刷新" disabled={loading || busy!==null} onClick={()=>void refreshAll()}><RefreshCw size={15}/></button>
          {view==='videos' || view==='jobs' ? <button type="button" className={styles.primaryButton} onClick={()=>setCard("prepare")}>准备发布</button> : null}
        </div>
      </header>
      <div className={styles.toolbar}>
        <nav aria-label="发布视图" className={styles.tabs}>{([['videos','成片'],['jobs','发布记录'],['accounts','账号']] as const).map(([id,label])=><button key={id} type="button" aria-pressed={view===id} onClick={()=>changeView(id)}>{label}</button>)}</nav>
      </div>
      {card ? null : feedback}
      {view==='videos' ? <>
        <div className={styles.tools}><label data-input-group className={styles.search}><Search size={16}/><input aria-label="搜索成片任务名称" placeholder="搜索任务名称" value={query} onChange={event=>setQuery(event.target.value)}/>{query ? <button type="button" aria-label="清空搜索" onClick={event=>{setQuery("");const input=event.currentTarget.previousElementSibling;if(input instanceof HTMLInputElement)input.focus();}}><X size={14}/></button> : null}</label><span className={styles.muted}>{loading ? "正在读取…" : `${visibleVideos.length} 项`}</span></div>
        {visibleVideos.length ? <ol className={styles.records} aria-label="成片列表">{visibleVideos.map(task=><li key={task.id}><button type="button" className={styles.objectRow} aria-label={`检查成片 ${task.name}`} aria-pressed={selected?.id===task.id} onClick={()=>{selectTask(task.id);setCard('prepare');}}><Film size={18}/><span className={styles.recordBody}><strong>{task.name}</strong><small>V{task.timeline_sequence}{currentOutputReady && selected?.id===task.id ? " · 视频已就绪" : ""}</small></span><time>{formatTime(task.updated_at)}</time><ArrowRight size={15}/></button></li>)}</ol> : error && !tasks.length ? null : <div className={styles.emptyStage}><Film size={22}/><p>{loading ? "正在读取成片" : query ? "没有匹配的成片任务" : "暂无成片"}</p><Link href="/production">查看创作任务</Link></div>}
        {readAt && visibleVideos.length ? <p className={styles.source}>上次刷新 {formatTime(readAt)}</p> : null}
      </> : null}
      {view==='jobs' ? <>
        <div className={styles.tools}>{targetSelector}<button className={styles.secondaryButton} type="button" disabled={!selected || busy!==null} onClick={()=>void refreshJobs(selected?.id ?? null)}>刷新结果</button></div>
        {selected && jobsErrors[selected.id] ? <div role="alert" className={styles.gate}>发布记录读取失败，当前结果未确认。</div> : null}
        {jobs.length ? <ol className={styles.records} aria-label="发布记录列表">{jobs.map(job=><li key={job.id}><button className={styles.objectRow} type="button" onClick={()=>{setSelectedJobId(job.id);setCard('job');}}><Send size={18}/><span className={styles.recordBody}><strong>{statusLabels[job.status]}</strong><small>{selected?.name} · {job.events.length ? formatTime(job.events.at(-1)!.created_at) : "事件时间未知"}</small></span><ArrowRight size={15}/></button></li>)}</ol> : selected && jobsLoading[selected.id] ? <p role="status">正在读取发布记录…</p> : selected && jobsErrors[selected.id] ? null : <div className={styles.emptyStage}><Send size={20}/><p>{selected ? "当前任务没有已保存的发布作业。" : "选择任务查看发布记录。"}</p></div>}
        {selected && !jobsErrors[selected.id] && jobsReadAt[selected.id] ? <p className={styles.source}>上次刷新 {formatTime(jobsReadAt[selected.id])}</p> : null}
      </> : null}
      {view==='accounts' ? <div className={styles.connectorPage}>
        {publishingError ? <div role="alert" className={styles.gate}>账号信息读取失败。<button type="button" onClick={()=>void refreshPublishing()}>重新读取账号</button></div> : null}
        <section className={styles.connectorGroup}>
          <div className={styles.connectorHead}><h2>发布平台</h2></div>
          <p className={styles.source}>外部数据尚未接入。可在「发布记录」查看已保存的发布结果。</p>
          <ol className={styles.connectorGrid} aria-label="发布平台">{platforms.map(platform => {
            const account = accounts.find(item => item.platform === platform.platform);
            const status = accountStatus(platform, account, verifiedAccountRef);
            const description = account ? `${account.account_ref} · 上次核验 ${formatTime(account.verified_at)}` : null;
            return <li key={platform.platform}><button className={styles.connectorItem} type="button"
              onClick={() => { invalidatePendingOperation(); setSelectedPlatform(platform.platform); setCard("account"); }}>
              <PlatformBrandIcon platform={platform.platform} />
              <span className={styles.connectorCopy}>
                <span className={styles.connectorTitle}><strong>{platform.label}</strong><span className={status === "本轮已核验" ? styles.connectedPill : styles.statusPill}>{status}</span></span>
                {description ? <small>{description}</small> : null}
              </span>
              <span className={styles.connectorAction} aria-hidden>{account || !platform.browser_connect ? <ChevronRight size={16} /> : <Plus size={16} />}</span>
            </button></li>;
          })}</ol>
          {!platforms.length && !publishingError ? <p className={styles.emptyStage}>平台信息尚未读取。</p> : null}
        </section>
        <section className={styles.connectorGroup}>
          <div className={styles.connectorHead}><h2>你的素材与来源</h2></div>
          <div className={styles.connectorGrid}>
            <Link className={styles.connectorItem} href="/library?mode=manage"><span className={`${styles.brandBadge} ${styles.brandLocal}`} aria-hidden><FolderOpen size={18}/></span><span className={styles.connectorCopy}><span className={styles.connectorTitle}><strong>本地素材库</strong></span><small>从本机目录导入视频、图片和音频素材。</small></span><span className={styles.connectorAction} aria-hidden><ChevronRight size={16}/></span></Link>
            <Link className={styles.connectorItem} href="/sources"><span className={`${styles.brandBadge} ${styles.brandSource}`} aria-hidden><Globe size={18}/></span><span className={styles.connectorCopy}><span className={styles.connectorTitle}><strong>知识与信息源</strong></span><small>接入文档、网页与外部订阅源作为创作依据。</small></span><span className={styles.connectorAction} aria-hidden><Plus size={16}/></span></Link>
          </div>
        </section>
      </div> : null}
      {card==='prepare' ? <HomeCardDialog kind="config" title={selected ? `发布准备 · ${selected.name}` : "发布准备"} onClose={closeCard} footer={<>{selected ? <Link className={styles.secondaryButton} href={`/tasks/${encodeURIComponent(selected.id)}`}>打开任务检查</Link> : <Link href="/production">查看创作任务</Link>}{currentOutputReady && accountReady ? <button className={styles.primaryButton} type="button" disabled={busy!==null || submissionUnconfirmed || !currentDraft.title.trim() || !douyinCapability?.browser_publish} title={!douyinCapability?.browser_publish ? "当前平台未接通发布" : undefined} onClick={()=>void openPublishConfirmation()}><Send size={14}/>{busy==='preflight' ? "正在复核…" : "检查并确认抖音发布"}</button> : null}</>}>
        {feedback}<div className={styles.publishFlow}>{targetSelector}
          {selected ? <div className={styles.targetSummary} data-ready={currentOutputReady || undefined}><i aria-hidden /><span>发布目标：{selected.name} · {versionId ? `V${selected.timeline_sequence}` : "无当前版本"} · {currentOutputReady ? "当前视频产物可用" : "尚未核对可用视频"}</span></div> : <p>暂无创作任务。</p>}
          {versionLoading ? <p role="status">正在核对成片文件…</p> : null}
          {versionError ? <div role="alert" className={styles.gate}>成片版本核对失败。<button className={styles.secondaryButton} type="button" onClick={retryVersionDetail}>重新核对</button></div> : null}
          {currentOutputReady && videoArtifact?.url ? <div className={styles.previewStage}><video className={styles.preview} src={videoArtifact.url} controls preload="metadata" aria-label="当前成片预览"/></div> : null}
          {!selected?.output_ready || !versionId ? <p className={styles.gate}>这个任务还没有当前可发布成片。请打开任务继续制作。</p> : !versionLoading && !versionError && !currentOutputReady ? <p className={styles.gate}>当前版本未提供可核验的视频文件，暂不能作为发布目标；请打开任务检查成片。</p> : null}
          {currentOutputReady ? <div className={styles.accountCard}>
            <div className={styles.accountHeader}>
              <strong>抖音账号</strong>
              <span>{verifiedAccountRef ? `本轮核验：${verifiedAccountRef}` : connectedDouyin ? `上次核验：${connectedDouyin.account_ref}；需读取当前账号。` : "尚无账号核验记录。"}</span>
            </div>
            {publishingError ? <p role="alert">平台信息读取失败，请重新读取账号视图。</p> : douyinCapability && !douyinCapability.browser_connect ? <p className={styles.gate}>抖音账号接入当前不可用，请在账号视图核对接入状态。</p> : null}
            <div className={styles.accountActions}>
              <button className={styles.secondaryButton} type="button" disabled={busy!==null || !platforms.some(item=>item.platform==='douyin' && item.browser_connect)} onClick={()=>void connectDouyin()}>打开专用浏览器</button>
              <button className={styles.secondaryButton} type="button" disabled={busy!==null || !douyinCapability?.browser_connect} onClick={()=>void verifyDouyin()}>{busy==='verify' ? "正在核验…" : "重新核验当前抖音账号"}</button>
            </div>
          </div> : null}
          {currentOutputReady && accountReady ? <>
            {!douyinCapability?.browser_publish ? <p className={styles.gate}>当前平台未接通发布。</p> : null}<p className={styles.draftNote}>草稿仅保存在本轮页面内，并绑定 {selected?.name} · V{selected?.timeline_sequence}；切换目标保留各自草稿，刷新页面不会恢复。</p>
            <label className={styles.field}>发布标题<input aria-label="发布标题" value={currentDraft.title} maxLength={30} onChange={event=>updateDraft('title',event.target.value)}/></label>
            <label className={styles.field}>发布描述<textarea aria-label="发布描述" value={currentDraft.description} maxLength={1000} onChange={event=>updateDraft('description',event.target.value)}/></label>
            <label className={styles.field}>话题（逗号或换行分隔）<input aria-label="话题（逗号或换行分隔）" value={currentDraft.topics} onChange={event=>updateDraft('topics',event.target.value)}/></label>
          </> : null}
          <details><summary>发布能力与检查范围</summary><p>{douyinCapability?.requirement ?? "平台能力尚未读取，请在账号视图重试。"}</p><p>登录窗口、账号核验与本地排队均不代表平台已发布。</p><p>封面、尺寸、声音和检查结果请在任务中核对；账号核验与提交时再次检查真实当前成片版本。</p></details>
        </div>{confirmCard}
      </HomeCardDialog> : null}
      {card==='account' && activePlatform ? <HomeCardDialog kind="config" title={activePlatform.label} onClose={closeCard}>
        {feedback}<dl className={styles.properties}><div><dt>接入状态</dt><dd>{accountStatus(activePlatform, activeAccount, verifiedAccountRef)}</dd></div>{activeAccount ? <><div><dt>上次账号</dt><dd>{activeAccount.account_ref}</dd></div><div><dt>核验时间</dt><dd>{formatTime(activeAccount.verified_at)}</dd></div></> : null}</dl>
        {!activePlatform.browser_publish ? <p>当前无法从这里发布到该平台。</p> : null}
        {selectedPlatform==='douyin' && activePlatform.browser_connect ? <div className={styles.tools}>
          <button className={styles.secondaryButton} type="button" disabled={busy!==null} onClick={()=>void connectDouyin()}>打开专用浏览器</button>
          <button className={styles.secondaryButton} type="button" disabled={busy!==null} onClick={()=>void verifyDouyin()}>读取当前账号</button>
        </div> : null}
        <details><summary>接入诊断</summary><p>{activePlatform.requirement}</p></details>
      </HomeCardDialog> : null}
      {card==='job' && selectedJob ? <HomeCardDialog kind="detail" title={statusLabels[selectedJob.status]} onClose={closeCard} footer={<button className={styles.secondaryButton} type="button" onClick={()=>void refreshJobs(selected?.id ?? null)}>刷新结果</button>}>
        <dl className={styles.properties}><div><dt>创作任务</dt><dd>{selected?.name}</dd></div><div><dt>平台</dt><dd>{typeof jobPlatform==='string' ? platformNames[jobPlatform] ?? "未知" : "未知"}</dd></div><div><dt>账号</dt><dd>{typeof jobAccount==='string' ? jobAccount : "未知"}</dd></div><div><dt>成片版本</dt><dd>{typeof jobFacts?.timeline_version_id==='string' ? "发布时固定版本" : "未知"}</dd></div></dl>
        {typeof jobFacts?.title==='string' ? <p>发布标题：{jobFacts.title}</p> : null}{queueReason(selectedJob) ? <p>{queueReason(selectedJob)}</p> : null}{selectedJob.impact ? <p>{selectedJob.impact}</p> : null}{selectedJob.repair_action ? <p>处理：{selectedJob.repair_action}</p> : null}
        {typeof selectedJob.events.find(event=>event.type==='platform_publish_succeeded')?.payload.remote_publish_id==='string' ? <p>平台返回编号：{String(selectedJob.events.find(event=>event.type==='platform_publish_succeeded')?.payload.remote_publish_id)}</p> : null}
        {selectedJob.events.length ? <p>上次更新 {formatTime(selectedJob.events.at(-1)!.created_at)}</p> : null}
        {selectedJob.events.length ? <details><summary>发布进度</summary><ol>{selectedJob.events.map((event,index)=><li key={index}>{publishEventLabels[event.type] ?? "发布记录已更新"} · {formatTime(event.created_at)}</li>)}</ol></details> : null}
      </HomeCardDialog> : null}
    </div>
  </AppShell>;
}
