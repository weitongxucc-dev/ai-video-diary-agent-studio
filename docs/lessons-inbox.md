# 经验停车区（lessons inbox）

> 使用说明（3 行）：
> 1. 干活中途遇到踩坑、隐性约束或改进点，先随手追加一条到下方，不要立刻改规则或 `AGENTS.md`。
> 2. 每条写清：日期 / 场景 / 现象 / 建议；合回 `main` 后由文档园艺者统一蒸馏。
> 3. 优先沉淀为脚本或 Lint 检查，其次才是一条短规则；不确定的条目保留到有人复核。

## 待蒸馏

- **2026-12-25 / 第 1 波收口（PR #522/#523）— 主干 CI 历史欠账**：主干后端 CI 存在两层预存红叉：① 轻量门禁项：`ruff==0.15.7` 11 处报错（`telemetry.py`、`result_projection.py`、`main.py:3931` 及 2 个测试文件）、`apps/api/tests/installed-pi-sdk.mjs` 裸调 `python3` 导致 `Backend (1/4)` 缺 `pydantic` 阻断，以及 8 个脚本生成 `receipt-status` 基线失败；② 重型基线项：`Backend (3/4)/(4/4)` 20 分钟超时，且 `test_2_0_prompt_context.py`、`test_host_resource_probes.py`、`test_source_task_render.py`、`test_twenty_two_cut_delivery.py`、`test_creation_task_script_grounding.py` 等存在多组预存失败。建议先用一张轻量快单清掉①类门禁噪音，②类重型超时与原生 macOS 失败单列专项治理，避免持续干扰后续 PR 与分支保护。
- **2026-12-25 / 第 1 波 `001-r2` 收口 — 预算预占与防呆交互升级**：`apps/api/agent_runtime/session.mjs` 会话层按模型完整 `context_window` 全量预占，导致 `openrouter/openai-gpt-6.3-astra` 与 `anthropic/claude-opus-4-6` 在标准费率下越过默认 $5（5M micros）上限；同时产品侧需要“默认 $5 软刹车暂停 → 卡片一键追加额度继续”的防呆交互。建议先按 `docs/templates/prd-lite.md` 定界，再单立预算预占与交互升级施工单。
- **2026-12-25 / 第 1 波收口（`001-r2` / `002-r3` / `003-y3`）— 真机与安装包实测欠账**：第 1 波 3 张施工单目前以单测与离线模拟收口，尚未完成真实厂商凭据端到端调用、无开发环境机器上的完整 PyInstaller/桌面安装包实测、真机成片播放导出与 Windows 目标走查。建议在第 2 波关键链路收敛后、发版前安排专项真机与安装包验收，严禁以单测替代端到端验收。
