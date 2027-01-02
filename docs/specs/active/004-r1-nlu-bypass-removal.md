# 004-R1b · 剪辑台旧文字命令入口与解析器

**挂起。** 阶段 A 已由 PR #525 合入（2026-12-26，6ce21e3b）。旧补充授权只适用于阶段 A。此卡没有实现或退役授权。

## 已确定的产品边界

- 由[作品主对话](../../../PRD.md#42-对话与操作习惯)承接自然语言。发送和先看效果并存，有预览意图时先看，获准的明确修改可直接做。
- [人工精修](../../product/editing.md#2-人工接管与续剪)继续可用，不要求手调使用模型。保留选区、草稿、版本与撤销。现行需求不要求再造第二套解析或授权。
- 尚须核查旧文字框的独有入口、草稿与消费者，提出承接和回退办法，明确迁移或保留范围后另行获准。不得自行删入口、改数据或恢复旧工单。

## 关联 Issue

- WIL-28（双入口共享同一真实状态）、WIL-25、WIL-29、WIL-36（剪辑链路）、WIL-205（收尾编辑）

## 历史摸底索引

以下是原单的排查起点，开工前核实真实调用方与测试，不能当作当前写入范围。

- **后端解析器与 8 个预览用例**：
  - `apps/api/app/creation/editing/command_compile.py`、`apps/api/app/compound_edits.py`、`apps/api/app/subtitle_style.py`、`apps/api/app/audio_timeline.py`、`apps/api/app/visual_effects.py`、`apps/api/app/graphic_overlays.py`、`apps/api/app/narration.py`、`apps/api/app/avatar_lipsync.py`
  - `apps/api/app/creation/editing/command_preview_use_case.py`、`compound_use_case.py`、`compound.py`、`subtitle_use_case.py`、`metadata_use_case.py`、`audio_edit_use_case.py`、`narration_preview_use_case.py`、`person_preview_use_case.py`（及 `apps/api/app/main.py` 第 93 行 `compile_compound_edit` 导出）
- **前端关联入口**：
  - `apps/web/src/components/CreationTaskWorkspace.tsx`、`apps/web/src/components/creation-task/EditPreviewCard.tsx`、`apps/web/src/components/resource-library/ResourceAudioAdoption.tsx`、`apps/web/src/lib/api/creation-tasks.ts`
- **阶段 B 对应退役/更新测试清单**：
  - `apps/api/tests/test_montage_pipeline.py`、`test_audio_timeline.py`、`test_subtitle_style.py`、`test_graphic_overlays.py`、`test_compound_selection.py`、`test_creation_audio_mix.py`、`test_pi_instruction_closure.py`、`test_creation_task_script_grounding.py`、`apps/web/src/components/__tests__/CreationTaskWorkspace.test.tsx`、`apps/web/src/components/__tests__/CreationTaskWorkspaceSaveFeedback.test.tsx`

## 明确不做什么

- 不删参数/权限/版本/幂等/费用校验：EditCompiler 类型化操作、`model_budget.py` 账本、任务授权、版本 CAS 全部保留。
- 不误删 `apps/api/app/voice.py`、`apps/web/src/lib/api/materials.ts`、`tests/test_material_voice_notes.py`、`tests/test_setup_preflight.py` 中用于本机 Whisper 语音转写的 `local_only` 参数。
- 不碰 `topics.py` / `subtitle_tracks.py` / `semantic_trim.py` 的模型调用（001-R2 已收口）。
- 不新增任何中文句式、关键词或正则意图匹配；不修改 `AGENTS.md`。
- 未经主理人拍板不合并 `main`、不主动推送远端。
