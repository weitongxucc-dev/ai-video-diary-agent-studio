"use client";
import { useRef, useState } from "react";
import { checkMediaLink, importMediaLink, mediaLinkErrorMessage, type MediaLinkCheck, type MediaLinkImport } from "@/lib/media-link-api";
export function useMediaLinkImport(onImported: () => Promise<void>) {
    const [linkUrl, setLinkUrl] = useState("");
    const [linkBusy, setLinkBusy] = useState<"check" | "import" | null>(null);
    const [linkCheck, setLinkCheck] = useState<MediaLinkCheck | null>(null);
    const [linkImport, setLinkImport] = useState<MediaLinkImport | null>(null);
    const [linkError, setLinkError] = useState("");
    const revision = useRef(0);
    const checkedInput = useRef<string | null>(null);

    function changeLinkUrl(value: string) {
        revision.current += 1;
        checkedInput.current = null;
        setLinkUrl(value);
        setLinkCheck(null);
        setLinkImport(null);
        setLinkError("");
        setLinkBusy(current => current === "check" ? null : current);
    }

    async function runLinkCheck() {
        const input = linkUrl.trim();
        if (!input || linkBusy) return;
        const check = ++revision.current;
        checkedInput.current = null;
        setLinkCheck(null);
        setLinkBusy("check");
        setLinkError("");
        setLinkImport(null);
        try {
            const result = await checkMediaLink(input);
            if (check !== revision.current) return;
            checkedInput.current = input;
            setLinkCheck(result);
        }
        catch (cause) {
            if (check === revision.current) setLinkError(mediaLinkErrorMessage(cause));
        }
        finally {
            if (check === revision.current) setLinkBusy(null);
        }
    }
    async function runLinkImport() {
        const input = linkUrl.trim();
        if (linkBusy || !linkCheck?.supported || checkedInput.current !== input) return;
        setLinkBusy("import");
        setLinkError("");
        try {
            const result = await importMediaLink(input);
            setLinkImport(result);
            setLinkCheck(null);
            checkedInput.current = null;
        }
        catch (cause) {
            setLinkImport(null);
            setLinkCheck(null);
            checkedInput.current = null;
            setLinkBusy(null);
            setLinkError(mediaLinkErrorMessage(cause, "import"));
            return;
        }
        try {
            await onImported();
        } catch {
            setLinkError("已导入，暂时无法刷新素材列表，请稍后刷新查看。");
        } finally {
            setLinkBusy(null);
        }
    }
    return { linkUrl, changeLinkUrl, linkBusy, linkCheck, linkImport, linkError, runLinkCheck, runLinkImport };
}
