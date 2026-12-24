# 写死代码自检报告

- 审查对象：`/Volumes/Dujiangyan-VM/AI视频日记/repositories/main`（main@d8812c63，2026-12-23；`git log` 核实）
- 审查方式：只读静态审查。未修改任何代码、配置或已有文档，未运行应用/测试/服务，未提交 git。唯一新增文件为本报告。
- 说明：本报告里的"会出错的输入"除特别注明"实证"外，均为按代码正则/分支逻辑推演出的输入（**推断**），没有在运行环境里实际发送。
- 工作树原状：审查时已有 7 份他人未提交的文档改动（AGENTS.md、DESIGN.md、docs/README.md、docs/development-workflow.md、docs/domain-model.md、docs/product-requirements.md、docs/system-architecture.md），本次未触碰。

## 0. 先给非技术同学看的总结

这个项目对"用户说人话去剪视频"这件事，表面上接了大模型，实际上大部分常见操作是**靠后台写死的几十到上百条中文句式、关键词和白名单在硬认**：用户换一种说法、换一种标点、换个乐器名、换个数字，就认不出、提示"无法解析"或者干脆拒绝；有些识别规则还把文档里的示例句直接当成了正式规则。最严重的几处发生在用户按"发送"之后、模型还没开始工作之前，所以不是边缘功能，而是主路径。

第二类问题是"写死的默认值和清单"：默认用什么模型、多少钱、去哪个网站拿选题、文件放哪、手机/电脑上预填的模型服务地址，都写死在代码里；其中有的能被环境变量覆盖（算合理默认），有的（如选题雷达的笔记格式）换一份笔记就完全读不出来。第三类是"看起来能发布、其实没验证"：抖音发布在能力表里标了"未验证"，但发布入口只看另一个开关，照样让用户走到确认和提交页面，成功与否靠页面里是否出现"发布成功"四个字来判断。

同时也有做得对的地方：质量检查不会假通过、没有进度就明确说不知道、按钮命令用精确匹配是合理的。这些在第 4 节列出，不建议改。总的来说，最大的风险不是零星几处常量，而是**同一根因（用正则/关键词模拟语言理解）已经扩散到十几个文件，并且在 AGENTS.md 明确禁止的情况下，仍在 2026-12-22 一天内通过多个提交继续扩张**。这不是改一条正则能解决的，需要一次方向性取舍（见第 6 节）。

## 1. 危害排序总表

| 排序 | 发现 | 级别 | 正式路径是否走到 | 证据 |
|---|---|---|---|---|
| 1 | 编辑指令用中文句式/关键词/白名单正则识别，模型前先行拦截（跨 15+ 文件） | P0 | 是 | 实证（代码+调用链）+ git 历史 |
| 2 | 完成回读校验再用正则重放原始指令，且把"钢琴"当专属规则，成功保存可被误判 | P0 | 是 | 实证（代码） |
| 3 | "只讨论/停止/继续/记忆写入/条数主题"等用中文正则判定，误拒合法请求或误停任务 | P1 | 是 | 实证（代码），输入为推断 |
| 4 | 关键词命中即切换功能路径 / 只接受示例句与固定档位 | P1 | 是 | 实证（代码），输入为推断 |
| 5 | 未验证的抖音发布选择器与"发布成功"文本被正式入口放行 | P1 | 是 | 实证（代码），触发为推断 |
| 6 | 模型名、价格、默认地址、默认路径、默认选题来源写死 | P1 | 是（作为默认值） | 实证（代码） |
| 7 | Hermes 雷达只认特定 Obsidian 格式（例子当规则）+ 个人桌面默认路径 | P1 | 是（配置该路径时） | 实证（代码），运行效果为推断 |
| 8 | 模板选题/模板口播稿假数据生成器仍在代码里，且无模型配置时脚本生成器会回退到模板 | P2 | 当前正式路由不可达（推断） | 实证（代码+接线路由），可达性为推断 |
| 9 | 助手能力清单写死且三处不一致（6 / 4 / 实际 8 个技能） | P2 | 是 | 实证（代码+目录） |
| 10 | 用异常中文文本决定 HTTP 状态码/分支 | P2 | 是（异常路径） | 实证（代码） |
| 11 | 业务选项/固定数值/口癖清理等小范围写死 | P2 | 是 | 实证（代码） |

---

## 2. 发现详情

### 发现 1（P0）：编辑指令靠中文句式、关键词、白名单正则硬认，且在模型前拦截

**文件与行号（核心，按严重度）**

1. `apps/api/app/assistant/local_edit.py`
   - 第 69 行 `resolve_local_edit(...)`；第 90 行 `bind_command(message, ...)`；第 98 行 `_compile_local_edit(...)`；第 99–100 行 `if not edit and needs_edit_details(message): raise invalid_edit('local_edit_not_resolved')`；第 107 行 `replacement = SUBTITLE_REPLACEMENT.fullmatch(message)`；第 112–115 行 `replacement['target'] not in ('刚才那句', '这句')`、`limits in ('', '其他不变')`；第 164 行 `if narration or match['target'] != '音乐': return None`。
   - 片段（第 98–100 行）：
     ```python
     edit = _compile_local_edit(message, context['stage'], montage, version, current_tracks)
     if not edit and needs_edit_details(message):
         raise invalid_edit('local_edit_not_resolved')
     ```
