import type { CreationTaskSubtitleTrack } from "@/lib/types";
import type { errorDetails } from "./request-errors";

export type SaveFeedback = {
    error: ReturnType<typeof errorDetails> | null;
    notice: string | null;
};

type NativeSaveResult = { saved: boolean; canceled?: boolean; fileName?: string; error?: string };

const retrySave = "请返回作品检查所选内容是否可用，再选择保存位置重试。";
const nativeSaveActions = new Set([
    "保存位置已不可用，请选择其他文件夹。",
    "保存位置空间不足，请释放空间或选择其他位置。",
    "无法写入所选位置，请选择可写的文件夹。",
    "保存来源已失效，请返回当前应用窗口后重试。",
    "当前无法按原选择保存，请刷新作品后重新选择。",
    "暂时无法读取所选内容，请返回作品核对后重试。",
]);

function unsaved(label: string, nextStep: string): SaveFeedback {
    const retained = label === "字幕" ? "当前任务与字幕草稿未修改。" : "";
    return { error: { message: `${label}没有保存到本地。${retained}${nextStep}`, repairAction: null, impact: null, code: null }, notice: null };
}

async function saveLocally(label: string, save: () => Promise<NativeSaveResult>): Promise<SaveFeedback> {
    try {
        const result = await save();
        if (result.error) return unsaved(label, nativeSaveActions.has(result.error) ? result.error : retrySave);
        if (result.saved) return { error: null, notice: `${label === "成片" ? "" : label}已保存${result.fileName ? `：${result.fileName}` : "到所选位置"}` };
        if (result.canceled) return { error: null, notice: `已取消保存${label}。` };
        return unsaved(label, retrySave);
    } catch {
        return unsaved(label, retrySave);
    }
}

export async function saveTaskVideo(taskId: string, expectedVersionId: string | null): Promise<SaveFeedback> {
    if (!expectedVersionId) return unsaved("成片", "当前成片还无法核对版本，请刷新作品并等待当前版本制作完成。");
    const saver = window.electronAPI?.saveRenderedVideo;
    if (!saver) return unsaved("成片", "请在桌面应用中保存成片。");
    return saveLocally("成片", () => saver(taskId, expectedVersionId));
}

export async function saveTaskCover(taskId: string, coverId: string): Promise<SaveFeedback> {
    const saver = window.electronAPI?.saveCoverImage;
    if (!saver) return unsaved("封面", "请在桌面应用中保存封面。");
    return saveLocally("封面", () => saver(taskId, coverId));
}

export async function saveTaskSubtitles(taskId: string, mode: "zh" | "en" | "zh-en", versionId: string | null, tracks: CreationTaskSubtitleTrack[], activeTrack: CreationTaskSubtitleTrack | null): Promise<SaveFeedback> {
    const usableTrack = (language: "zh-CN" | "en-US") => [activeTrack, ...tracks].find((track) =>
        track?.language === language && track.status === "valid" && track.cues.length > 0);
    const chinese = usableTrack("zh-CN");
    const english = usableTrack("en-US");
    if (!versionId || (mode !== "en" && !chinese) || (mode !== "zh" && !english)) {
        return unsaved("字幕", "当前版本缺少所选语言的有效字幕，请先检查或生成字幕。");
    }
    const saver = window.electronAPI?.saveSubtitleFile;
    if (!saver) return unsaved("字幕", "请在桌面应用中保存字幕。");
    return saveLocally("字幕", () => saver({
        taskId,
        expectedVersionId: versionId,
        mode,
        ...(mode !== "en" ? { zhTrackId: chinese!.id } : {}),
        ...(mode !== "zh" ? { enTrackId: english!.id } : {}),
    }));
}
