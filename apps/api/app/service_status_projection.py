from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# 四档只解释字段和已发生的调用观测，不保存观测，也不探测服务。
LLM_SERVICE_MISSING = "missing"        # 未填写
LLM_SERVICE_UNVERIFIED = "unverified"  # 已填写，未验证
LLM_SERVICE_AVAILABLE = "available"    # 可用（真的连通过）
LLM_SERVICE_FAILED = "failed"          # 失败（真的试过且没成功）

_LLM_SERVICE_LABELS = {
    LLM_SERVICE_MISSING: "未填写",
    LLM_SERVICE_UNVERIFIED: "已填写，未验证",
    LLM_SERVICE_AVAILABLE: "可用",
    LLM_SERVICE_FAILED: "失败",
}

_CREDENTIAL_OBSERVATION = {
    "unknown": ("密钥状态未知", "本次运行尚未核实这把工作区密钥。"),
    "unavailable": ("密钥暂不可读", "最近一次钥匙串读取未能取得这把工作区密钥。"),
}

_LLM_SERVICE_FAILURE_REASONS = {
    "key_rejected": "服务拒绝了这把密钥。这一步是真的连到了服务，是密钥没通过。",
    "address_unreachable": "连不上设置里的服务地址。可能是地址填错，或当前网络到不了这个服务。",
    "timeout": "等模型回复超时，这一轮没有拿到回复。",
}

_LLM_SERVICE_DEFAULT_FAILURE_REASON = (
    "上一次真实尝试没有成功，但日志里没有留下能说明原因的信息，拿不到更具体的原因。"
)


def service_state(
    *, fields_filled: bool, verification: Mapping[str, Any] | None,
) -> str:
    if not fields_filled:
        return LLM_SERVICE_MISSING
    if verification is None:
        return LLM_SERVICE_UNVERIFIED
    return LLM_SERVICE_AVAILABLE if verification["ok"] else LLM_SERVICE_FAILED


def project_service_status(
    *, fields_filled: bool, verification: Mapping[str, Any] | None,
    credential_state: str | None = None,
    anonymous_local: bool = False,
) -> dict[str, Any]:
    if credential_state in _CREDENTIAL_OBSERVATION:
        label, detail = _CREDENTIAL_OBSERVATION[credential_state]
        return {"state": credential_state, "label": label, "detail": detail,
                "fields_filled": False, "verified": False, "cause": "credential_" + credential_state,
                "repair_action": "在当前工作区验证文字模型连接，或发起一次实际调用后再查看。", "observed_at": ""}
    state = service_state(fields_filled=fields_filled, verification=verification)
    if state == LLM_SERVICE_MISSING:
        detail = "服务地址、模型或 API Key 没有填全，现在走不了外部文字模型。"
    elif state == LLM_SERVICE_UNVERIFIED:
        detail = "已填写连接所需的设置，但还没有真的连过一次服务。发起一次对话或写稿后，这里会显示实际调用结果。"
    elif state == LLM_SERVICE_AVAILABLE:
        detail = "上一次真实调用成功返回了回复，使用的是当前连接设置。"
    elif anonymous_local and verification.get("cause") == "key_rejected":
        detail = "本机模型服务拒绝了免密连接。请检查服务的认证设置，需要时在曜核中填写该服务的 API Key。"
    else:
        detail = verification.get("detail") or _LLM_SERVICE_FAILURE_REASONS.get(
            str(verification.get("cause")), _LLM_SERVICE_DEFAULT_FAILURE_REASON
        )
    return {
        "state": state,
        "label": _LLM_SERVICE_LABELS[state],
        "detail": detail,
        "fields_filled": fields_filled,
        "verified": state == LLM_SERVICE_AVAILABLE,
        "cause": str(verification.get("cause")) if verification else "",
        "repair_action": str(verification.get("repair_action", "")) if verification else "",
        "observed_at": str(verification.get("observed_at")) if verification else "",
    }
