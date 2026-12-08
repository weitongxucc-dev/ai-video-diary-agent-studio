"use client";
import { WorkspaceAudio } from "../workbench/WorkspaceMedia";
import Link from "next/link";
import { useId } from "react";
import { AppSelect, AppSelectOption } from "../AppSelect";
import { Button } from "../ui/button";
import { AlertCircle, Check, LoaderCircle, Mic, Volume2 } from "lucide-react";
import { apiUrl } from "@/lib/api";
import type { CreationPlanVoiceReference, CreationTaskRecording, CreationTaskVoiceOption } from "@/lib/types";
import { DeliveryVoiceSample } from "./DeliveryVoiceSample";
import type { BusyAction } from './edit-context';
import styles from "../CreationTaskWorkspace.module.css";

const voiceUnavailableReasons: Record<string, string> = {
    voice_reference_unavailable: "声音参考暂不可用，请检查来源和使用范围。",
    voice_language_unavailable: "声音不支持当前方案语言。",
};
const voiceUnavailableReason = (reason: string | null) => reason && voiceUnavailableReasons[reason]
    || "此声音暂不可用，服务未提供可显示的具体原因。";
export function voiceVersionKey(voice: Pick<CreationTaskVoiceOption, "profile_id" | "version">) {
    return JSON.stringify([voice.profile_id, voice.version]);
}

type Props = {
    taskId: string;
    canReviseScript: boolean;
    scriptConfirmed: boolean;
    scriptSectionCount: number;
    boundVoice: CreationPlanVoiceReference | null;
    deliveryLanguage: string;
    voices: CreationTaskVoiceOption[];
    selectedVoice: CreationTaskVoiceOption | undefined;
    voiceSelectionBlockedReason: string | null;
    recordings: CreationTaskRecording[];
    recordingsError: string | null;
    busy: BusyAction | null;
    onRecord: () => void;
    onReviseScript: () => void;
    onAdoptRecording: (recording: CreationTaskRecording) => void;
    onVoiceChange: (versionKey: string) => void;
    onUseVoice: () => void;
};
export function NarrationPreparation({ taskId, canReviseScript, scriptConfirmed, scriptSectionCount, boundVoice, deliveryLanguage, voices, selectedVoice, voiceSelectionBlockedReason, recordings, recordingsError, busy, onRecord, onReviseScript, onAdoptRecording, onVoiceChange, onUseVoice }: Props) {
    const labelId = useId();
    const unavailable = voices.filter(voice => !voice.runnable);
    const boundKey = boundVoice && voiceVersionKey(boundVoice);
    const boundOption = voices.find(voice => voiceVersionKey(voice) === boundKey);
    const alternatives = voices.filter(voice => voiceVersionKey(voice) !== boundKey);
    const choice = selectedVoice ?? boundVoice;
    const option = selectedVoice ?? boundOption;
    const voiceSelectionDisabled = busy !== null || voiceSelectionBlockedReason !== null;
    const sampleLanguages = (["zh", "en"] as const).filter(language =>
        deliveryLanguage.includes(language === "zh" ? "zh-CN" : "en-US") &&
        (choice?.language === language || choice?.language === "zh-en"));
    return (<section className={styles.workSection}>
            <div className={styles.emptyAction}>
              <Volume2 size={30}/>
              <h2>准备配音</h2>
              <p>可采用本人录音，或使用已选声音制作。</p>
              {scriptConfirmed ? <Button variant="outline" className={styles.secondaryButton} disabled={busy !== null} onClick={onRecord} type="button"><Mic size={16}/>录一段旁白</Button> : null}
              {canReviseScript ? <Button variant="outline" className={styles.secondaryButton} disabled={busy !== null} onClick={onReviseScript} type="button">修改文案</Button> : null}
              {recordingsError ? <p role="alert">已保存录音读取失败：{recordingsError}</p> : null}
              {recordings.map((recording) => (<article key={recording.source_ref}>
                  <strong>本机录音 · {(recording.duration_ms / 1000).toFixed(1)} 秒</strong>
                  <WorkspaceAudio controls preload="metadata" src={apiUrl(recording.audio_url)}/>
                  <span>{recording.applied ? "已采用为当前配音" : "已保存 · 尚未采用"}</span>
                  {!recording.applied ? (scriptConfirmed && scriptSectionCount === 1 ?
                <Button className="modern-primary-button" disabled={busy !== null} onClick={() => onAdoptRecording(recording)} type="button">{busy === "recording-adopt" ? <LoaderCircle className="is-spinning" size={16}/> : <Check size={16}/>}采用这段录音</Button>
                : <p>当前文案不是单段确认稿，无法确定录音对应关系；请先整理为一个明确段落。</p>) : null}
                </article>))}
              {boundVoice ? <p>作品声音 · {boundOption?.person_display_name ?? "已选声音"} · {boundVoice.version}</p> : null}
              {voiceSelectionBlockedReason ? <p role="status">{voiceSelectionBlockedReason}</p> : null}
              {alternatives.length ? <div className={styles.voiceSelection}>
                <div className={styles.field}>
                  <span id={labelId}>用于生成配音的声音</span>
                  <AppSelect aria-labelledby={labelId} disabled={voiceSelectionDisabled} onValueChange={onVoiceChange}
                    value={selectedVoice ? voiceVersionKey(selectedVoice) : ""}>
                    <AppSelectOption value="" disabled>选择声音版本</AppSelectOption>
                    {alternatives.map(voice => <AppSelectOption key={voiceVersionKey(voice)} value={voiceVersionKey(voice)} disabled={!voice.runnable}>
                      {voice.person_display_name} · {voice.version}
                    </AppSelectOption>)}
                  </AppSelect>
                </div>
                <Button className="modern-primary-button" disabled={voiceSelectionDisabled || !selectedVoice}
                  onClick={onUseVoice} type="button">
                  {busy === "voice-select" ? <LoaderCircle className="is-spinning" size={16}/> : <Check size={16}/>}
                  {boundVoice ? "更换声音" : "采用此声音"}
                </Button>
              </div> : boundVoice
                ? (!voiceSelectionBlockedReason ? <p>暂无其他可供选择的声音版本。</p> : null)
                : <div className={styles.voiceMissing}><AlertCircle size={18}/><div><strong>还没有可用于生成配音的授权声音</strong><p>你仍可采用这次本人录音；使用声音模型时再登记获得授权的声音。</p></div><Link className="modern-primary-button" href={`/profiles?view=voices&task=${encodeURIComponent(taskId)}`}>添加声音</Link></div>}
              {choice && option?.runnable !== false && sampleLanguages.length ? <details>
                <summary>试听样句</summary>
                {sampleLanguages.map(language => <DeliveryVoiceSample key={JSON.stringify([taskId, choice.profile_id, choice.version, language])}
                  language={language} profileId={choice.profile_id} version={choice.version} />)}
              </details> : null}
              {unavailable.length ? <div role="status"><ul aria-label="暂不可用的声音">{unavailable.map(voice => <li key={`${voice.profile_id}:${voice.version}`}>{voice.person_display_name} · {voice.version}：{voiceUnavailableReason(voice.runnable_reason)}</li>)}</ul><Link href={`/profiles?view=voices&task=${encodeURIComponent(taskId)}`}>检查声音参考</Link></div> : null}
            </div>
          </section>);
}