2. `apps/api/app/assistant/subtitle_completion.py` 第 12–19 行 `SUBTITLE_REPLACEMENT`（必含 `字幕`、`改为|改成|换成|改回`、中文引号/英文引号包住的字面文本）；第 42–64 行 `matches_saved_scope` 逐条白名单 `只改(?:这条|这句)?字幕的?文字`、`其他不变`、`不要?(?:重新)?(?:制作|预览|发布|出片|读取...)`、`保留` 后的 `顶部位置/底部位置/X秒时段/N个镜头/原声`。
3. `apps/api/app/creation/editing/bound_commands.py` 第 20 行 `BOUND_FORMS = {...}` 大表；第 37 行 `_INCOMPLETE`；第 53–55 行 `_PATTERNS`；第 130 行 `bind_command`（`pattern.fullmatch(text)`）；第 77 行 `{'中文': 'zh-CN', '英文': 'en-US'}`；第 115 行 `'中心' if fields['position'] == '中部' else 'bottom'`。
4. `apps/api/app/creation/editing/timeline_bindings.py` 第 253 行起 `_TIMELINE_BINDINGS`（删除/复制/按住/移到/插入/覆盖/变速/联动删除成片区间等中文正则表）；第 276 行 `TIMELINE_FORMS`。
5. `apps/api/app/creation/editing/fixed_command.py` 第 9 行 `compile_fixed_command`；`fixed_audio.py` 第 10 行 `_ROLES = {'背景音乐':'music','音乐':'music','配音':'narration','旁白':'narration',...}`、第 15–22 行 `_TOGGLE`/`_ABSOLUTE_GAIN`/`_TOGGLE_AFTER_TRACK`/`_TOGGLE_BEFORE_TRACK`；`fixed_shot.py` 第 100 行 `_FORMS`（8 条中文句式正则）、第 115 行循环 fullmatch。
6. `apps/api/app/creation/editing/command_compile.py` 第 45 行 `indexed_reorder_command`；第 107 行 `canvas_request`（`{'改横版':'16:9','改成竖版':'9:16','改成方形':'1:1'}` 以及 `command.endswith('，别裁掉人物') or command.endswith('，保留完整画面')`）；`display_request`（`{'关闭字幕','不显示字幕','只显示中文字幕','只显示英文字幕','显示中英双语字幕'}`）；`transition_request`（叠化正则 + `{'取消叠化','改为硬切'}`）；`clip_request`（倍速/删除/复制/插入/分割正则 + `{'从这里分割镜头','在播放位置分割镜头','从这里切开','分割当前镜头'}`）。
7. `apps/api/app/creation/editing/command_preview_use_case.py` 第 167–235 行一长串顺序 `if` + `re.fullmatch(...)`（第 175 行"把当前选中的第 N 个镜头改为完整显示。保持镜头顺序、时长、配音和字幕不变，生成修改提案"、第 177 行露脸占比六档 `(0|20|40|60|80|100)`、第 180 行对齐字幕、第 183 行提取/保留原声、第 185 行剪掉停顿、第 212 行叠化秒数、第 213 行取消叠化）；第 154–157 行调 `edit_scope.clip_tail_blocker(command)`。
8. `apps/api/app/compound_edits.py`：`compile_compound_edit`（constraints 集合、`audio_subject`/`subtitle_subject`、中文复合子句解析、`音乐|配音|原声|音效` 角色表、`镜头N`、`compile_visual_command`、`compile_audio_command`）；`compile_compound_selection`（`'恢复全部修改','全部恢复','保留全部修改'`、`只保留/取消/去掉/恢复 画面|声音|音频|字幕|第N项`）。
9. `apps/api/app/audio_timeline.py` 第 277–337 行 `compile_audio_command`：第 285 行 `re.split(r"[，,；;]|(?:同时|顺便|然后|并且|以及|和)", ...)`；第 292–293 行 `named_roles=re.findall(r"音乐|配音|原声|音效", ...)`；第 298–304 行集合 `{"解锁","锁定","取消静音","恢复声音","静音"}`、`{"说话时压低","说话时压低音乐","有人说话时压低音乐"}`、`{"取消自动压低","关闭自动压低"}`、`{"复制","删除","分割","在播放位置分割"}`；第 320 行降噪 `{"轻降噪","轻微降噪","降噪","降噪一下","关闭降噪","取消降噪"}`（`6 if "轻" in text else 12`）；第 323 行响度 `-16`；第 334–335 行程度词 `{"减半","降低一半","降到一半","一半","小一点","低一点","轻一点","大一点","高一点"}` → `-6.0206 / 3 / -3`。
10. `apps/api/app/visual_effects.py` 第 231 行 `relative={...}`、第 252 行 `relative_color={...}`；第 260 行 `beauty_strength=.2 if "轻" in text else .35`；第 305 行 `re.search(r"美颜|磨皮", part)`；第 311–325 行 `_CROP_*` 中文裁剪正则表（`_CROP_KEYWORDS/_CROP_MODE/_CROP_AXIS/_CROP_MOVE/_CROP_FOREIGN/_CROP_SAFE_CLAUSES/_CROP_CLARIFY`）。
11. `apps/api/app/subtitle_style.py` 第 52 行 `re.sub(r"^(?:请|帮我)(?=把?字幕|去掉字幕)", "", text)`；第 54–55 行 `{"英文放在中文下面":..., "英文放在中文上面":..., "去掉字幕背景":0, "去掉字幕描边":0}`；第 59 行 `(字号|描边宽度|背景透明度|背景不透明度)` 正则；第 73 行颜色名表 `{"白色":"#FFFFFF","黑色":"#000000","黄色":"#FFD54F","红色":"#FF4040","蓝色":"#3388FF","绿色":"#33CC66"}`。
12. `apps/api/app/graphic_overlays.py` 第 198 行 `_compile_title_entry`（标题入场提前/推迟半秒/帧、改到第 N 帧）；第 246 行 `compile_overlay_command`（`前N秒加标题/图片`、`标题/图片/箭头N 删除|移到...|字号改为...`、第 311 行 `加箭头“名”，指向X0.46/Y0.35，标注放右上角，显示0到3秒` 模板），第 314–315 行错误提示直接把示例句写给用户。
13. `apps/api/app/narration.py` 第 888–920 行 `compile_narration_command`：第 900 行 `重新配音|重新读(?:一遍)?|重读(?:一遍)?`；第 903–905 行 `N倍速`；第 911–914 行 `慢(?:一点|一些|些)` → 0.9、`快(?:一点|一些|些)` → 1.1；第 916 行错误提示原话："请使用“这句重新配音”“这句读慢一点”“这句读快一点”或“这句以0.7倍速重新配音”"。
14. `apps/api/app/avatar_lipsync.py` 第 35–45 行：`re.split(r"[,，;；。.!！]|同时|并且|然后|\band\b|\bthen\b", ...)`；第 39 行白名单 `其他(?:都)?(?:不要动|不变)|(?:保留|保持)...`；第 43 行 `重新生成|重新对齐|再对齐...口型|regenerate lip sync`；第 45 行 `换成|改成|替换为...人物出镜`。
15. `apps/api/app/creation/editing/subtitle_use_case.py` 第 611、628、660、671 行：字幕整体前移/后移秒数、时间设为 X 到 Y 秒、`全文把“A”替换成“B”`、`在第N字后...拆分/与下一条合并/删除` 四条中文 fullmatch。
16. `apps/api/app/creation/editing/metadata_use_case.py` 第 1153 行 `re.search('替换|改用|replace|换(?:成|为|一下|...)', ...)`；第 1343–1350 行封面标题/秒数/序号正则与 `ordinal_map = {'一':1,...,'十':10}`。
17. `apps/api/app/creation/editing/person_preview_use_case.py` 第 49 行 `re.fullmatch('(?:表情|expression).*(?:自然|开心|微笑|natural|happy|smile)', ...)`。
18. `apps/api/app/media/picture_preview.py` 第 145 行、`apps/api/app/creation/editing/audio_edit_use_case.py` 第 62/271/295 行、`apps/api/app/creation/editing/control_use_case.py` 第 97 行：同一类"只有完整命中固定句才认"的重复判断。
19. `apps/api/app/assistant/home_plan_turn_use_case.py` 第 150 行 `re.search(r"只(?:先)?保存|仅保存|不(?:要|用)(?:准备|规划|出)(?:方案|计划)", message)`；`apps/api/app/assistant/final_output_review.py` 第 24 行。

**谁在调用、正式运行时是否会走到（实证：读代码确认调用链）**

- `apps/api/app/assistant/task_turn_use_case.py` 第 632–635 行：每次用户在当前作品对话里发消息，只要 `previous_context is None and current_version is not None`，就先调用 `resolve_local_edit(message, ...)`。这是**正式主路径、在调用模型之前**。
- 第 644–645 行：前端在模型连接不可用时会带 `local_only=true` 发请求；若本地正则没认出来，直接返回 422 `local_edit_not_resolved`（前端 `apps/web/src/lib/api/creation-transport.ts` 对该错误码有专门中文提示）。
- 前端 `apps/web/src/components/CreationTaskWorkspace.tsx` 第 1380–1385 行：`localAssistantEditAvailable = modelAccess.connectionUnavailable && (activeView === "montage" || "review" || "subtitle_cover") && ...`；第 1478/2517/2557 行用它开启本地编辑并给请求加 `local_only: true`。也就是说"模型不可用"这一正式场景被整体导向这套正则。
- `apps/api/app/creation/editing/command_preview_use_case.py` 的 `preview` 是 `/api/creation-tasks/{id}/edit-preview` 的实现（`main.py` 注册）；`command_preview_use_case.py:156` 还会调 `edit_scope.clip_tail_blocker`（`edit_scope.py:37`）在模型前整单拦截；`task_turn_use_case.py:682` 同样调 `clip_tail_blocker`。
- `graphic_overlays.compile_overlay_command` 由 `command_preview_use_case.py:122,162` 调用；`audio_timeline.compile_audio_command` 由 `command_preview_use_case.py`（selected_ref 为 audio）/`compound_edits.py` 调用；`narration.compile_narration_command` 是配音交付指令的解析；`avatar_lipsync`、`subtitle_use_case`、`metadata_use_case`、`person_preview_use_case` 都在对应的 `/edit-preview` 分支上。
- **结论：会走到，而且是用户最常用的"在作品里对助手说一句话改视频"入口。**

**会出错的具体输入（推断，按正则推演）**

- 在 `local_edit.py` 的本地编辑路径里说："把钢琴的音量调小 3 分贝"——能过（`parse_gain_change` 专门认 `钢琴`）；但说"把小提琴的音量调小 3 分贝"或"把弦乐调小 3dB"——`parse_gain_change` 的 `(?P<target>钢琴(?:音乐)?|音乐|配音|旁白)` 不命中，返回 `None`；若此时 `local_only=true`，直接 422 `local_edit_not_resolved`。
- 字幕修改："改一下第 2 句字幕，写成：大家好"——`SUBTITLE_REPLACEMENT` 要求必须有引号（`“[^”]+”|「[^」]+」|"[^"]+"`）且必须有 `改为|改成|换成|改回`，因此整句不匹配；`matches_saved_scope` 也不认"改成：大家好"。
- 字幕改名后附带说明："把第 2 句字幕改成“大家好”，然后重新导出"——`matches_saved_scope` 只放行"不要重新制作/预览/发布/出片/读取..."，遇到"重新导出"不在白名单，直接判不匹配返回 `None`，进入"无法解析"。
- 音频："把音乐音量调小一点"——`audio_timeline` 只认 `db/分贝` 数值；`parse_gain_change` 也要求"数字+分贝/dB"，不认"一点"；结果是"无法解析"。
- 剪映/成片："把第 3 个镜头与第 4 个镜头交换位置"——`timeline_bindings._TIMELINE_BINDINGS` 只覆盖固定写法（如"用第N个镜头的已采用的素材片段替换第M个镜头""按住/移到..."）；是否命中取决于具体句式（推断，需逐条比对 286 行正则表）。
- 封面：`metadata_use_case.py:1343` 只认 `标题(?:写|改成|改为|为)?...`；用户说"封面打上‘三分钟看懂’"——不命中，返回 `cover_title_missing`，提示"输入‘标题写……’"。
- 配音：`narration.py:911-916` 只认"慢一点/快一点/慢一些/快些/稍慢"等有限几种；"读得缓慢一些""语速降到 0.85 倍"——"0.85倍"能过倍数分支，但"缓慢一些"不命中任何分支，抛错"配音要求尚不支持或含有歧义"。
- 裁剪：`visual_effects.py:325` 的 `_CROP_CLARIFY` 提示只教"填满画面""完整显示"等固定说法；"把画面中心放大并裁掉两边留边"——`_CROP_MODE`/`_CROP_AXIS` 不命中则报缺参数。
- 露脸占比：`command_preview_use_case.py:177` 只接受 0/20/40/60/80/100 六档，用户说"露脸比例改成 30%""把露脸镜头占一半"直接不匹配。

