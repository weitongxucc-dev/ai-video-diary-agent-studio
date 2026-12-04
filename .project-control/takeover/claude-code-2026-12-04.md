# 曜核项目交接给 Claude Code

更新时间：2026-12-04（Asia/Singapore）

这是一份临时施工交接。长期产品、领域、架构和设计规则仍以 [`docs/README.md`](../../docs/README.md) 路由的权威文档为准。接手前先读 [`AGENTS.md`](../../AGENTS.md)、[`active-contract.md`](../active-contract.md) 和 GitHub Issue #288、#289、#290。

## 1. 当前仓库与 Git 状态

主工作区：

`/Volumes/Dujiangyan-VM/AI视频日记/repositories/main`

当前提交：`a4428f0b`

以下引用均指向同一提交：

- 本地 `main`
- 远程 `origin/main`
- 本地 `codex/integration-20261202`
- 远程 `origin/codex/integration-20261202`

当前工作区只保留两个用户已有未跟踪文件，必须保留，不能删除、覆盖或纳入本次提交：

- `apps/desktop/ai-video-diary-studio-0.11.0-test.4.tgz`
- `scripts/validate_transition_resource_adoption.py`

本轮没有待提交的源码改动。不要使用 `reset`、`restore`、`checkout` 覆盖用户文件，也不要直接清理其他工作树。

## 2. 已完成并已推送的主要工作

### #133 多轨监听和播放电平表

已合入 `e264fca2`。

改动范围：

- `apps/web/src/components/AudioTimelineEditor.tsx`
- `apps/web/src/components/VideoEditor.module.css`
- `apps/web/src/components/__tests__/AudioTimelineEditor.test.tsx`

实现了当前播放 `WorkspaceAudio` 的真实 `AnalyserNode` RMS 电平表、`role="meter"` 读数和音量表不可用回退。没有改 API、设备调度或媒体事实源。

已验证：

```bash
corepack pnpm --dir apps/web exec vitest run src/components/__tests__/AudioTimelineEditor.test.tsx
corepack pnpm --dir apps/web exec tsc --noEmit
git diff --check
```

结果为 17 项测试通过、TypeScript 通过、diff 检查通过。没有真实 Electron 页面和真实音频源回读证据，因此不能把 #133 写成真实桌面验收完成。

### #132 时间线源区间与 Insert/Overwrite

主要提交：`c790572f`、`192a756e`。

已经有源区间、播放头、插入和覆盖的代码切片。后续仍需和 #288 的同一作品三次局部修改一起做真实作品验收，不能只看组件测试。

### #287 / #290 资产与模板生产化

- `7d407d22` 保留转场生产回归证据。
- `65e9068a` 允许已封存 `openfilm-html-v1` 模板进入 CPU 成片，并保留来源摘要、renderer 身份和跨任务复用约束。

这些提交已经推送，但真实作品总验收仍要回到 #288，不能因为单个资源或模板成片通过就关闭总验收。

### 最终包验收脚本与模式配置

`bdd67e60` 包含两类变更：

- `apps/api/app/main.py` 从 `MATERIAL_EXECUTION_MODE` 和 `CREATION_EXECUTION_MODE` 读取运行模式，默认仍为 `legacy`，只允许 `legacy` 或 `scheduled`。
- `scripts/qa/final-media-acceptance.mjs` 增加分页读取素材、正式 rebind/intake、可选 profile/identity 拷贝、同路径拷贝保护、scheduled 素材检查点等待和运行参数。

脚本支持的关键环境变量：

- `FINAL_MEDIA_PACKAGE`
- `FINAL_MEDIA_QA_ROOT`
- `FINAL_MEDIA_DATABASE`
- `FINAL_MEDIA_PROFILE`
- `FINAL_MEDIA_MEMBER_TOKEN`
- `FINAL_MEDIA_INBOX_PATH`
- `FINAL_MEDIA_REBIND`
- `FINAL_MEDIA_COPY_PROFILE`
- `FINAL_MEDIA_COPY_IDENTITY`
- `FINAL_MEDIA_CONFIRM_COPY`
- `FINAL_MEDIA_MATERIAL_EXECUTION_MODE`
- `FINAL_MEDIA_WAIT_FOR_PROBE`

## 3. #288 当前真实状态

