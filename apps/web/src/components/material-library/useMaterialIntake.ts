"use client";
import { useEffect, useRef, useState } from "react";
import { useWorkspacePage } from "../workbench/context";
import { getMaterialIntakeStatus, bindMaterialIntake, confirmMaterialCopyComplete } from "@/lib/api";
import type { MaterialPendingCopy } from "@/lib/types";
import type { IntakeStatus } from './material-state';
import { visibleError } from './material-errors';
type IntakeAction = "bind" | "refresh" | "confirm";

export function useMaterialIntake(readLocally = true) {
    const viewActive = (useWorkspacePage()?.active ?? true) && readLocally;
    const [intake, setIntake] = useState<IntakeStatus | null>(null);
    const [intakeError, setIntakeError] = useState("");
    const [intakeBusy, setIntakeBusy] = useState<IntakeAction | null>("refresh");
    const intakeRevision = useRef(0);
    const intakeAction = useRef<IntakeAction | null>(null);

    function beginAction(action: IntakeAction) {
        intakeAction.current = action;
        const revision = ++intakeRevision.current;
        setIntakeBusy(action);
        return revision;
    }

    function endAction() {
        intakeAction.current = null;
        setIntakeBusy(null);
    }

    useEffect(() => {
        if (!viewActive) return;
        let active = true;
        let inFlight = false;
        async function refresh() {
            if (inFlight || intakeAction.current)
                return;
            inFlight = true;
            const revision = ++intakeRevision.current;
            try {
                const status = await getMaterialIntakeStatus();
                if (active && revision === intakeRevision.current) {
                    setIntake(status);
                    setIntakeError("");
                }
            }
            catch (cause) {
                if (active && revision === intakeRevision.current)
                    setIntakeError(visibleError(cause, "无法查看素材目录状态，请重试。"));
            }
            finally {
                inFlight = false;
                if (active && revision === intakeRevision.current)
                    setIntakeBusy((current) => current === "refresh" ? null : current);
            }
        }
        void refresh();
        const timer = window.setInterval(() => {
            if (document.visibilityState === "visible")
                void refresh();
        }, 15000);
        return () => { active = false; window.clearInterval(timer); };
    }, [viewActive]);
    async function refreshIntakeStatus() {
        if (intakeAction.current === "bind" || intakeAction.current === "confirm") return;
        const revision = beginAction("refresh");
        try {
            const status = await getMaterialIntakeStatus();
            if (revision === intakeRevision.current) {
                setIntake(status);
                setIntakeError("");
            }
        }
        catch (cause) {
            if (revision === intakeRevision.current)
                setIntakeError(visibleError(cause, "无法查看素材目录状态，请重试。"));
        }
        finally {
            if (revision === intakeRevision.current) endAction();
        }
    }
    async function bindIntake() {
        const directory = intake?.configured_directory;
        if (intakeAction.current || !directory || !intake.binding_available || intake.directory_state !== "ready" || intake.bound_to_current_workspace)
            return;
        beginAction("bind");
        setIntakeError("");
        try {
            setIntake(await bindMaterialIntake(directory));
        }
        catch (cause) {
            setIntakeError(visibleError(cause, "接入失败。请核对目录后重新确认。"));
            try {
                setIntake(await getMaterialIntakeStatus());
            }
            catch { /* Preserve the reviewed directory and error. */ }
        }
        finally {
            endAction();
        }
    }
    async function confirmCopy(file: MaterialPendingCopy) {
        if (intakeAction.current) return;
        beginAction("confirm");
        setIntakeError("");
        try {
            const result = await confirmMaterialCopyComplete({ ...file, confirmation_source: "manual" });
            setIntake(result.intake);
        }
        catch (cause) {
            setIntakeError(visibleError(cause, "复制完成确认未保存，请重新检查文件后重试。"));
        }
        finally {
            endAction();
        }
    }
    async function readIntakeAfterScan() {
        if (intakeAction.current) return;
        const revision = ++intakeRevision.current;
        const status = await getMaterialIntakeStatus();
        if (revision === intakeRevision.current) setIntake(status);
    }
    return { intake, intakeError, intakeBusy, refreshIntakeStatus, bindIntake, confirmCopy, readIntakeAfterScan };
}