**证据类型**

- 以上"会不会走到"、"有没有这条规则"、"正则长什么样"均为本次直接读代码与目录的**实证**。
- "输入会失败"是按正则和 `if` 分支逐条对照得出的**推断**，未在运行环境实际请求。
- git 历史（`git log` 实证）：相关解析文件近期提交极其密集，仅 2026-12-22 当天新增/改动就有 `f0f232ab` 12:22、`fcd67dee` 12:37、`57a27cd1` 12:59、`d5876802` 14:06、`0db8972b` 14:10、`0cbe3141` 14:21、`84321646` 15:39、`4b6b2106` 15:42、`9950a3b8` 16:07（"Bind 18 remaining exact actions..."）、`75b5237f` 16:15（"Protect linked edit scope, reject incomplete instructions locally"），2026-12-23 又有 `54ca9355`、`dcc933af`、`8b3f75e4`、`aa29851e`。更早的 `e09f4520`(2026-09-30 裁剪)、`2b0e618d`/`d95afeda`(2026-09-20 复合编辑/音频)、`9e41344f`(2026-09-13 视觉)、`3f3c1934`(2026-11-17 `钢琴`) 显示这是**持续追加清单**，不是一次性历史包袱。

**与项目规则的直接冲突（实证）**

- `AGENTS.md`（工作树未提交版本，本次只读）第 85 行："严禁通过不断堆叠自然语言白名单、关键词和正则表达式来模拟通用语言理解能力。"
- 第 106 行："禁止在 `local_edit.py`、`subtitle_completion.py` 新增中文正则补丁，也不得将此类意图匹配逻辑移到其他模块。"
- 现实是这两个文件都在 2026-12-22 有新增提交，且同类逻辑已扩散到 `creation/editing/`、`compound_edits.py`、`audio_timeline.py`、`visual_effects.py`、`subtitle_style.py`、`graphic_overlays.py`、`narration.py`、`avatar_lipsync.py` 等模块。

**根因**

把"模型负责理解、程序负责验证"写进了规范，但编辑链路的"省钱/离线也能改/别让模型乱动"需求，被实现成了"用正则完整枚举中文说法"。每发现一个没覆盖的说法，就再加一条正则/白名单/分支补丁，导致清单越堆越长、与规范越走越远，且任何单点修补都会继续制造下一个缺口。

**正确做法（方向性）**

1. 明确取舍：如果坚持 AGENTS.md 的原则，就应**停止新增句式正则**，把"自然语言 -> 结构化编辑操作"交给模型（工具调用/结构化输出），程序只负责校验操作类型、范围、权限、版本与回读（已有的 `CreationTaskExactEditRequest`、`EXACT_EDIT_POLICY`、edit journal 机制可以原样复用）。
2. `local_only`（无模型）模式必须产品上二选一：要么下线/改成"仅按钮操作 + 少量明确菜单"，并诚实告知用户"无模型时只能使用按钮"；要么保留并明确它是降级功能，但不能再扩写清单。
3. 正则仅保留**协议级、格式校验级**用途（数字、引号、ISO 时间、版本号），不再承担"识别用户意图"的职责。
4. 错误提示不要教示例句（如 `narration.py:916`、`graphic_overlays.py:314`、`metadata_use_case.py:1346`），改为指出缺哪个参数/让模型补问。

**影响范围与修复风险**

- 影响：所有在作品页用文字下"改画面/改字幕/改音频/改封面/改配音/改口型/裁剪/转场/复合编辑"的用户；无模型连接场景是重灾区。
- 修复风险高：这些正则与回读校验、审计日志、重复提交防护、测试用例深度耦联，贸然删改会造成编辑接口大面积回归。建议先选定 1 条主路径（例如"字幕改字"或"音量"）做模型结构化方案试点与对照测试，再按功能分批迁移，避免用新清单替换旧清单。

---

### 发现 2（P0）：完成回读校验也用正则重放原始指令，并把"钢琴"当专属规则

**文件、行号、代码片段**

- `apps/api/app/assistant/local_edit_completion.py`
  - 第 30–58 行 `parse_gain_change(message)`：第 36 行 `(?P<target>钢琴(?:音乐)?|音乐|配音|旁白)`；第 48–50 行白名单 `{'直接保存到当前草稿','保存到草稿','不生成预览','不重新出片','原声保持不变','原声不变','保持原声不变','其他不变','保存修改'}`；第 52 行 `re.fullmatch(rf'(?:保存(?:修改)?后)?(?:请)?告诉我(?:调整|修改)前后的(?:{subject})?音量', clause)`。
  - 第 72 行再次 `parse_gain_change(row['user_message'])` 来"证明"保存成功；第 123–125 行：
    ```python
    piano = '钢琴' in change['target']
    def is_piano(clip):
        return '钢琴' in clip['name'] or 'piano' in clip['name'].casefold()
    ```
    第 130–132 行据此校验：如果用户说的是"钢琴"，就要求改动对象的名称含"钢琴"或"piano"，否则返回 `None`（判未完成）。第 153 行据此生成文案 `'钢琴片段' if piano else '音乐片段'`。
- `apps/api/app/assistant/subtitle_completion.py` 第 95 行起 `completed_subtitle_edit`：`instruction = turn['user_message'].strip()` 后重新 `SUBTITLE_REPLACEMENT.fullmatch` 并走 `matches_saved_scope`。
- `apps/api/app/assistant/edit_evidence.py` 第 198 行 `completed_fixed_edit`；第 202/222/279 行重新 `compile_fixed_command` / `bind_command` 原始 `user_message` 来证明保存结果（调用 `bound_commands.py:130`）。

**谁在调用、正式运行时是否走到（实证）**

- `local_edit_completion.py:14` `completed_local_edit` 被阅读/回执路径调用，第 27 行转 `completed_fixed_edit`；`edit_evidence.py` 被 `task_turn_use_case.py` 构建"已完成本地编辑"回执时使用；`subtitle_completion.completed_subtitle_edit` 同链路。
- 正式路径：是——用户每一次"本地编辑成功保存后"的回执与校验都走。

**会出错的具体输入（推断）**

- 用户说："把钢琴音量从 -12 分贝调到 -10 分贝，保存修改"——可以解析并通过，但要求被改的 clip `name` 含"钢琴"/"piano"；如果素材是中文名"三角琴.mp3"或"钢琴伴奏_v2 小调"可以，但"Piano_BGM_01"的 `casefold()` 能匹配；若名称为"吉他却混了钢琴音色"或独立乐器"大提琴""古筝"——第 36 行就认不出。
- 用户说："把音乐音量调大 2dB，保存后告诉我调整前后的音量，并且关掉自动压低"——`parse_gain_change` 第 45–53 行会把最后半句当第二个动作并 `return None`（这是有意的"多动作不本地判完成"），但随后回执会认为未完成；如果之前那次编辑其实已经落库，用户会看到"已保存"后又出现"未识别/未完成"的不一致（推断）。
- 字幕："把第 1 句字幕改成“你好”，并保留顶部位置、原声和 2 个镜头"——`matches_saved_scope` 第 51–64 行要求每一段在 `若保留` 后按 `、和` 拆出的项在白名单；"并"、数量描述稍有变化即判不匹配。

**证据类型**：规则与调用为**实证**；失败输入为**推断**。

**根因**：为了让"程序证明结果"能落地，选择让"完成校验"再依赖一遍同一套自然语言正则，而不是依赖编辑操作本身携带的、经模型/用户确认的结构化参数（target_id、before/after 值、scope）。同类根因与发现 1 一脉相承，但更危险：它会把已经成功的修改误判为未完成或产生错配的文案。

**正确做法**

- 校验应只比对**结构化事实**：操作记录里的 `target_id`、`operation_type`、before/after 值，以及请求上下文里的目标引用（`selected_references`/`clip:`/`audio:`），而不是重新解析 `user_message`。
- 去掉 `钢琴`/`piano` 这种特定乐器名的命名判定；系统本来就支持任意音轨/片段 ID 和名称，应按 target_id 定位。
- 只保留"本次只改了一个对象、前后差值与请求一致"的客观校验。

