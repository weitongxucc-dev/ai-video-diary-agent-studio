import type { AdoptedSourceClip } from "@/lib/types/creation-plans";
import styles from "./SourceRevisionRecovery.module.css";

export function AdoptedSourceClips({ clips }: { clips: AdoptedSourceClip[] }) {
    return <details className={styles.section}>
        <summary>查看已采用的 {clips.length} 个片段</summary>
        <ol>
            {clips.map((clip, index) => <li key={index}>
                <strong>{clip.file_name}</strong>
                <p>{clip.source_start_seconds}–{clip.source_end_seconds} 秒 · {clip.preserve_audio ? "保留原声" : "不使用原声"}</p>
                <p>{clip.reason}</p>
                <details>
                    <summary>采用时的来源</summary>
                    <dl className={styles.facts}>
                        <div><dt>素材编号</dt><dd>{clip.asset_id}</dd></div>
                        <div><dt>素材修订</dt><dd><time dateTime={clip.asset_updated_at}>{clip.asset_updated_at}</time></dd></div>
                        <div><dt>片段编号</dt><dd>{clip.segment_id}</dd></div>
                        <div><dt>片段版本</dt><dd>{clip.segment_version}</dd></div>
                    </dl>
                </details>
            </li>)}
        </ol>
    </details>;
}
