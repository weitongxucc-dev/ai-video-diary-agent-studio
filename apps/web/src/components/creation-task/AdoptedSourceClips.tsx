import type { AdoptedSourceClip } from "@/lib/types/creation-plans";
import type { ComponentProps } from "react";
import { SourceRevisionRecovery } from "./SourceRevisionRecovery";
import styles from "./SourceRevisionRecovery.module.css";

export function AdoptedSourceClips({ clips, recovery }: { clips: AdoptedSourceClip[];
    recovery: Omit<ComponentProps<typeof SourceRevisionRecovery>, "source" | "clips"> }) {
    const sources = new Map<string, AdoptedSourceClip[]>();
    for (const clip of clips) {
        const windows = sources.get(clip.asset_id);
        if (windows) windows.push(clip);
        else sources.set(clip.asset_id, [clip]);
    }
    return <details className={styles.section}>
        <summary>查看已采用的 {clips.length} 个片段</summary>
        <ol>
            {clips.map((clip, index) => <li key={index}>
                <strong>{clip.file_name}</strong>
                <p>{clip.source_start_seconds}–{clip.source_end_seconds} 秒 · {clip.preserve_audio ? "保留原声" : "不使用原声"}</p>
                <p>{clip.reason}</p>
                <details>
                    <summary>片段来源</summary>
                    <dl className={styles.facts}>
                        <div><dt>素材编号</dt><dd>{clip.asset_id}</dd></div>
                        <div><dt>当前绑定的素材修订</dt><dd><time dateTime={clip.asset_updated_at}>{clip.asset_updated_at}</time></dd></div>
                        <div><dt>片段编号</dt><dd>{clip.segment_id}</dd></div>
                        <div><dt>片段版本</dt><dd>{clip.segment_version}</dd></div>
                    </dl>
                </details>
            </li>)}
        </ol>
        {Array.from(sources, ([assetId, windows]) =>
            <SourceRevisionRecovery key={assetId} {...recovery} source={windows[0]} clips={windows} />)}
    </details>;
}