**影响范围与修复风险**：影响所有本地编辑的成功回执；修复会改动回执与审计证据测试，需覆盖"单改/复合/误判未完成"的回归。风险中等。

---

### 发现 3（P1）：用中文正则判断"只讨论 / 停止 / 继续 / 是否保存偏好 / 要几条不同主题"

**文件、行号、代码片段**

- `apps/api/app/creation/intent_use_case.py`
  - 第 22–23 行 `is_bilingual_variant_goal`：`r"中(?:文)?(?:和|与|、|/)?英(?:文)?(?:版本)?各\s*(?:一|1)\s*条"`。
  - 第 51–54 行 `reject_discussion_only_input`：`r"先.{0,8}(?:讨论|聊聊|看看方案)|只(?:讨论|写文案|润色)|(?:不要|先不|先别|暂不)(?:开始|制作|生成|执行)(?=$|[，。！？；\s]|视频|成片)|\b(?:just|only)\s+(?:discuss|draft)\b|..."`。
- `apps/api/app/assistant_goal_continuation.py` 第 323 行停止判定（`停下|停止|暂停|不要...继续|do not continue...`）、第 325 行继续判定（`继续|接着|接续|恢复|做完|完成原|resume|continue|finish`）。
- `apps/api/app/creation/request_workflow_use_case.py`
  - 第 171–179 行 `explicit_creation_constraints`：`re.search(rf"({number})\s*(?:条|个|支)(?:短)?视频|..."`、`(?:每条|每个|每支)...({number})\s*(分钟|秒钟|秒)`，不一致则 409。
  - 第 251–259 行：`(?:今天|今日)(?:我)?(?:接收|收到|发给|传给|导入|上传|发来|传来)` → `today_received`；`系列|分集` → series；`同(?:一|一个)?主题.{0,12}(?:版本|风格)|不同版本` → variants；`不同主题|各自主题|多个主题` → different_topics；与模型/调用方判断不一致则 409。
- `apps/api/app/creator_profile_routes.py` 第 91–101 行 `_explicit_memory_action`：`记住|\bremember\b|(?:保存|记录).{0,8}(?:偏好|习惯)|(?:以后|今后).{0,12}(?:默认|都用)`；忘记：`忘记|\bforget\b` 或 `删除|移除|不再使用` 且 `key in message or "偏好" in instruction`。
- `apps/api/app/creation/editing/timeline_restore_use_case.py` 第 168、175、217、223–224、355、362、370–372 行：`re.search('不要|不用|别|不(?:撤销|重做|取消|放弃)', ...)`、`调色|颜色|字幕|音量|音乐|配音|口型|镜头|只撤销.+项`、`(?:恢复|重做)(?:刚才|上次|上一次)撤销的...`、`'钢琴' not in reference or '钢琴' in scope.clip_name or 'piano' in ...`、`(?:保留|保持)(?:原画面(?:和|与|及)原声|原画面|原声)(?:不变)?`。

**调用方与正式可达性（实证）**

- `reject_discussion_only_input` 被多处入口调用：`assistant_goal_continuation.py:322`、`main.py`、`source_task_binding.py`、`execution_binding.py`、`task_business.py`、`request_workflow_use_case.py`、`timeline_restore_use_case.py`、`control_use_case.py` 等。命中即 `ValueError` 拒绝授权/启动。
- `request_workflow_use_case` 用于创建计划/任务前的约束核对；不一致直接 409，是正式入口。
- `_explicit_memory_action` 是记忆写入接口 `PATCH /api/assistant/memory`（`creator_profile_routes.py:104`）的写边界，正式路径。
- `timeline_restore_use_case` 是撤销/重做/恢复对话指令的入口，正式路径。
- 都会走到。

**会出错的具体输入（推断）**

- "请不要自动生成配音，先只写文案，然后我确认后再发"——`reject_discussion_only_input` 能匹配"只写文案"或"不要...生成"；若用户真实意图是"先出文案草稿"，这属于正常拒绝；但"只写文案，然后做成 15 秒视频"同样命中 `只(?:讨论|写文案|润色)` 而被整条拒绝。
- "今天先别开始制作，我确认几个问题"——命中 `(?:先不|先别)(?:开始|制作...)`，拒绝；这符合预期。
- "我不要改字幕，只调一下音量"——`timeline_restore_use_case.py:168` 匹配 `不要`，可能被判为"这不是一条撤销/恢复指令"，使原本明确的恢复操作被拒。
- "把这条视频恢复声音"——`timeline_restore_use_case.py:175` 的 `音量|音乐|配音` 命中"声音"？不，是"音乐|音量"等；但 `audio_timeline.py:298` 的 `恢复声音` 与恢复指令存在交叉语义（推断）。
- "记住：以后默认用竖屏；这条视频先别生成字幕"——含"记住""默认"会通过 `remember` 边界；同时 `finish` 等词可能触发别的分支。
- 任务继续："你能暂停一下音乐吗？"——`assistant_goal_continuation.py:323` 的 `(?:请|现在|先|立即|马上)?(?:停下|停止|暂停)` 在句中出现"暂停一下"即可命中 `暂停` + `一下`，把它当成"停止当前任务组"的指令并拒绝恢复（推断；前提是该消息进入 goal continuation 的 validate 路径）。
- "今天收到 3 条素材，做成 2 条 30 秒的视频，一条讲 A 一条讲 B"——第 171 行要求"条|个|支+视频"与"每条+时长"成对出现，且条数/时长一致，否则 409；"两条各 30 秒"里的"各"不能匹配 `(?:每条|每个|每支)`，会被判约束冲突。

**根因**：把"是否需要授权启动/停止"这类**业务边界**也交给关键词正则；自然语言里否定词、量词、"暂停一下音乐"这种对象级请求与任务级控制高度混淆。

**正确做法**

- 授权/停止/继续应依赖**显式结构化协议**（按钮、动作类型、请求字段如 `action: "continue"`/`"stop"`）或模型的意图+程序校验（只认模型产出结构里的 `decision` 字段并对关键字段做用户确认），不要对原文做正则。
- 数量/主题关系等约束：如果模型已给出结构化参数，程序应直接校验这些参数与用户刚确认的计划是否一致，冲突时**让模型或用户澄清**，而不是再用正则从原文抓数。
- 记忆写入边界改为显式 UI 确认/接口字段（用户点了"记住这条偏好"），不要从聊天文本里猜"是否明确要求记住"。

**影响范围与修复风险**：涉及创建任务授权、任务继续、撤销恢复、个人偏好记忆——误判会让合法任务无法开始或误停。修复需同步改前端/接口协议，风险中高，建议先做误判日志统计（在拒绝点记录原消息与被命中子句）再定方案。

---

### 发现 4（P1）：关键词命中即切路径 / 只认示例句和固定档位

**文件、行号、代码片段**

- `apps/api/app/creation/editing/command_preview_use_case.py`
  - 第 175 行：`re.fullmatch('把当前选中的第[1-9]\d*个镜头改为完整显示。保持镜头顺序、时长、配音和字幕不变，生成修改提案[。！]?', command)` —— 只有与示例句**逐字一致**才走 `selected_crop_command`。
  - 第 177 行：露脸占比只接受 `(0|20|40|60|80|100)` 六档。
  - 第 204 行：`any(word in command for word in ('标题', '图片', '标识', '箭头'))` → 进入 overlay 解析。
  - 第 212–213 行：叠化秒数正则，或整句等于 `取消叠化`/`改为硬切`。
- `apps/api/app/creation/visual_preview_use_case.py:211`、`apps/api/app/creation/editing/command_preview_use_case.py:407`、`apps/api/app/creation/editing/exact_preview_use_case.py:680`、`apps/api/app/creation/editing/compound_use_case.py:301`：
  ```python
  if '校准' in payload.get('raw_command', ''):
      raise ValueError('本地字幕识别尚无独立标定的模型资源许可，未启动识别')
  ```
  用"原文含'校准'两字"作为是否拒绝整个预览/执行路径的开关，出现在 4 个文件。
- `apps/api/app/creation/editing/compound_use_case.py:86-88`：`re.search(r'[，,；;]|同时|并且|然后', raw_command)`、`re.search(r'音乐|配音|原声|音效|字幕|英文放在中文', raw_command)`。
- `apps/api/app/creation/editing/command_preview_use_case.py` 第 167–235 行的顺序 `if` 链本身：越靠前的分支先抢走命令，后面的更通用能力永远轮不到。
- `apps/api/app/visual_effects.py:318` `_CROP_FOREIGN=re.compile(r"声音|配音|字幕|口型|美颜|磨皮|曝光|对比度|饱和度|亮度|色调|缩放|旋转|淡入|淡出|转场|...")` —— 裁剪指令里出现这些词即认为"不是纯裁剪"。