Issue：[#288 P0：PRD 真实作品连续创作总验收与能力差距门](https://github.com/weitongxucc-dev/ai-video-diary-agent-studio/issues/288)

关闭条件要求同一真实作品同时具备真实桌面、真实媒体、真实 Provider、持久化回读和 OpenFilm 事件证据。当前没有达到关闭条件。

### 已确认的事实

当前源码已构建过 arm64 dir 包：

`/Volumes/Dujiangyan-VM/AI视频日记/repositories/main/apps/desktop/dist/mac-arm64/Yaohe Studio.app`

当时 build identity：

`ac1f74fa96861fdd28ac0f8874ca7797fb52c0d6d0eb457a84c40b6138a9f267`

该包未签名，因为本机没有 Developer ID。它只能作为本机 dir 包验证材料，不能作为签名和公证结论。

在 `legacy` 模式下，当前包可以完成设备准备并写出同代 `device-resource-profile.json`，但素材媒体提交返回：

`截取素材的原哈希或探测检查点已失效。`

原因是旧素材接收模式能显示 `analysis_status=ready`，却没有生成 bound media execution 要求的 `material_analysis_checkpoints` 中的正式 `probe-meta` 检查点。

已增加 `MATERIAL_EXECUTION_MODE=scheduled` 入口，目的是让素材哈希和 ffprobe 走同一台设备的正式调度队列。第一次 scheduled 启动没有提供同代 profile，API 因 `Device resource profile unavailable` 没有完成启动。这是验收顺序问题，不能把它写成产品媒体失败。

### 目前缺失的真实证据

- 同代包、同一 userData、同一 SQLite、同一 profile/receipt 链路下的正式媒体 JobRun
- MP4 文件、SHA-256 和 ffprobe 轨道/时长/帧数回读
- Electron 播放器读取最终 MP4
- 冷重开后同一作品、作业、时间线版本和产物回读
- 同一作品中的真实 Provider 回合与三次局部修改
- #288 完整的撤销、失败、停止、恢复和 OpenFilm 事件证据

## 4. Claude Code 的下一步执行顺序

### 第一步：重建同代包

不要使用 `apps/desktop/ai-video-diary-studio-0.11.0-test.4.tgz`。它是旧 artifact，schema/API 代次落后。

从当前 `a4428f0b` 重新构建，优先处理 PyInstaller shebang 指向旧 checkout 的问题。当前可用的构建替代命令是：

```bash
corepack pnpm --dir apps/desktop build:web
uv run --project apps/api python -m PyInstaller apps/api/pyinstaller.spec \
  --distpath apps/desktop/dist \
  --workpath apps/desktop/build-api \
  --clean --noconfirm
corepack pnpm --dir apps/desktop build:programmatic
corepack pnpm --dir apps/desktop generate:build-identity
corepack pnpm --dir apps/desktop exec electron-builder --mac dir --arm64 --publish never
```

确认包内 build identity、API、Web 和 Electron 入口来自同一次构建。

### 第二步：生成同代 profile

先用同一个新包和全新 userData 以 `legacy` 模式完成一次设备 preparation/finalize，得到同一 build identity 的 profile。保存：

- `device-resource-profile.json`
- `resource-profile-evidence/`
- `device-identity.generated.json`
- preparation plan、receipt 和 request id

不要手工修改 profile 的 build identity、backend、预算或 receipt。profile、包、userData 和数据库必须保持同代关系。

### 第三步：用 scheduled 素材链路重跑最终验收

scheduled 重跑必须满足：

1. 使用同一个包、同一个 userData、同一个数据库和同一个 profile。
2. 数据库中的 `device_permit.lock_key` 必须是机器级锁路径的 SHA-256。
3. 机器级账本必须临时指向该隔离数据库且状态为 `free`。
4. 测试结束后一定恢复原账本文件。
5. scheduled 模式下不要对新 fixture 调用 `copy-complete`，让正式素材调度从 observing/waiting 进入 hash/probe。
6. 等待以下数据库事实同时出现，再提交 media job：
   - `material_ingestion_files.provisional_revision`
   - `material_ingestion_files.attempted_digest`
   - `material_analysis_checkpoints` 中对应素材的 `probe-meta:v1` 或 `probe-meta:v2`

建议先用脚本做语法检查：

```bash
node --check scripts/qa/final-media-acceptance.mjs
git diff --check
```

运行成功后必须读取 `final-acceptance.json`，再用 `ffprobe` 读取产物。脚本退出成功不等于 MP4 和播放器验收完成。

### 第四步：补真实媒体证据

至少记录：

- package path 和 build identity
- userData、数据库、profile、preparation request/plan/receipt
- material asset id、source revision、analysis/probe checkpoint
- creation request、source task、timeline version
- media request、JobRun、output path、MP4 SHA-256
- ffprobe 的视频/音频编码、时长、帧率、帧数和音频采样率
- Electron 播放器可见回读和冷重开回读

任何 403、409、waiting、unknown 都要保留原始回执和修复动作，不能复制旧数据库记录或手工改状态来制造成功。

### 第五步：回到 #288 总验收

真实媒体链路稳定后，再在同一作品里完成：

1. 一句普通自然语言目标。
2. Agent 读取素材、资料、声音和模板证据。
3. 生成可播放粗剪。
4. 三次局部修改，至少覆盖镜头、字幕/音量、图文/效果中的两类。
5. 每次修改回读 TimelineVersion、受影响作业和产物。
6. 停止、失败、未知和恢复沿原 request 回读。
7. 冷重开后恢复同一作品、对话事件、选区、播放位置和最新版本。
8. 至少一个真实 Provider、一个真实媒体作业和三个代表资产形成同一作品证据。

未达到这些条件前不要关闭 #288，也不要把 Issue 更新成“完成”。

## 5. 运行与安全边界

- 当前主线已经推送到 GitHub，不需要重新强推历史。
- 不要把临时 QA 数据库、`/tmp` 证据、安装包或用户素材提交到仓库。
- 不要修改真实用户数据库和机器默认 `device-permit.lock.state`。隔离验收必须备份并在 `finally` 中恢复。
- 不要把旧安装包的 schema 失败归因到当前源码。
- 不要把模型替身、静态测试、素材目录状态、旧回放或 profile 准入通过当作真实媒体完成。
- 当前环境曾缺少 pytest。若环境仍缺少，报告“未运行”，不要报告“通过”。
- 当前无活动执行线程。若要并行，先按 `AGENTS.md` 和活动合同登记互斥写入范围，并要求每个线程回报 changed files、commit、测试、持久化证据、真实运行证据、阻塞和下一步。

## 6. 交接完成标准

Claude Code 的第一轮回报必须包含：

- 当前 HEAD、分支和工作树状态
- 是否重建同代包及 build identity
- profile、userData、数据库和 receipt 是否同代
- scheduled 素材 probe checkpoint 是否生成
- media JobRun、MP4、ffprobe 和播放器状态
- 首个阻塞及原始证据
- changed files、commit 和测试结果
- 下一轮只安排仍缺的真实证据，不重复已经通过的源码测试

