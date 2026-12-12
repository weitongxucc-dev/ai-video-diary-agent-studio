import { CreationPlanApiError } from "@/lib/api";
import type { ClipPreviewPreparationShape } from "@/lib/api/device-preparation";

export function errorDetails(cause: unknown): {
    message: string; impact: string | null; repairAction: string | null; code: string | null;
    clipPreviewPreparation?: ClipPreviewPreparationShape;
} {
    if (cause instanceof CreationPlanApiError) {
        return {
            message: cause.reason || cause.message,
            impact: cause.impact,
            repairAction: cause.repairAction,
            code: cause.code,
            ...(cause.clipPreviewPreparation ? { clipPreviewPreparation: cause.clipPreviewPreparation.shape } : {}),
        };
    }
    return {
        message: cause instanceof Error ? cause.message : "操作没有完成。",
        impact: null,
        repairAction: null,
        code: null,
    };
}