**可达性（实证）**：`/edit-preview` 是正式接口；`'校准' in raw_command` 在 4 条 preview/execute 路径都生效，是正式路径。

**会出错的具体输入（推断）**

- 用户说："把这条视频里的字幕校准一下，对齐配音"——含"校准"命中拒绝，返回"本地字幕识别尚无独立标定的模型资源许可"；而用户的真实请求可能只是第 180 行本来支持的"按配音对齐字幕"。
- 用户说："给这段口播加个标题：三分钟看懂，别放底部"——包含"标题"能进入 overlay；但"顶部/底部/右上角"等位置词若不在模板内，`compile_overlay_command` 不认，落入示例句提示。用户在句子里同时提到"图片"和"字幕"，第 204 行会把整条送入 overlay 解析，可能盖掉原本的字幕操作。
- 用户说："把露脸比例调到 30%"——不在六档，`share_command` 为 `None`，后续任何分支都无法处理"露脸比例"，最终提示无法解析。
- 用户说："按刚才那个'生成修改提案'的话再来一次"（复述提示语）——只要包含固定句片段可能误中第 175 行的完整匹配则不会中（要求 fullmatch），但若恰好照抄整句就会绕过意图直接执行裁剪预览（推断）。

**根因**：用"包含某个词"或"整句等于示例"代替结构化意图；把未完成功能的许可门控挂在原文关键词上。

**正确做法**

- 入口不分流靠关键词，而是解析成结构化操作后按 `operation_type` 分发；如果某能力未获许可，应由能力注册表/策略表按操作类型和资源状态拒绝，而不是读原文里有没有"校准"两个字。
- 档位（露脸占比、时长）若要限制，应给出合法取值集合并在校验层报错，同时说明可接受范围；不要让"30%"掉进无分支的空白。
- 错误提示与占位示例不要写成必须逐字复述的固定句。

**影响范围与修复风险**：所有经由 `/edit-preview` 的编辑；"校准"这个门控可能误伤正常对齐字幕需求。修复集中在 `command_preview_use_case.py` 和四个 `'校准' in` 判断，风险中等。

---

### 发现 5（P1）：抖音发布未验证选择器被正式入口放行，成功靠"发布成功"文本判断

**文件、行号、代码片段**

- `apps/api/app/platform_auth/capabilities.py` 第 23–33 行：
  - 抖音：`PlatformCapability("douyin", "抖音", True, True, False, "candidate_unverified", ...)`（其中 `browser_publish=True, verified=False`）。
  - 视频号/小红书：`browser_publish=False, verified=False, status="not_connected"`。
- `apps/api/app/platform_publish/routes.py` 第 194–196 行：
  ```python
  capability = CAPABILITIES.get(payload.platform)
  if capability is None or not capability.browser_publish:
      raise HTTPException(409, "该平台尚未接通发布")
  ```
  第 212–214 行只额外限制 `payload.platform == "douyin"`；**全篇没有检查 `capability.verified`**。
- `apps/web/src/components/PublishingWorkspace.tsx` 第 402、434、546、606 行：用 `douyinCapability?.browser_publish` 决定按钮能否点击"检查并确认抖音发布"。
- `apps/api/app/platform_browser/douyin.py` 第 1 行注释 "selectors remain unverified"；第 12 行 "Candidate selectors from the existing route review; not live-verified."；第 15–23 行全部为 `[data-e2e='title']`、`[data-e2e='desc']`、`[data-e2e='publish-submit']` 等未验证选择器；第 24 行 `publish_success_text = "发布成功"`；第 26–30 行：
  ```python
  def is_success_receipt(self, success_text: str, platform_id: str) -> bool:
      return (success_text == self.publish_success_text
              and re.fullmatch(r"[0-9]{10,32}", platform_id or "") is not None)
  ```
- `apps/api/app/platform_browser/base.py` 第 107/150/154 行：成功后用 `is_success_receipt` 判定回执。

**调用方、正式可达性（实证）**

- `POST /tasks/{task_id}/publish`（`platform_publish/routes.py:188`）是正式发布入口；用户在前端 `PublishingWorkspace` 点"检查并确认抖音发布"→ 填确认 → 创建发布作业。
- 因为只判断 `browser_publish=True`，**当前用户会被放进一条能力表自己标着"candidate_unverified"的发布链路**，直到真正启动浏览器、命中/未命中未验证选择器。

**会出错的具体输入（推断）**

- 抖音创作者页正常改版，`[data-e2e='title']`/`[data-e2e='publish-submit']` 不再存在 → 发布作业在自动化步骤失败（失败本身还算诚实），但用户是照着已放行的确认流程走到底才失败。
- 页面上任何提示区域恰好出现"发布成功"字样且带 10–32 位数字（如"发布成功，ID: 1234567890123"出现在错误/其他区块，或页面缓存旧提示）→ `is_success_receipt` 直接判成功（代码注释自己也写了候选解析器可能把 error/placeholder 节点文字误当回执）。这是**假成功**风险，属于任务第 4 类"假结果"。
- 用户把"发布成功"写在视频简介里 → 若解析器抓取文本包含简介，可能满足 `success_text == "发布成功"` 的精确相等仅在整段文本恰等于它时成立，概率低，但代码未限制文本来源（推测）。

**根因**：能力声明把"有这个适配器"和"已验证可用"做成两个字段，但消费方只看第一个；适配器内部又把第三方页面文案/选择器写死且无版本化。

**正确做法**

- 路由与前端必须同时要求 `browser_publish and verified`；未验证阶段只能在开发/内部账号开启，或明示"实验功能"并加独立开关。
- 发布回执不能只靠页面文案相等，应要求服务端持久化的发布结果 ID + 可回查的发布记录/链接；如果拿不到可靠回执，就返回"已提交但未确认结果"，不得标 succeeded。
- 选择器与成功判定应集中在一个可更新的适配器配置里并记录版本/验收状态，换版即重新验收，而不是散在代码里。

**影响范围与修复风险**：影响所有尝试从平台端发布的用户；当前只有抖音被打开。修改路由检查 `verified` 风险低；改回执解析和验收流程风险中。

---

### 发现 6（P1）：模型名、价格、默认地址、默认路径、默认选题源写死

**文件、行号、代码片段**

- `apps/api/app/config.py`
  - 第 45–92 行 `_build_default_llm_goal_budget()`：内置 USD 费率与 token 上限表，模型名含 `deepseek-flash`、`deepseek-chat`、`deepseek-v4-flash`、`deepseek-v4.1-flash`、`minimax`、`openai`、`anthropic`、`gemini`、`moonshot`、`qwen`、`zhipu`、`siliconflow`、`openrouter` 等；第 64 行注释称管理员可用 `LLM_GOAL_BUDGET` 整体覆盖（第 437/644 行）。第 66 行示例：
    ```python
    ("deepseek-flash", "deepseek-chat", "deepseek-v4-flash", "deepseek-v4.1-flash"), 500_000, 1_500_000, 131_072)
    ```
  - 第 243 行：`if forced_tools and model_id in {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro"}:` —— 强制工具调用能力只认这三个模型名（其它模型名直接不启用该保障，推断）。
  - 第 316 行 `agent.sqlite3` 默认路径、第 353 行 `~/Desktop/product-hunt-raw/daily-reports`、第 360 行 `("https://watcha.cn/",)`、第 441–442 行 `deepseek_base_url="https://api.deepseek.com"`、`deepseek_model="deepseek-flash"`、第 446 行 `topic_source_urls=("https://watcha.cn/",)`，以及 `~/Movies/AI视频日记/...` 系列默认目录（视频收件/成片/草稿/模型）。
- `apps/api/app/assistant/provider_catalog.py` 第 21–47 行 `PROVIDER_CATALOG`：写死约 20 家 provider 的 `base_url` 与 `default_model`（如第 23 行 `ProviderSpec("deepseek", "https://api.deepseek.com", "deepseek-flash", ...)`、第 22 行 `ProviderSpec("minimax", "https://api.minimax.cn/v1", "MiniMax-M3", ...)`；另含 `gpt-6.3-astra`、`claude-opus-5-6`、`gemini-helium`、`kimi-k3.1-pro`、`qwen4-max`、`glm-5.4`、`qwen3:8b`、`grok-4` 等）。
- `apps/web/src/app/settings/page.tsx` 第 604–610 行：
  ```tsx
  valueOfSetting(settingItems, "LLM_BASE_URL") ||
  (providerUnresolved ? "" : (status?.llm.configured ? status.llm.base_url : null) || "https://api.minimax.cn/v1")
  ...
  || "MiniMax-M3"
  ```
  未配置时前端预填 MiniMax 地址与模型。
