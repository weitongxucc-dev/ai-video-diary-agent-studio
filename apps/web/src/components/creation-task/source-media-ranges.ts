import type { SourceMediaSelection } from "@/lib/types/creation-plans";

export function formatSourceMediaRanges(source: SourceMediaSelection): string {
    if (source.source_windows?.length) {
        return source.source_windows
            .map(({ start_ms, end_ms }) => `${start_ms / 1000}–${end_ms / 1000} 秒`)
            .join("、");
    }
    return `${source.source_start_seconds}–${source.source_end_seconds} 秒`;
}
