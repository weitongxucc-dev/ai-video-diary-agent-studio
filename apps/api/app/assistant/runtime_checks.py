from __future__ import annotations

import os
import json
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from app.assistant.tool_sources import tool_sources_readable
from app.assistant.runtime_paths import extension_path, runtime_bundle
from app.editing_resource_catalog import PACKAGED_CORE_METHODS, read_packaged_skill_document

_PI_MODEL_CATALOG_VERSION = re.compile(r'export const PI_VERSION\s*=\s*"([^"]+)"')


@lru_cache(maxsize=1)
def pi_sdk_version() -> str | None:
    """The single pinned Pi SDK version, read from the bundled runtime catalog.

    ``agent_runtime/pi-model-catalog.mjs`` is the one place the release pin is
    declared; the Python host derives its version from the same source instead
    of hardcoding a second copy that can drift.
    """
    catalog = runtime_bundle(extension_path()) / "pi-model-catalog.mjs"
    try:
        text = catalog.read_text(encoding="utf-8")
    except OSError:
        return None
    match = _PI_MODEL_CATALOG_VERSION.search(text)
    return match.group(1) if match else None


# Backwards-compatible alias for callers and tests that import the pinned
# version directly. The bundled runtime catalog remains the single source;
# there is no second hardcoded copy to drift out of sync.
PI_SDK_VERSION = pi_sdk_version()


def sdk_module(pi_executable: str) -> Path | None:
    launcher = Path(pi_executable).resolve()
    for parent in launcher.parents:
        if parent.name == "pi-coding-agent" and parent.parent.name == "@earendil-works":
            module = parent / "dist" / "index.js"
            return module if module.is_file() else None
    # The official installer selects a release via its launcher, outside the npm tree.
    if launcher.name == "pi" and launcher.parent.name == "bin":
        install = launcher.parent.parent / "install"
        try:
            version = (install / "current-version").read_text().strip()
        except OSError:
            return None
        if version == pi_sdk_version():
            module = install / "releases" / version / "node_modules/@earendil-works/pi-coding-agent/dist/index.js"
            return module if module.is_file() else None
    return None


def runtime_node_path(pi: str | None, path: str) -> str:
    dirs = [str(Path(pi).parent)] if pi else []
    if pi and Path(pi).resolve() == (Path.home() / ".pi/agent/bin/pi").resolve():
        data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        managed_bin = data_home / "pi-node/current/bin"
        if (managed_bin / "node").is_file():
            dirs.insert(0, str(managed_bin))
        dirs.append(str(Path.home() / ".local/bin"))
    return os.pathsep.join([*dirs, path])


def runtime_bundle_readable(extension: Path) -> bool:
    root = runtime_bundle(extension)
    names = (
        "host.mjs", "session.mjs", "context-policy.mjs", "context-capacity.mjs", "result.mjs", "input-delivery.mjs",
        "native-tools.mjs", "pi-model-catalog.mjs", "model-attempts.mjs",
        "home-evidence-continuation.mjs", "output-review-continuation.mjs",
        "skills/manifest.mjs", "skills/read-packaged-skill.mjs",
        "prompts/action-selection.md", "prompts/review-result.md",
    )
    if not all((root / name).is_file() and os.access(root / name, os.R_OK) for name in names):
        return False
    return all(read_packaged_skill_document(root / "skills", name) is not None for name in PACKAGED_CORE_METHODS)

def _pi_executable() -> str | None:
    configured = os.getenv("AI_VIDEO_DIARY_PI_EXECUTABLE")
    if configured:
        return configured if Path(configured).is_file() else None
    discovered = shutil.which("pi")
    if discovered:
        return discovered
    managed = Path.home() / ".pi/agent/bin/pi"
    if managed.is_file():
        return str(managed)
    # Desktop apps launched from Finder do not inherit the interactive nvm PATH.
    candidates = sorted((Path.home() / ".nvm" / "versions" / "node").glob("v*/bin/pi"), reverse=True)
    return str(candidates[0]) if candidates else None


def _runtime_node_pinned() -> bool:
    """True when the packaged desktop pinned the bundled Node runtime."""
    return os.getenv("AI_VIDEO_DIARY_PI_NODE_EXECUTABLE") is not None