- `apps/web/src/app/settings/page.tsx` 第 606 行兜底；`apps/api/app/assistant/runtime_checks.py` 第 63 行 `Path.home() / ".pi/agent/bin/pi"` 等个人默认路径（同类）。
- `apps/api/app/llm.py` 第 155 行重试延迟等非业务常量不在本项。

**调用方与正式可达性（实证）**

- `config.py` 的 `Settings` 默认值被整个后端读取；`LLM_GOAL_BUDGET`、`DEEPSEEK_BASE_URL`、`TOPIC_SOURCE_URLS` 等可由环境变量覆盖（`config.py:644-646`）。
- `provider_catalog` 被设置页的 provider 列表、默认地址/模型接口使用（`provider_catalog.py:48/64/71`）。
- 前端设置在状态接口不可用时把 MiniMax 地址/模型填进输入框，用户如果不注意点保存，就会把 MiniMax 写进当前工作区配置（推断，取决于保存表单实现）。

**会出错的具体输入（推断）**

- 费率表：管理员从未配置 `LLM_GOAL_BUDGET` 时，程序按写死的每百万 token 价格和 token 上限计算预算。供应商调价、或换用表里没有的模型名 → 预算护栏按错价格放行或拦截真实请求（比如低估费用导致超支，或高估导致正常任务被判 `model_budget_blocked`）。
- 模型名：升级到新的 `deepseek-v4.2` 或其它模型系列时，第 243 行的强制工具调用名单不包含它 → 工具调用保障静默缺失（推断）。
- 默认来源：用户未设置 `TOPIC_SOURCE_URLS` 时默认去 `watcha.cn` 抓取；一个不使用该站的客户环境仍会尝试访问外网（推断，取决于是否有 `llm_configured`/网络）。
- 前端默认地址：一个用 OpenAI/DeepSeek 的客户在"模型设置"页面首次打开、状态读不到时，表单里预填 `https://api.minimax.cn/v1` 与 `MiniMax-M3`，容易误存（推断）。

**证据类型**：代码写死为**实证**；后果为**推断**。

**根因**：把"本机/当前团队默认"和"演示时用的默认"直接写进代码当兜底；把模型价格做成需要随供应商更新的常量表而没有从配置/账单侧读取。

**正确做法**

- 默认路径、默认来源地址、默认模型、默认 provider 地址：可以保留为**可覆盖默认**，但（a）前端不预填具体第三方地址/模型，改为留空 + 提示"从 settings/workspace 读取"；（b）在首启/配置页明示默认值来源并允许清空。
- 模型价格和 token 上限：从配置/数据库/供应商账单同步或由管理员在 UI 配置；不要内置一张会过期的 USD 费率表作为缺省值。如果必须内置，至少要按"未知即不计/提示"处理，而不是拿旧价静默计算。
- 第 243 行的白名单改为按模型元数据（provider catalog 或配置里的 `supports_tools` 标志），而不是写死字符串集合。

**影响范围与修复风险**：影响费用护栏、设置页、默认存储位置、选题来源。改动涉及默认值行为，需兼容已有部署的 config；风险中。

---

### 发现 7（P1）：Hermes 雷达只认特定 Obsidian 报告格式（把文档例子当规则）+ 个人桌面默认路径

**文件、行号、代码片段**

- `apps/api/app/hermes_radar.py`
  - 第 102 行 `if "Product Hunt 今日热门" in line:`
  - 第 106 行 `if "观猹 产品库精选" in line or "观猹产品库精选" in line:`
  - 第 116 行 `entry_match = re.match(r"^\*\*(\d+)\.\s*(.+?)\*\*$", line)`
  - 第 128–137 行 `line.startswith("🔗")` / `("📝")` / `("🇨🇳")` / `("*生成时间")`
  - 第 145 行 `re.match(r"^\[(?P<title>[^\]]+)\]\((?P<ref>[^)]+)\)$", raw_title)`
- `apps/api/app/config.py` 第 353 行：`_default_hermes_radar_path()` 返回 `~/Desktop/product-hunt-raw/daily-reports`。
- 调用：`apps/api/app/topics.py` 的 `_external_topic_sources(settings)` 在 `settings.hermes_radar_path` 非空时 `HermesRadarSourceClient(settings.hermes_radar_path).fetch_items()`；由 `topic_generator_from_settings`（`topics.py:2129-2142`）选中并用于选题候选。正式路径可达（当用户配了这个路径，或使用默认路径且该文件夹存在）。

**会出错的具体输入（推断）**

- 用户换一份笔记：标题写成 `## Product Hunt 热榜` 或 `### 今日产品`，条目写成 `1. Foo https://...`（不是 `**1. Foo**`），链接行不是 `🔗` 开头 → `_parse_report` 读到的条目数几乎为 0，或把整篇当作无内容；系统会表现得像"没有选题来源"而不是报格式错。
- 用户把报告放在 `~/Documents/obsidian/daily-reports`，未改环境变量 → 默认 `~/Desktop/product-hunt-raw/daily-reports` 不存在，同样读不到（这是本机开发者路径被当默认）。
- 摘要里出现 `📝`/`🇨🇳` 表情但含义不同（如 `🇨🇳` 用于"来源国家"）→ 被拼进 excerpt（语义错位）。

**证据类型**：规则/路径/调用为**实证**；换格式后的失败表现为**推断**。

**根因**：把一个**个人 Obsidian 模板示例**当成了通用数据协议，解析器与示例格式强耦合，并把个人桌面路径写成默认。

**正确做法**

- 若雷达是正式输入源，应定义结构化导入格式（JSON/Markdown 约定）或让模型从任意笔记中抽取 + 程序校验条目 schema；至少不要在代码里匹配固定标题、emoji 前缀和编号星号。
- 默认路径改为空（未配置则视为未启用），不要指向开发者桌面；首次配置时由用户选择或从通用目录 `~/Movies/AI视频日记/` 派生。
- 解析失败时明确报"格式无法识别"，不能静默返回 0 条。

**影响范围与修复风险**：只影响选题来源导入；范围清晰。修复风险低–中（需兼容现有笔记，可加导入适配器）。

---

### 发现 8（P2）：模板选题/模板口播稿假数据生成器仍在代码里，且无模型时脚本生成器回退模板

**文件、行号、代码片段**

- `apps/api/app/topics.py` 第 1722–1770 行 `TemplateTopicGenerator`：返回 4 条固定 mock 选题，例如：
  - 第 1734 行 `reason="示例数据：正式运行时会改为 Obsidian 真实来源。"`
  - 第 1738 行 `source_refs=[SourceRef("示例", "Phase 1 mock topic", "demo:topic")]`
  - 另有第 1744/1748、1754/1758、1764/1768 同类字段。
- `apps/api/app/llm.py` 第 75–130 行 `TemplateScriptGenerator`：产出模板化口播稿（固定"先说结论：{topic.core_viewpoint}"、固定 `ScriptSection("source","信息来源",8,...)` 等）。
- `apps/api/app/llm.py` 第 578–581 行：
  ```python
  def script_generator_from_settings(settings: Settings) -> ScriptGenerator:
      if settings.llm_configured:
          return DeepSeekScriptGenerator(settings)
      return TemplateScriptGenerator()
  ```
- `apps/api/app/bootstrap.py` 第 168–171 行：`EpisodeService(script_generator=script_generator_from_settings(settings), topic_generator=topic_generator_from_settings(settings, vault))`。
- `apps/api/app/llm.py` 第 588–593 行 `script_generator_from_workspace` 同样走 `script_generator_from_settings`。
- `apps/api/app/services.py` 第 34–35 行：`EpisodeService.__init__` 默认参数就是 `TemplateScriptGenerator()`、`TemplateTopicGenerator()`。
- **但**：
  - `topics.py:2129-2142` 的 `topic_generator_from_settings` 在没有模型/来源时返回 `DeepSeekTopicGenerator` / `LocalSourceTopicGenerator` / `MissingTopicGenerator`，**不会**返回 `TemplateTopicGenerator`。
  - `main.py` 第 6233 行注册的 `list_episodes` 是只读路由；旧写入入口 `main.py:7558-7583` 对所有 `/api/episodes`、`/api/drafts`、`/api/production/batches` 等写方法统一 `410 legacy_creation_write_retired`。
  - 搜索全仓 `TemplateScriptGenerator`/`TemplateTopicGenerator` 引用：除 `services.py`、`llm.py`、`topics.py` 和 `tests/test_api_contract.py` 外无其它调用者。

**谁在调用、正式运行时是否会走到（实证+推断）**

- 正式启动链路（`bootstrap._initialize_runtime_dependencies`）注入了真实 generator；legacy 写入口已退役（410）。因此**按当前路由，模板生成器在正式用户路径上不可达（推断：基于全仓引用与路由注册的静态检查，未实际跑服务验证）**。
- 但 `script_generator_from_settings` 在"未配置 LLM"时**会返回 `TemplateScriptGenerator`**，而 `llm.py:588-593` 的 `script_generator_from_workspace` 仍是公开函数；只要未来任何新入口（或测试/脚本/遗留内部调用）用它，就会在用户毫无提示的情况下产出模板化"口播稿"并带着 `source_refs` 的"示例"标记进入内容流程。
- `services.py` 的默认参数使 `EpisodeService()` 在没人显式注入时静默使用模板生成器——这是典型的"默认值是示例数据"隐患。

**会出错的具体输入（推断）**

- 在未配置 LLM 的部署里，如果未来某个入口调用 `script_generator_from_workspace(ws)` 生成口播稿：用户输入任何选题都会得到同一套模板结构（"先说结论："字号固定 8 秒的"信息来源"段等），而不是真正的稿子，且 `TemplateTopicGenerator` 会凭空产出"AI Agent 真正的护城河……"这类固定标题 + `demo:topic` 引用。
- 如果把 `EpisodeService()` 没注入直接实例化在脚本里跑：立刻产出带"示例数据"的选题与模板稿。

**根因**：这是原型期留下的 mock 生成器；正式接线改成了新 generator，但旧类没有删除，且 `script_generator_from_settings` 在缺模型时把它当"生产 fallback"。

**正确做法**

- 直接删除 `TemplateTopicGenerator`、`TemplateScriptGenerator` 及 `services.py` 默认值（测试需要 fixture 就放进 tests）。
- `script_generator_from_settings` 在未配置 LLM 时应返回明确的"未配置/不可用"错误/空实现（可参照 `topic_generator_from_settings` 的 `MissingTopicGenerator`），不要返回模板假数据。
- 保留 `LocalSourceTopicGenerator` 可以，但它在 UI/回执里应标明"本地抽取式，非模型生成"。

**影响范围与修复风险**：当前正式路径基本不受影响（推断），但它是"示例数据进入正式流程"的定时炸弹；删除低风险、收益高。

---

### 发现 9（P2）：助手能力清单写死且三处不一致

**文件、行号、代码片段**

- `apps/api/app/assistant_capability_routes.py` 第 12 行一次性返回：
  ```python
  'skills': {'available': pi_check['status'] == 'ready',
             'names': ['source-speech', 'narration-materials', 'local-edit', 'visual-template', 'cut-as-code-video-cut', 'openfilm-replicate'], ...},
  'prompt_templates': {'available': ..., 'names': ['review-result'], ...},
  'runtime': {'owner': 'pi-coding-agent-sdk', ...},
  'application_commands': ['/new', '/name <名称>', '/resume <会话ID>', '/help'],
  ```
- `apps/api/app/assistant/runtime_checks.py` 第 50–54 行 `runtime_bundle_readable` 只检查：
  ```python
  names = ["host.mjs", ..., "prompts/review-result.md",
           *(f"skills/{name}/SKILL.md" for name in ("source-speech", "narration-materials", "local-edit", "visual-template"))]
  ```
- 实际 `apps/api/agent_runtime/skills/` 目录（实证 `ls`）：`cut-as-code-video-cut`、`editing-videos`、`ffmpeg-skill`、`local-edit`、`narration-materials`、`openfilm-replicate`、`source-speech`、`visual-template`（共 8 个，另含 `manifest.mjs` 等）。

**调用方与正式可达性（实证）**

- `/api/assistant/capabilities` 是正式接口，前端据此展示可用技能与命令。
- 三处清单互相不一致：接口宣称 6 个技能；运行时健康检查只保证 4 个；目录里实际有 8 个（含未在接口列出的 `editing-videos`、`ffmpeg-skill`）。
- 新加一个技能包时，至少要改两个清单文件（且很容易漏）。

**会出错的具体输入（推断）**

- `agent_runtime/skills/` 里删掉或改名 `editing-videos`/`ffmpeg-skill`，`runtime_bundle_readable` 仍返回健康，接口也不报错；反过来接口列出的 `cut-as-code-video-cut`、`openfilm-replicate` 即使文件缺失，`runtime_checks` 也不检查 → 运行时才失败。
- 前端按 `names` 列表过滤技能时，目录里实际存在的 `editing-videos`、`ffmpeg-skill` 永远不显示、不可用。
- 新增技能要同步改 `assistant_capability_routes.py` 与 `runtime_checks.py`，漏一处就会出现"接口有、检查无"或"检查有、接口无"。

**根因**：能力清单本可从 `skills/manifest.mjs`（已存在）或目录扫描一处派生，却写死在两个文件里。

**正确做法**

- 以 `agent_runtime/skills/manifest.mjs`（或目录 + manifest）为唯一数据源，接口与健康检查都从它派生；`prompt_templates` 同理。
- 应用命令若由运行时决定，也从运行时清单读，减少重复写死。

**影响范围与修复风险**：影响能力展示与健康检查；改动小、风险低。

---

### 发现 10（P2）：用异常中文文本决定 HTTP 状态码/业务分支

**文件、行号、代码片段**

- `apps/api/app/main.py` 第 1251–1253 行：
  ```python
  def _media_write_error(exc: ValueError) -> HTTPException:
      status_code = 409 if "语义变更必须使用新版本" in str(exc) else 422
      return HTTPException(status_code=status_code, detail=str(exc))
  ```
- `apps/api/app/device_resource_status.py` 第 73–76 行：
  ```python
  cause = str(error)
  if '设备资源档' not in cause and '整机许可预算' not in cause:
      return None
  profile_blocked = '设备资源档' in cause
  ```

**调用方与正式可达性（实证）**

- `_media_write_error` 是媒体写入接口的异常映射；`preparation_error_detail` 是设备准备错误到公开 HTTP 详情的投影。两条都在正式异常路径上。

**会出错的具体输入（推断）**

- 媒体写入抛出的 `ValueError` 文案若调整措辞（例如改成"语义变更需创建新版本"），状态码会从 409 变 422，前端据此分流确认/重试的逻辑跟着错。
- 任何其他 `ValueError` 恰好包含"语义变更必须使用新版本"这段文本（例如用户把这句话当作标题/文案传入并触发了带原文的报错）会被误判成 409。
- 设备准备错误的文案里没有"设备资源档/整机许可预算"（比如未来换成英文或改词），`preparation_error_detail` 返回 `None`，调用方拿不到可恢复提示；反之其它错误若包含这两个词也被归为设备档问题。

**根因**：异常信息本应携带机器可读的 `code`/类型，却靠 `str(exc)` 的中文子串做分支。

**正确做法**

- 抛出具名异常或带 `error_code` 枚举（如 `SemanticChangeRequiresNewVersion`），HTTP 映射依据类型/枚举，不依赖文案。
- 设备准备错误同样用错误码区分 `device_profile_unprepared` / `host_budget_unavailable`，文案只给人看。

**影响范围与修复风险**：范围小但涉及全局异常映射与前端错误分流；改类型要兼容现有文案字段，风险低–中。

---

### 发现 11（P2）：业务选项、固定数值、口癖清理等小范围写死

按"同一根因合并"，下列都属于"把当前产品/示例口径写进代码"，逐条列出，危害相对可控：

1. **内容模板业务选项**：`apps/api/app/content_templates.py` 第 23–116 行内置 6 个 `ContentTemplate`（`video_diary`、`tool_review`、`tutorial_demo`、`product_intro`、`customer_faq`、`customer_case`）及各自中文规则文本；`apps/api/app/models.py` 第 174 行默认 `content_template_id: str = "video_diary"`；`main.py:651` 的 `/api/content-templates` 只读返回。用户想要第 7 种模板或改任意模板文案，只能改代码。建议改为数据/配置文件或可新建记录；若定位就是"内置种子"，至少标注为可迁移种子。
2. **程度词固定步长**：`apps/api/app/visual_effects.py` 第 231/252 行 `{"放大一点":("zoom",.1), ...}`、`{"亮一点":("exposure",.25), ...}`；第 260 行 `beauty_strength=.2 if "轻" in text else .35`；`audio_timeline.py:335` 小/大一点 → ±3 dB、一半 → `-6.0206`；`:323` 目标响度 `-16` LUFS；降噪轻 6/普通 12；`subtitle_style.py:73` 六种颜色名。这些"某词 → 某数值"是产品可接受的默认步长，但同样存在"换个说法（微微亮一点、降 4dB 的 1/3）不认"的问题；它们与发现 1 同根因果，修复时应随意图识别一起处理，而不是继续在表里加词。
3. **转写口癖清理只配中文**：`apps/api/app/retakes.py` 第 163 行 `re.sub(r"[嗯呃额]+", "", normalized)`——英文口播里的 "um/uh/er" 不会清；属于语种特例（推断影响英文素材）。
4. **固定口播/示例句提示**：`narration.py:916`、`graphic_overlays.py:314-315`、`metadata_use_case.py:1346` 把示例句当错误修复指令教给用户（已并入发现 1）。
5. **`settings/page.tsx` 预填 MiniMax 地址/模型**（已并入发现 6）。
6. **代码硬编码 macOS 动态库搜索路径**（`apps/api/app/media_script.py:253-254`、`apps/api/app/creation/native_task_operations.py:532-533` 的 `/System/Volumes/Preboot/Cryptexes/OS/System/Library/dyld` 等）：属于特定平台启动辅助，不是业务写死，保留。