def _node_executable(pi: str | None, path: str) -> str | None:
    """Resolve Node for the runtime check and the Pi host.

    Packaged builds pin AI_VIDEO_DIARY_PI_NODE_EXECUTABLE to the bundled node;
    a missing or unusable bundled node must fail closed instead of falling back
    to the user's global install. Development keeps the PATH search.
    """
    if _runtime_node_pinned():
        configured = os.getenv("AI_VIDEO_DIARY_PI_NODE_EXECUTABLE")
        return configured if configured and os.access(configured, os.X_OK) else None
    return shutil.which("node", path=path)


def runtime_checks(extension: Path, find_pi) -> list[dict]:
    """Local conversation dependencies only; no provider request or secret lookup."""
    pi = find_pi()
    pi_ready = bool(pi and os.access(pi, os.X_OK))
    node_path = runtime_node_path(pi, os.environ.get("PATH", ""))
    packaged = _runtime_node_pinned()
    node = _node_executable(pi, node_path)
    node_ready = False
    node_reason = ("对话运行环境缺失或不可用；对话程序还未启动，不代表密钥被拒。" if packaged
                   else "未找到 Node.js；对话程序还未启动，不代表密钥被拒。")
    if node:
        try:
            result = subprocess.run(
                [node, "--version"], capture_output=True, text=True, timeout=5,
                check=False, env={"PATH": node_path},
            )
        except (OSError, subprocess.TimeoutExpired):
            node_reason = ("对话运行环境无法核验；对话程序还未启动。" if packaged
                           else "无法运行 Node.js 版本检查；对话程序还未启动。")
        else:
            version = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", result.stdout.strip())
            if result.returncode == 0 and version:
                node_ready = tuple(map(int, version.groups())) >= (22, 19, 0)
                node_reason = (("对话运行环境可用。" if node_ready
                                else "对话运行环境版本过低，无法启动对话程序。") if packaged
                               else (f"Node.js {result.stdout.strip()} 可用。" if node_ready
                                     else "Node.js 版本低于 22.19，无法启动当前 Pi。"))
            else:
                node_reason = ("对话运行环境未就绪，无法确认对话程序可启动。" if packaged
                               else "Node.js 未返回有效版本，无法确认对话程序可启动。")
    tools_ready = extension.is_file() and os.access(extension, os.R_OK)
    # Follow the deployed source graph; checking the old siblings misses nested
    # runtime modules. File readability remains distinct from tool execution.
    if extension.name == "diary_tools.ts":
        tools_ready = tools_ready and tool_sources_readable(extension)
    pi_reason = ("未找到对话程序；这不是密钥保存或鉴权失败。" if packaged
                 else "未找到可执行 Pi；这不是密钥保存或鉴权失败。")
    pi_version: str | None = None
    sdk_version = pi_sdk_version()
    if sdk_version is None:
        pi_repair_action = ("重新安装完整的曜核应用后重试。" if packaged
                            else "恢复完整的 agent_runtime 目录，或重新安装桌面包。")
        pi_fix_command = None
    else:
        pi_repair_action = ("重新安装完整的曜核应用后重试。" if packaged
                            else f"安装 Node.js 22.19 或更高版本，再执行 npm install -g @earendil-works/pi-coding-agent@{sdk_version}；确认 node --version 和 pi --version 可运行后重新打开应用。")
        pi_fix_command = None if packaged else f"npm install -g @earendil-works/pi-coding-agent@{sdk_version}"
    if pi_ready and node_ready:
        # --version exits before Pi loads settings/auth or starts a model session.
        try:
            with TemporaryDirectory(prefix="diary-pi-check-") as isolated_home:
                result = subprocess.run(
                    [str(pi), "--version"], capture_output=True, text=True, timeout=5,
                    check=False, env={"PATH": node_path, "HOME": isolated_home,
                                      "PI_CODING_AGENT_DIR": isolated_home, "PI_OFFLINE": "1"},
                    cwd=isolated_home,
                )
        except (OSError, subprocess.TimeoutExpired):
            pi_ready = False
            pi_reason = ("对话程序无法在本机启动，这不是密钥失败。" if packaged
                         else "无法运行隔离的 Pi 版本检查，请核对临时目录与程序启动权限；这不是密钥失败。")
            pi_repair_action = ("重新打开曜核后再试；若问题仍然存在，请重新安装完整的应用。" if packaged
                                else "确认系统临时目录可写、Pi 可执行，并在相同运行环境中执行 pi --version 后重试。")
            pi_fix_command = None
        else:
            matched_version = re.fullmatch(r"\d+\.\d+\.\d+", result.stdout.strip())
            pi_ready = result.returncode == 0 and matched_version is not None
            if pi_ready:
                pi_version = result.stdout.strip()
            pi_reason = (("对话程序已就绪；实际对话尚未验证。" if pi_ready
                          else "对话程序未能启动；对话尚未开始，不能据此判定密钥失败。") if packaged
                         else (f"Pi {result.stdout.strip()} 可启动；实际对话尚未验证。" if pi_ready
                               else "Pi 未返回有效版本；对话尚未开始，不能据此判定密钥失败。"))
    elif pi_ready:
        pi_reason = ("已找到对话程序；需先修复运行环境才能验证启动。" if packaged
                     else "已找到 Pi；需先修复 Node.js 才能验证启动。")
        pi_ready = False
    if pi_ready:
        if sdk_version is None:
            pi_ready = False
            pi_reason = ("对话程序版本来源缺失，暂时无法启动对话。" if packaged
                         else "无法读取对话程序所需的版本来源，尚不能启动对话。")
            pi_repair_action = ("重新安装完整的曜核应用后重试。" if packaged
                                else "恢复完整的 agent_runtime 目录，或重新安装桌面包。")
            pi_fix_command = None
        else:
            module = sdk_module(pi)
            try:
                package_version = json.loads((module.parent.parent / "package.json").read_text())["version"] if module else None
            except (OSError, ValueError, KeyError):
                package_version = None
            pi_ready = pi_version == package_version == sdk_version
            if not pi_ready:
                pi_reason = ("对话程序版本不匹配，暂时无法启动对话。" if packaged
                             else f"创作会话需要已验证的 Pi SDK {sdk_version}；当前安装版本或 SDK 模块不匹配。")
            elif not tools_ready or not runtime_bundle_readable(extension):
                pi_ready = False
                pi_reason = ("对话所需资源不完整，尚不能启动对话。" if packaged
                             else "创作运行桥、业务工具或随包创作技能缺失，尚不能启动对话。")
                pi_repair_action = "重新安装完整的曜核应用后重试。" if packaged else "恢复完整 agent_runtime 与业务工具目录，或重新安装桌面包。"
                pi_fix_command = None
            else:
                pi_reason = ("对话程序与随包创作资源可用；真实模型和业务工具调用仍由功能入口验证。" if packaged
                             else f"Pi SDK {sdk_version} 与随包创作资源可用；真实模型和业务工具调用仍由功能入口验证。")
    tools_reason = (("业务工具可用；注册与实际调用尚未验证。" if tools_ready
                     else "对话所需业务数据不可用，助手无法读取任务数据。") if packaged
                    else ("业务工具文件可读；注册与 HTTP 回调尚未验证。" if tools_ready
                          else "对话业务工具文件缺失或不可读，助手无法读取任务数据。"))
    tools_repair_action = ("无需处理；工具调用由实际对话验证。" if tools_ready
                           else ("重新安装完整的曜核应用后重试。" if packaged
                                 else "重新安装包含完整业务工具目录的桌面包；开发环境核对 AI_VIDEO_DIARY_PI_EXTENSION 及其相对导入文件和子目录。"))
    return [
        {"id": "pi", "label": "对话程序 Pi", "status": "ready" if pi_ready else "missing",
         "version": pi_version,
         "reason": pi_reason,
         "repair_action": "无需安装；实际对话由功能入口验证。" if pi_ready else pi_repair_action,
         "fix_command": None if pi_ready else pi_fix_command},
        {"id": "pi_node", "label": "对话运行环境 Node.js", "status": "ready" if node_ready else "missing",
         "reason": node_reason,
         "repair_action": "无需处理。" if node_ready else ("重新安装完整的曜核应用后重试。" if packaged
                                                          else "安装 Node.js 22.19 或更高版本，使 Pi 同目录或 PATH 中的 node --version 可运行，再重新打开应用。"),
         "fix_command": None if node_ready else (None if packaged else "node --version")},
        {"id": "pi_tools", "label": "对话业务工具", "status": "ready" if tools_ready else "missing",
         "reason": tools_reason,
         "repair_action": tools_repair_action,
         "fix_command": None},
    ]