**证据类型**：全部为**实证**（读代码）；后果为**推断**。

---

## 3. 关于"测试环境与正式环境不同逻辑"的检查结果（未发现）

- 全仓 `grep` `PYTEST_CURRENT_TEST`、`pytest`、`testing`、`TESTING` 在 `apps/api/app` 业务代码中**无命中**（测试只通过依赖注入/显式参数）。
- `local_diagnostic` 不是测试环境分叉：它是本地诊断/身份读取模式，正式路由按需传入，用于放宽"读取者身份"而非绕过业务规则。
- `httpx.MockTransport` 只出现在 `topics.py` 构造函数参数（测试注入），`media_link_import.py` 注释声明测试替身不建立连接。
- `apps/web/src/app/knowledge/KnowledgeWorkspace.tsx` 的 `exampleMode` 只在 `__tests__/page.test.tsx` 中使用，正式页面没有传 `exampleMode`，**不算正式逻辑**。
- 前端 `PublishingWorkspace.tsx` 等组件中的 mock 平台列表只在测试文件里出现。

结论：未发现"测试和正式走不同逻辑"的实例（本项为实证排除）。

---

## 4. 合理保留、不算问题（不要动）

| 项 | 位置 | 保留理由 |
|---|---|---|
| 回放按钮命令 | 前端 `apps/web/src/components/creation-task/assistant-result-location.ts` 第 14–23 行；后端 `apps/api/app/assistant/task_turn_use_case.py` 第 670–677 行 | "回放刚才修改的片段"是界面按钮发出的固定命令，前端随后会真正定位回放（`CreationTaskWorkspace.tsx:2891` 附近）；后端只回执不执行、不冒充回放，属协议约定。**保留**；但注意它目前只覆盖"标题入场的回放"，与发现 1 的固定句清单耦合，不要再沿这个方向扩。 |
| 错误码→中文文案 / 标题映射 | `apps/web/src/lib/api/creation-transport.ts`（`localEditNotResolvedCode`、`localEditValidationMessages`、`creationPlanErrorTitles`） | 错误码是程序协议，文案是展示层字典，不是意图识别。**保留**。 |
| 状态枚举/策略表 | `apps/api/app/creation/editing/fixed_edit_policy.py`（`EXACT_EDIT_POLICY`）、各 `operation_type` 枚举、`bound_commands._caption` 的 `中文→zh-CN / 英文→en-US` | 有明确依据的固定选项/有限语言支持，属于校验与协议。**保留**（若未来要支持更多语言再扩）。 |
| 质量检查不造假 | `apps/api/app/quality_checks.py`（850–1110 行）"四类都量成且没检出问题才 clean，任何一类量不成就是 unavailable、is_clean False"；`engine="ffmpeg/pos..."` | 显式区分"不可用"与"通过"，无假成功。**保留**。 |
| 进度/耗时诚实为空 | `apps/api/app/job_progress.py`、`task_observation.py`：`wait_estimate_seconds=None`、`processing_estimate_seconds=None`，缺失能力标 unavailable | 不编造百分比和倒计时。**保留**。 |
| 平台能力自称未验证 | `platform_auth/capabilities.py` 的 `verified=False/status="candidate_unverified"` | 字段本身是诚实的（问题是消费方没看它，见发现 5），**保留该字段并让它生效**。 |
| 设置页占位路径 | `apps/web/src/app/settings/page.tsx` 第 246–403 行 `/Users/you/...`、`/Volumes/External/...` | 仅是输入框 placeholder 示例，不会被保存。**保留**。 |
| 敏感信息脱敏正则 | `apps/api/app/public_failure.py` 第 12–14 行、`main.py:3575`、`assistant/stream_response.py:39` | 安全脱敏，正则合理。**保留**。 |
| 渲染/编码边界常量（采样率、LUFS 目标默认、帧率、数值容差等） | 如 `audio_timeline.py:323` 的 `-16`、`visual_effects.py` 的默认步长 | 若定位为"默认参数"，可保留；但需接受"换词不认"是已知限制，且不应继续新增词表（见发现 11）。 |
| 模型预算可被覆盖 | `config.py:64` 注释与第 437/644 行 | 存在管理员覆盖通道；因此发现 6 的重点是"默认值过期/前端预填/模型名白名单"，不是"不允许可覆盖默认"。 |

---

## 5. 没查到的范围（明确说明）

以下区域本次**没有**逐行或动态审查，报告不覆盖其结论，不能视为"没问题"：

1. `apps/api/app` 其余体量较大的文件：`creation_execution.py`（约 4562 行）、`montage.py`（约 2635 行）、`task_audio.py`、`avatar_lipsync.py` 的渲染实现、`device_*`、`automation_*`、`media_*`（除已提文件外）、`platform_*` 其余文件、`model_usage.py`、`model_budget.py`、`preflight.py`、`knowledge_web.py`、`source_*` 仓储/路由、`main.py` 其余大量路由。
2. `apps/api/app/assistant/` 其余文件（除已提的 `task_turn_use_case.py`、`local_edit.py`、`local_edit_completion.py`、`subtitle_completion.py`、`edit_evidence.py`、`goal_continuation.py`、`runtime_checks.py`、`provider_catalog.py`、`projection.py` 外），包括 `inputs.py`、`stream_response.py` 其余逻辑等。
3. `apps/web/src` 大部分组件：`VisualEffectsInspector`、`VideoEditor`、`AssistantConversationPanel`、`TemplateLibraryWorkspace`、`PublishingWorkspace` 其余部分、其他 settings 子页等，只做了定向 grep。
4. `apps/desktop` 只抽查了 `runtime/` 的少量文件；`apps/mobile/lib` 只扫了硬编码地址/假数据关键词；`scripts/yaohe*` 只扫了端点/路径关键词；未逐行读。
5. `apps/api/agent_runtime/prompts/*`、`skills/*` 正文与 `apps/api/agent_tools` 其余文件：只按"中文正则/关键词"扫过，未逐条审 prompt 里的示例是否被程序当规则解析。
6. `apps/api/tests`（只抽查了 `test_api_contract.py`）、数据库迁移 SQL、`docs/` 既有文档与 `DESIGN.md` 未做与代码一致性的系统比对。
7. 未运行任何测试、服务、浏览器或发布流程：因此"正式路径是否走到"全部是**静态调用链推断**（除已标实证的接线读取之外），"具体输入会失败"也全部是**按正则推演**，未经运行验证。
8. 未审查 `git` 历史中更早的提交（仅抽查了与上述解析文件相关的 `-S` 命中与 2026-12-21 起的提交）。

---

## 6. 需要你拍板的问题（写完后停下，等你确认再修改）

1. **方向取舍**：AGENTS.md 第 85/106 行禁止继续叠中文正则，但正式主路径（`local_edit` + `/edit-preview` + 无模型 `local_only` 模式）目前就靠它们。是先做一条"模型结构化解析"试点并清理正则，还是继续以正则兜底（如果继续，规范条文与现状需要二选一，不能一边禁止一边继续加）？
2. **`local_only`（无模型连接时的本地编辑）的定位**：它是必须保留的产品能力，还是临时兜底？若是长期能力，它是不可能覆盖任意自然语言的，需明确"只支持按钮/菜单"还是"允许有限句式并告知限制"。
3. **节奏**：发现 1/2 属高风险大改，建议先修小而确定的发现（8 删除模板生成器、9 统一能力清单、5 让 `verified` 生效、10 错误码替代中文分支、7 雷达解析），再单独排期动编辑主路径。是否按这个顺序？
4. **默认值口径**：`config.py` 的费用费率表、默认 DeepSeek 地址/模型、`watcha.cn` 默认源，是保留为本机开发默认，还是全部改为"未配置即不启用/要求首次配置"？
5. **抖音发布**：在真正验收通过前，是把抖音改为 `browser_publish=False`（彻底禁掉入口），还是加一个仅内部可见的实验开关？

（本报告结束。按要求：只审查、未修改任何代码和配置，唯一新增的是本文件；不会用新的清单或正则去修旧的清单。）
