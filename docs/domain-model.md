# 领域模型

本文件定义 AI 视频日记的业务对象、关系、状态和不变量。跨对象的数据分层、字段分类、证据、索引和生命周期见[数据治理总览](data-governance.md)；界面文案以 DESIGN.md 为准，模块责任以 system-architecture.md 为准，产品范围以 product-requirements.md 为准。

手机配对与成员邀请是不同动作：已有成员连接自己的手机，只建立当前正式身份到同一设备和已授权工作区的连接，不创建新成员或空间、不增加名额。短期手机配对凭证仅保存摘要，绑定签发成员、设备、空间与到期/撤销/接受状态；接受时重新验证相同账号与当前权限，不能用二维码替代登录。新成员加入继续使用已有设备邀请规则。协议归[架构§5.1.1](system-architecture.md#511-手机联动的共同接收与回读)。

## 1. 聚合边界

Workspace 是顶层隔离边界。知识、来源、素材、人物、声音、任务、模型配置、模板、自动任务和产物都必须归属一个明确 Workspace。

CreationTask 是单条视频生产的唯一业务聚合根。Conversation 是用户表达目标、追加要求和局部修改的主要入口，Plan 是当前可执行选择，CreationRequest 只保存批量或共同目标，Job 保存确定性执行，TimelineVersion 保存作品版本。它们都通过 task_id、conversation_id、request_id 和 version 关联，不建立第二套文案、时间线、产物或完成状态。选题、文案、配音、时间线、字幕、封面、输出和发布状态都通过 task_id 关联到同一条任务，不得再以 Episode、Batch、聊天记录、localStorage 或内存对象建立并行事实源。

## 2. 内容与来源

### 2.1 KnowledgeItem

用户已有或主动确认保存的知识内容。

关键字段：

- id、workspace_id、title、content_type；
- body_ref 或 file_ref；
- source_ref、source_version；
- use_state；
- version、created_at、updated_at。

人工修改资料标题或正文创建同一条目的新版本，按修改时的当前版本比较后原子保存；旧正文、解析定位、来源与固定引用保留。修改者必须是该资料在原工作区的所有者，跨空间读取授权不包含修改权。新正文使用既有文字解析形成自己的段落与参数定位，不把原文件页码当作修改后正文的证据；来源文件与抓取记录仍可追溯。模型摘要没有真实结果时不显示可编辑的假摘要。

“用于新任务”只建立待确认的资料ID及明确版本输入；预检和创建均重新检查当前读取许可及使用状态，历史版本不得自动升级。新方案中同一条资料只保留一个版本，使用选定版本的标题与正文出处。允许参考但禁止自动使用的资料可由用户明确选择用于手动任务，定时执行仍不得纳入。

知识/文案检索分块与向量是派生索引，绑定原对象、版本/内容摘要、结构定位、模型身份和索引修订；不成为新的事实资料库。文案风格相近不能提供产品事实证据，用户偏好不与知识合成一份提示词。资料更新、人工纠正、撤权与排除使新召回重新核验；旧任务保留其原版本关系，不借旧索引恢复失去的权限。

### 2.2 SourceConnector

外部内容来源的连接配置，例如网站、RSS、Product Hunt、YouTube、B 站、抖音或小红书。

关键字段：

- id、workspace_id、connector_type、display_name；
- connection_state、schedule_policy；
- capability_state、last_sync_at；
- config_ref。

账号凭据只保存安全引用，不进入普通领域字段。

### 2.3 SourceItem

某个来源在某次抓取中获得的原始条目。

关键字段：

- id、workspace_id、connector_id；
- external_id、canonical_url；
- content_type、raw_ref；
- fetched_at、source_version；
- use_state、saved_knowledge_item_id。

SourceItem 可以被确认保存为 KnowledgeItem，也可以把媒体部分登记为 MediaAsset；两种转换都必须保留来源关系。

### 2.4 ContentUseState

用户给入当前 Workspace 的内容默认是 available。可选限制状态为：

- available：可用于当前工作区的人工和自动创作；
- reference_only：只可用于理解和事实参考，不直接进入成片；
- excluded：不得进入检索、生成或成片；
- not_for_automation：可由用户明确选择用于人工创作，不进入自动选片候选（含定时任务）；不自动移除已有时间线引用；
- not_for_publish：可制作预览，不可进入发布产物。

这些状态由用户或明确的导入规则设置。模型可以提示风险，但不得自行把 available 降级、升级或绕过限制。

内容来源与版本是追溯字段，不是默认要求用户填写的逐条权利证明。

检索、选材预检和制作采用对同一对象、版本及用途复用同一资格含义；人工、自动、参考和发布用途的差异必须显式传递，不由入口各自附加审核门。资格结果区分未发现、不可读、处理中、用途受限和输入已变化；只对当前身份可读取的对象解释具体原因。raw 不自动等于禁止使用，也不允许为修复检索把存量 raw 批量改成 approved。

## 3. 素材

### 3.1 MediaAsset

用户导入、来源转换或生成流程产生的媒体资产。

关键字段：

- id、workspace_id、media_type；
- original_ref、proxy_ref；
- duration、width、height、codec；
- source_ref、use_state；
- analysis_state、review_state；
- created_at、updated_at。

原始资产不可变。转码、裁剪、抽帧和生成结果必须创建派生产物，不覆盖 original_ref。

### 3.1a DiscoveryCandidate

素材扫描候选是发现记录，尚不是 MediaAsset。记录所属成员/工作区、扫描会话、可信本地文件引用、类型与基础元数据、排除/选择及接收状态；不进入创作检索或自动选片。扫描范围与排除项属于发现设置，接收成功才建立资产及来源关联；重复扫描或重复提交回读同一接收结果，不重复建库。取消扫描不删除原件或已入库资产，失效文件引用不能静默改绑。

### 3.2 Clip

MediaAsset 中可独立检索、预览和使用的时间片段。

关键字段：

- id、asset_id、start_ms、end_ms；
- transcript_ref、speaker_ref；
- system_tags、user_tags；
- quality_score、confidence；
- review_state。

转写证据沿Clip/分析记录关联原资产、源时间范围、模型/分析版本、文字纠正及实际时间粒度；句级范围不能声明为逐词精确边界。局部对齐属于可重建派生证据，不能覆盖原片或伪造听到的文字。重说候选可跨镜头或资产，通过明确版本引用组合；取舍与理由属于本次任务的编辑决定，不回写成素材的永久优劣标签。实际保留/删除区间及其源时间到作品时间映射沿既有编辑操作与TimelineVersion记录，仍按第6.2节处理采用、冲突和局部撤销，不另建口播时间线。

### 3.3 标签与使用记录

首页素材标签数量按 MediaAsset 去重：取该素材的资产用户标签与片段系统/用户标签，同名标签在同一素材内只计一次。点击标签使用相同标签集合的精确匹配，并在服务端分页前筛选；片段数量保留其原语义，不作为素材数量。统计与详情限定当前工作区的现有可读范围，不扩展成员可见性。

- SystemTag：模型或规则产生的主体、人物、产品、场景、动作、物体、画幅和质量标签。
- UserTag：用户创建或修正的标签。
- SuggestedTag：助手基于片段观察或明确保存的用户习惯提出的候选，保存建议理由与适用对象；未采纳不写入UserTag，也不改变素材事实。自动标签保持观察来源，人工纠正与人工标签不被重分析覆盖。
- TagFolder：用户管理标签的分组。
- UsageRecord：记录素材或片段被哪条任务、哪个时间线版本、以什么用途使用。

系统分析不等于用户确认，但 review_state 不构成全部自动分析素材的统一使用门槛。低置信分类、关键事实疑点和素材缺口记录为待解决证据；Agent按委托补证据、检查或更换候选，无法自主解决的关键取舍沿产品澄清边界处理，不以低置信本身设置全局人工门。使用范围始终以 ContentUseState 为准。UserTag 和人工事实纠正保留对象与时间范围，再分析只能替换系统结果，不能清除人工结果。

分析证据必须保留来源模态、原资产时间区间、分析模型/规则版本与用户纠正来源，区分观察与推断。明确修改片段用途时，仅同步由该用途字段派生的用途标签；普通说明编辑不重算或清空画面识别标签、转写和用户标签。用户素材事实纠正不得被重新分析覆盖；任务内偏好与工作区长期偏好分开，偏好可取消且不能覆盖内容使用限制。具体持久化扩展沿既有 Repository 和版本迁移，不创建旁路素材库。

### 3.4 BusinessObject 与素材关联

BusinessObject表达工作区内企业对象及其可扩展属性，不以行业枚举限定类型。对象保留稳定身份、名称/别称、说明、来源版本和确认状态；行为、场景及对象间关系保留相应依据及适用范围。人物业务对象与PersonProfile的出镜/声音用途分开，不因名称关联授予生成权限。素材关联固定原素材/片段、源时间范围、观察版本和业务对象；观察、候选解释、确认事实及创作用途分别记录，不能互为证据。

确认或纠正保存来源用户/资料、被纠正版本、适用对象与范围、替代/撤销关系；重分析不得覆盖人工确认。跨任务读取有效版本并登记引用，纠正后通过使用关系定位受影响任务，由实际依赖决定提示或重算；不静默沿用旧结论、不全量重做，也不把一个镜头的确认传播到全部相似画面。对标研究成果与企业事实、作品临时要求分属不同来源和用途。

## 4. 人物、声音与语言

### 4.1 PersonProfile

可在任务中选择的人物形象档案。

关键字段：

- id、workspace_id、display_name；
- version、reference_asset_ids；
- supported_shots、supported_backgrounds；
- use_state、capability_state。

用户导入的人物参考默认可用于当前工作区，不要求每个版本重复填写权利人和证明。用户设置的 use_state 必须被任务遵守。

参考绑定稳定素材及可选片段/起止范围，来源、版本和成员可读范围须能回查；重开预览定位该版本参考，不依赖当前列表的第一页。有效参考登记与口型生成分开，模型缺失只阻断生成。

### 4.2 VoiceProfile

可用于配音或人物口型的声音档案。

关键字段：

- id、workspace_id、display_name；
- version、reference_audio_ref、reference_text；
- languages、pronunciation_dictionary_id；
- model_ref、use_state、capability_state。

声音可独立登记、命名、保存版本并用于旁白，人物关联是可选关系。参考可来自合法音频输入或已有视频的明确声音范围，保留来源及派生产物关系；参考已保存不等于已克隆。未配置生成模型仍可保存有效参考，生成时重新检查真实模型、媒体和使用条件。默认声音绑定同一版本化VoiceProfile，设置、人物声音页和任务不各自维护可写声音对象。

尚未转写或补齐逐字文字时，可先登记有效声音参考，参考文字允许随后补齐；保存不能声称转写或声音克隆完成。实际生成引擎需要参考文字时，缺少对应文字必须明确阻断生成并提供补齐入口，不调用模型。

声音克隆必须使用真实参考音频和已配置模型。模型或运行环境缺失时返回明确不可用状态，不得回退到系统声音、静音或伪造音频。

声音采样任务记录用途、朗读文本与版本、采样成员/工作区、来源设备、实际音频引用及传输/检查结果。电脑和手机提交同一任务时沿同一对象身份对账；离线录音可以是待发送输入，未被主机完整接收不得创建可用的 VoiceProfile。样本、声音模型结果及试听分别拥有实际状态，制作声音失败不删除样本。用于本条视频的录音沿 Narration 来源记录，不因相同文件自动创建或替换声音档案。

### 4.3 PronunciationEntry

特定词语在语言、人物或声音版本下的发音规则。

当前本地声音路径以普通文字的朗读替换表达规则，不声明支持任意音标或引擎原生音素。仅改送入声音模型的朗读文字，已采用文案、字幕和声音参考逐字稿保持原文；生成身份保留所用规则版本。相同词语按任务、人物、工作区的具体范围优先，同范围同语言出现冲突须明确拒绝；一次替换不再次处理替换结果。模型的实际发音效果需试听核验。

### 4.4 ExternalConsent

只有发生云端数据外发、平台账号连接、平台发布或其他需要确认的外部副作用时，才记录对应确认。它不是媒体、人物或声音默认可用性的前置对象；客户自备模型连接遵循[产品第2.6节](product-requirements.md#26-本地优先与用户控制)。

### 4.5 CreatorProfile 与长期偏好

创作者表达档案与出镜 PersonProfile 分开。沿现有 CreatorProfile 保存当前 Workspace 内可信用户的常用表达、禁用词与明确风格偏好；用户归属由服务端身份确定，同一空间的不同成员不共用私人档案。档案修订号用于并发更新，用户可以查看、修改或忘记偏好。

明确保存的偏好可以进入新对话和重启后的上下文；一次任务要求不自动成为长期偏好。助手推测与历史使用频率只能形成待采纳建议，不直接改写档案。经助手保存的偏好保留当前用户指令/轮次来源，来源不授予业务工具或外发权限。现有无成员归属的历史档案保留原数据，只能在原受控诊断范围读取，不因新成员加入自动分配或公开。

数据库是档案事实源，user.md 可作为受控可读投影或显式导入格式，不与数据库并行写入。每轮读取当前修订和必要字段，当前明确要求优先于适用默认值；会话摘要和跨任务偏好分别管理，记忆不成为任务完成证据。

任务档案、企业业务知识、用户长期偏好、制作经验是不同用途的信息。任务档案从提交起记录需求、方案、决定、实际操作、成果、用量与未解决事项，是恢复依据；归档不要求新增长期偏好。企业知识沿§3.4及KnowledgeItem，偏好沿CreatorProfile，经验保存适用条件和证据，候选不得自动成为通用规则或执行Skill。索引、插件文件和会话摘要仅作有来源的投影，不能另作可独立修改的权威。检索按当前任务取相关内容并可回查；纠正、失效或忘记须使相关索引、摘要及后续引用同步失效或更新，保留必要历史档案不等于继续采用被否定内容。记忆不授予新执行权限。

## 5. 制作方案与任务

### 5.1 Plan

由用户目标和当前 Workspace 状态编译出的可执行制作方案。

关键字段：

- id、workspace_id、goal；
- content_type、audience、language；
- duration_target、aspect_ratio、target_platforms；
- knowledge_refs、source_refs、asset_refs；
- person_profile_ref、voice_profile_ref；
- topic_strategy、script_style、visual_strategy；
- presenter_share_target（制作方案六档 0%、20%、40%、60%、80%、100% 的露脸时长目标；无明确人物需求的产品介绍默认0%，其他情况依产品规则）；
- lipsync_quality（口型质量/速度意图；具体后端、默认值及历史值迁移归执行适配，不把某个模型名定义为领域档位。PersonRender保存实际model_id、版本及执行参数，与音频、人物和版本共同决定缓存身份；质量标签相同不代表结果可复用）；
- subtitle_strategy、cover_strategy；
- confirmation_points、blocking_conditions；
- status、version。

Plan 必须引用真实可用对象。按本次委托范围系统采用或由用户明确采用后创建或推进 CreationTask；采用对象、版本、操作者和授权来源持久记录，系统采用不伪造人工确认。
原视频接续的 Plan 保存明确的源媒体选择：资产及修订、逻辑媒体引用、源区间、画幅与是否保留原声。它直接建立引用原片的镜头和 `original` 音轨，沿同一 CreationTask 与 TimelineVersion 编辑和输出；未产生文案或配音时，Script 与 Narration 引用保持空值，不建立占位文案、静音配音或虚构分析片段。该方式不依赖选题、知识库、声音档案或生成配音；实际源文件、当前使用限制、成员授权和输出校验仍是必要条件。已有任务的后续修改继续使用原任务，不因选择原片输入而重建作品。
对按证据片段采用原片的作品，原作品所有者可按素材复核重新登记的文件。复核须以采用时该片段所属分析记录的原文件指纹和 SHA-256 核实当前文件，并重验当前可读性、自动使用权限、片段版本及原声与画面范围。一次复核更新本作品中该素材的全部绑定并保存回执，保留原采用记录和时间线历史。
露脸占比是视觉策略约束，不是独立时间线或已完成口型的证明。StoryBoard/TimelineVersion 从实际片段起止时间计算露脸占比；人物片段只可引用与当前配音版本匹配的 PersonRender 或保留原声同步的原片。补充素材片段继续引用原素材并共享配音轨。目标与实际不同须保留原因，不能把无口型的人物画面计作已同步出镜。

### 5.1a CreationRequest

一次用户创作请求保存goal、target_count、output_relation（不同主题/同主题版本/系列分集）、当前成员与Workspace、素材范围、共同要求、逐条目标、澄清状态和采用/授权身份。缺少重要决定时保持待澄清，不以模型猜测建立生产任务。item只在实际展开的有限窗口中产生，按稳定序号关联独立Plan和CreationTask；每条生产Plan以一条视频为目标。target_count为总目标，未展开数量不是已有任务；规划窗口、分页和运行并发独立有界，不分配与目标总数等长的模型输入或任务数组。请求只聚合子任务的真实状态，不另存文案、时间线或成片作为竞争事实源。总目标授权、窗口采用与执行授权分别绑定对应实际对象；有限窗口的事务性展开和稳定请求身份防止部分创建及重复确认；旧多条Plan不因读取自动拆分或生成。

每条交付item可携带明确语言、声音、字幕、画幅、时长及范围覆盖项，并关联自己的Plan和CreationTask；未给出的字段才继承共同要求。中文/英文版本不以目标字符串或同一语言字段猜测区分。共用来源不意味着共用可变Script/Timeline。父请求聚合每条真实状态，一条成功不能结算整组成功。

创作授权沿既有请求/任务保存意图（目标委托、讨论草稿、按定稿制作）、用户输入来源、允许采用/修改的范围、固定正文/受保护对象、费用约束与修订。人工采用和委托下系统采用均引用实际Plan/Script版本；只讨论不产生制作授权。收回或改变范围影响尚未执行的命令，已完成结果保留历史；不能由聊天摘要重新推导授权。这里定义语义，不声明新增字段已经迁移。

全托管、约定节点等待和人工接管沿上述范围与修订表达，采用版本、用户锁定内容和待处理输入保留各自含义；改变协作方式不自动新建CreationRequest或CreationTask。等待用户采用、等待媒体作业及执行失败是不同事实，不能统一记为“待确认”。

CreationRequest的修订与窗口采用分别有版本意义：读取返回当前请求、窗口、逐条要求和可执行阻断；修订显式比较期望版本并保存实际新要求，重规划使用该修订重新编译候选；采用绑定实际窗口及其输入摘要。未采用的候选不得覆盖已创建任务，重复相同采用回读原任务。影响采用的依赖是实际采用的源/档案/能力版本及当前授权；候选库增减和无关模型状态不天然成为该作品依赖。

总成片时长、规划窗口大小和执行单元工作量是不同量。30秒和3000分钟共享同一对象关系；执行单元可以是资料检索、文案段、配音段、镜头处理或组装，不等同于固定时长子视频。长作品仍属于原CreationTask及TimelineVersion；分段输出/检查点通过既有作业和产物依赖关联源版本、全片时间区间、参数与执行版本，不另建第二份任务或时间线。段成功仅说明该段有效；所有必需段、跨段边界及最终组装验证通过才形成可用整片。

### 5.1b 任务范围授权

任务授权是原CreationRequest/CreationTask的执行依据，绑定可信设备、账号、workspace、目标修订、允许操作及资源范围，记录签发/核验时间、到期时间和明确撤销事实；派生任务与产物可追溯到原授权。不另建创作目标、业务队列或完成状态，亦不同于占用硬件的设备许可。授权的期限、续期与访问规则唯一见[认证§5](auth-workspace-boundary.md#5-后台任务)。

授权有效、已过期、明确撤销与远程核查暂不可用是不同事实；后者不能覆盖仍有效的授权或伪造续期。调用方不能用修改目标、切换登录身份、重启或旧回执改变授权范围与期限。等待续期和应用退出沿原作业保存可恢复中断，已完成单元保留；恢复从原对象核验，不由聊天摘要重新生成授权。

### 5.2 CreationTask

视频生产全过程的唯一聚合根。

关键字段：

- id、workspace_id、plan_id、title；
- stage、stage_state、status；
- current_topic_id、current_script_id；
- current_narration_id、current_timeline_version_id；
- output_refs、blocking_issue；
- created_at、updated_at。

`stage` 是内部能力类别和恢复定位字段，不是用户流程、Agent 角色或固定执行顺序：

1. preparation：资料准备；
2. topic：选题；
3. script：文案；
4. narration：配音；
5. person_lipsync：人物与口型；
6. montage：视频剪辑；
7. subtitle_cover：字幕与封面；
8. review_output：检查与输出；
9. publish_analytics：发布与数据。

每个能力类别的状态为：

- not_started；
- working；
- waiting_user；
- blocked；
- ready；
- completed；
- skipped。

`skipped` 必须记录不适用原因；`blocked` 必须记录原因、影响和修复动作。调度依据当前目标、证据、输入版本、能力和实际结果，可跳过、并行、回读或局部重算；只有真实依赖、授权、资源或用户决定才能阻止动作。界面显示当前动作和结果，不要求用户按 `stage` 顺序导航。

连续制作沿同一任务记录文案版本、要求采用和开始意图；采用方案不能替代保存实际Script的采用记录，后者可以来自人工定稿或已委托范围的系统采用。内部动作与恢复读取持久化状态及有效产物，重复开始不重复生成同一作业。用户变更文案后旧的采用范围和相关下游结果按依赖失效；应用重启不得以失去会话内存为由重建另一任务。发布确认仍独立保留。粗剪是同一任务中的可播放产物与时间线版本，不另建草稿任务库；质量/用途标记区分粗剪、局部预览与最终输出，不以产物存在代表全部检查完成。用户从“新建视频”进入时先建立可持续的 Conversation 和空作品上下文，目标、引用和需要的参数在对话中逐步形成，不要求先填写统一创建表单。

### 5.3 Topic 与 Script

Topic 保存候选标题、核心判断、目标受众、事实引用和确认状态。

Script 保存结构化文案和段落及实际采用版本。每个 ScriptSegment 有稳定 id，并记录正文、事实引用、预计时长、说话人和采用状态；已定稿正文、朗读替换文本与字幕显示分别有明确派生关系。局部编辑依赖稳定段落 id，不以纯文本位置作为唯一定位。

### 5.4 Narration

Narration 关联一个已采用的 Script 版本。NarrationSegment 与 ScriptSegment 一一或多对一对应，记录音频引用、真实时长、语言和处理状态；来源在现有 Narration 事实中明确区分 `generated`（生成配音）与 `recorded`（已明确采用的任务录音），不建立第二套任务或时间线事实源。

NarrationSegment 的真实时间与 ScriptSegment 身份可用于定位叙事区间；字幕显示 cue 和镜头各自持有时间范围，不要求一一对应。自动分镜与局部重配音的映射规则见[产品制作方案](product-requirements.md#8-制作方案与模型)。

`generated` 关联 VoiceProfile 版本与实际模型运行，既有生成记录保持该语义。`recorded` 关联同一工作区、同一任务的 `task_recording` Artifact/Transform、源引用与内容摘要，以及用户明确选定的当前 ScriptSegment；VoiceProfile 和模型可为空，不冒称声音克隆或模型生成。未知来源不得按录音或生成成功处理。

保存录音与采用录音是两个动作。保存只产生录音资产；明确采用才提交当前文案版本绑定的 Narration/段落事实，并沿现有连续制作进入故事板。首次采用不依赖一个尚不存在的故事板。录音真实时长决定对应段落时长；没有明确分段映射时不能按文字或总时长猜测切分。文案、源文件或采用范围变化时，相关下游按现有版本依赖失效，未受影响结果保留。

纯素材渲染读取并核验真实录音输入，不强制录音伪装成某个克隆声音。人物口型仍按既有人物、声音授权与身份匹配契约核验；录音采用不扩大口型模型支持或授予人物/声音使用权，缺少该链所需依赖时明确阻断。

## 6. 时间线与产物

### 6.1 Timeline

Timeline 是成片编辑的逻辑时间线，包含视频、人物、配音、音乐、字幕、图片和图形轨道。

### 6.2 TimelineVersion

每次有效的直接编辑或必要提案采用创建一个不可变 TimelineVersion；明确自然语言与普通控件直接提交确定性命令，不以面向用户的提案确认为前提。草稿仍由CreationTask及其当前版本持久化，不新增聊天或内存事实源。

关键字段：

- id、task_id、parent_version_id；
- edit_operation_ids；
- track_snapshot_ref；
- invalidated_artifact_refs；
- preview_output_ref、created_at。

CreationTask指向当前采用版本，历史版本不可覆盖。撤销以一次EditOperation及其实际依赖为范围，在当前有效成果上应用反向变更并形成新版本，恢复正文、音频、字幕、画面和采用关系；保留无关片段后来完成的有效成果，包括后来由用户或Agent提交的无关编辑。用户指定较早修改时绑定该原操作，不能暗换为最近一次编辑；未指定时沿既有历史顺序选择；请求携带用户所见版本时，须核对该版本仍为当前版本，变化则拒绝本次选择，不能改为撤销用户尚未看到的新操作。此默认选择约束不替代指定原操作的实际依赖校验。整片旧快照仅在证明没有无关后续变化时可作为恢复结果。重做基于对应撤销记录及当前依赖重新核验；新的相关编辑或依赖变化可能使旧重做失效，无关生产成果发布不应机械使其失效。判断冲突须比较目标内容与真正依赖版本，不能只比整片HEAD，也不能只比片段编号。

修改的基础版本来自用户所见对象或实际读取结果，不能为使请求通过而静默改绑最新版本。目标及真实依赖未变化时允许在当前成果上提交；目标或依赖变化时先重读并判断原意是否仍适用。版本校验、采用与撤销沿所属业务用例执行，不委托模型维护跨对象一致性。

### 6.3 TimelineItem

时间线中的最小可编辑对象。它引用 Clip、NarrationSegment、SubtitleCue、PersonRender、CoverAsset 或其他派生产物，并记录起止时间、裁切、布局、音量和效果参数。

音轨中的片段引用实际音频产物，分别保存源区间和时间线区间、轨道关联、音量/效果参数及关键点。波形是源音频的可重建派生数据，不是音轨事实源。片段重排、删除、变速及转场必须明确关联对象和时间变换；字幕与口型不能沿用已失效的声音时轴。预览、混音和最终渲染读取同一 TimelineVersion。关联变速以原音频引用、源区间和版本化速度/时间变换表达草稿，不以提前生成的新音频引用作为编辑前提；明确试听或渲染时才物化处理结果。真实时长、音量包络与关联字幕读取该变换，撤销恢复同一组源区间和变换。

人物口型镜头排序的默认联动遵循 [产品精确编辑规则](product-requirements.md#93-精确编辑)。来源引用用于识别关联配音及字幕，不能仅按移动后时间重叠自动改绑到另一句；镜头、关联音频源区间与字幕显示区间在同一 TimelineVersion 中记录变换，确认和撤销读取同一组关联。

时间变化中的画面效果须保留自身时钟：分割截取原效果进度，关联变速同步改变其推进速度，不在新接缝重新开始；明确修改效果参数时才以当前片段重新建立该效果范围。效果时钟与片段一同版本化，撤销恢复二者。

片段入出点属于源区间，双边裁剪改变片段占用；滑动源选段保持时间线区间；波纹动作按明确的目标轨道与关联规则移动后续内容。轨道锁定、音画关联、关键帧插值及时间变换是版本化编辑契约，播放器不自行推断；监听独听、播放头、缩放和临时拖动属于视图/监听状态，不能误入最终混音。代理与预览保存原件、源范围、时间线版本和变换映射，不成为第二份编辑事实源。

视频轨以稳定 ID 随时间线版本保存，轨道数组由底向顶排列。历史镜头默认位于 V1。两轨重叠时取最上方可见镜头，没有可见镜头的区间输出黑底；隐藏画面保留音频。轨道锁定阻止修改本轨镜头、移入镜头及变更叠放位置。一个视频片段可关联多个时间区间相交的音频片段，每个音频片段只归属一个视频片段。移动镜头时，关联声音在同一事务内移动相同毫秒数；解除关联后各自保留原位置。移动须在作品时长内且目标视频轨有足够空位。

### 6.4 Subtitle、Cover 与 PlatformVariant

- SubtitleTrack：语言、样式和 SubtitleCue 集合；
- SubtitleCue：文本、起止时间、说话人和强调标记；
- CoverAsset：封面图、标题、安全区和生成来源；
- PlatformVariant：基于同一任务输出的画幅、码率、字幕和发布文案变体。

用户仅调整中文字幕条目的时间且正文不变时，通过明确的来源关联同步对应英文字幕时间，保留译文正文；来源关联缺失或有歧义时拒绝猜测并提示检查。两轨修改在同一 TimelineVersion 中确认和撤销，不改变配音内容。此规则不将中文正文修改自动解释为译文仍然有效。

按配音校准字幕只调整显示时间，不以识别结果替换已确认正文。明确校准双语时，先对齐原语言字幕，再通过译文与原句的来源关联同步译文时间；现有译文条目的来源关联缺失或有歧义时不得猜测。普通校准直接保存两轨到同一 TimelineVersion 并支持撤销，保留语言显示开关。

## 7. 自然语言编辑

### 7.1 EditIntent

用户自然语言经过理解后形成的结构化意图。

关键字段：

- id、task_id、raw_command；
- context_stage、selected_object_refs、playhead_ms；
- intent_type、scope；
- constraints、confidence；
- status。

典型 intent_type 包括：

- update_script；
- replace_visual；
- trim_or_reorder；
- regenerate_narration；
- update_subtitle；
- change_person；
- change_style；
- change_duration_or_format。

### 7.2 EditProposal

EditIntent 在需要澄清、扩大范围或用户要求先看方案时形成的提案；明确可撤销指令无需先创建待用户采用的提案。提案必须说明：

- 系统理解的动作；
- 目标对象和时间范围；
- 计划写入的类型化操作；
- 将失效或重新生成的依赖；
- 可预览差异；
- 是否产生外部副作用。

提案状态为 proposed、needs_scope、confirmed、rejected 或 expired。

### 7.3 EditOperation

由明确自然语言指令、普通精确控件或按有效委托采用提案提交的确定性领域操作，例如 ReplaceClip、UpdateScriptSegment、RegenerateNarrationSegment、UpdateSubtitleCue、ChangeCrop 或 ReorderTimelineItems。

跨对象复合修改在同一基础版本上完整编译，明确指令直接提交；仅需要用户决定时先形成提案。提交时原子写入一个新版本；任一子操作失败不得保留部分修改，撤销恢复整组变更。

ChangeClipSpeed 设置画面的绝对播放速度，保留镜头占用时长、已有声音与字幕。速度表示每一秒时间轴消耗的源素材秒数：源区间时长＝时间轴时长×playback_rate；2.5秒镜头设0.7倍需要1.75秒源区间。当前选取的源区间不是全部可用素材范围，后者须按实际授权来源校验。ChangeLinkedSpeed 则以相对当前速度的倍率联动镜头、声音、字幕和后续时间轴，占用时长除以该倍率；两种动作的倍率语义不能混用。

模型及其编排程序产生或修正类型化 EditIntent、必要的 EditProposal 及操作候选，不绕过领域校验直接修改时间线。程序与扩展的执行责任见[架构编辑边界](system-architecture.md#38-editcompiler)；派生产物经已有来源对象与引用解析后才能进入镜头、音轨或图形，ArtifactRecord 的存在不自动证明其可编辑性。

直接编辑与提案采用均绑定可信请求身份、基础版本与输入摘要；必要确认记录绑定实际范围，不能以模型自报授权代替。相同请求回读原 EditOperation、结果版本或媒体作业；同一身份的不同输入拒绝。回执丢失后先查询原结果，不通过换绑当前版本或再次执行恢复。

### 7.4 编辑状态机

明确指令：interpreted → validated → applied。需要决定时：interpreted → needs_scope / proposed → confirmed → validated → applied。validated 是领域校验步骤，不要求新增持久状态枚举。

confirmed 表示提案已按用户明确选择或有效委托被采用，持久记录实际采用者及授权来源；只有提案包含仍需用户决定的取舍时才等待用户。精确控件和明确指令直接提交 EditOperation，复用同一校验、依赖和撤销/重做。草稿版本提交与媒体作业的排队/运行/完成分开；后者按明确生成请求或已批准目标调度。确认边界见[产品编辑规则](product-requirements.md#23-自然语言与精确编辑共享同一事实源)。

异常分支为：

- needs_scope：范围不明确，等待用户补充或选择对象；
- failed：执行失败，保留旧时间线版本并记录修复动作；
- reverted：已通过新版本撤销。

### 7.5 对话会话与轮次

业务任务保存目的、约束、状态和成果；Conversation保存用户沟通、确认、草稿及回执；Pi Agent session保存某次推理协作上下文；Job保存具体执行。四者不机械一一对应：一个长任务可跨多次session和多个Job接续，会话压缩/结束不重建任务或清零消耗。业务任务仍由已有领域对象承载，不另建平行任务库。

独立目的、成果和生命周期的任务各有可区分的Conversation入口，绑定服务端核实的工作区和成员；作品的后续修改通常沿原任务。页面浏览和对象引用不切换对话，明确切换业务任务时激活其对应对话；普通问答可以不绑定制作任务。历史范围会话保留可恢复，不删除或猜测重绑。每轮发送固定任务、对话、输入、引用范围及版本；后台事件按原绑定归属回填和唤醒，不取当前前台会话。内部抽帧/配音/渲染归入原任务进度，不各自创建用户对话。

通用执行从提交时即关联上述归属、任务工作目录、输入版本、进程/执行身份、临时文件和产物记录。任务私有工作文件与允许跨任务引用的资料分开；共享成果通过有权限、来源、版本和范围的引用复用，不复制全部聊天，也不转移任务目标控制权。取消任务不误停其他任务仍使用的共享作业。多session不意味着多模型实例并发，实际并发由设备调度决定。

未发送引用是当前会话的持久定位元数据，统一保存可选对象的类型、身份、父对象、版本及适用的源/时间线范围：素材/片段、镜头、配音、音轨、字幕、特效/图层、人物/声音、知识等，不以某几个页面各建一套引用结构；具有独立单调修订号。显式引用和取消均原子比较修订号，导航与整窗重开保留；新会话为空，恢复历史会话只恢复该会话的引用。定位不授予权限，发送与工具执行重新核验当前授权；版本过期不得自动改绑新版。素材工具写入须在Repository同一事务核验冻结的素材/片段更新时间，冲突不得保留部分写入。

作品可在采用前引用目录中已接通的固定版本贴纸。引用从目录核实资源身份、版本和出处，沿现有会话引用保存并随发送冻结；已发送的轮次保留原出处。目录引用只提供本轮上下文，正式采用仍走独立的编辑操作。

运行中追加输入持久绑定原会话、实际用户输入、目标/引用快照和顺序；接收、撤回、已消费、理解结果与业务生效分别记录。理解结果区分查询、澄清、候选尝试、有效修改、采用及独立新目标，不以收到消息自动增加作品要求版本。持久待处理输入可处于等待Agent；保存执行计划并真实入执行队列后才处于等待执行，媒体Job可以后建。有效修改关联原输入、目标对象、基础版本、要求修订及结果；候选保留独立采用关系，旧成果有效性与是否满足最新要求分别判断。执行到安全点再消费调整，不能追改已提交动作或用新选择改绑旧轮次；消费时重新检查版本与权限。

一次发送形成稳定轮次，用户消息、增量正文、受控工具事件和真实完成/失败/停止状态绑定该轮。未发送草稿独立于正在运行的轮次。Pi会话是执行上下文，应用会话索引与历史不得由任意路径或模型自定身份导入；新建、命名、恢复只操作当前成员有权访问的会话。

草稿写入按独立单调版本原子比较，不用会话updated_at或单个页面实例内存作为并发令牌。发送以客户端稳定请求身份原子消费对应草稿版本并建立唯一轮次；重复同身份不得重复工具动作。失败恢复仅能恢复尚未建立持久轮次且草稿版本未变化的原句，不覆盖后来编辑；冲突保留较新草稿，明确重试由用户发起。

已提交领域命令或制作作业继续由原对象记录事实；停止聊天不撤销这些事实。失败或停止保留已生成正文与可重试原句，不自动重试可能重复写入的命令。

已完成对话内容沿同一Script采用链保存，保留可信会话、轮次和正文摘要的来源引用，不另建文案事实库。讨论状态保存草稿；用户明确定稿绑定确切正文和实际版本；自主委托可在授权范围内系统采用并记录来源，不能标成人工审核。无任务时建立/采用真实Plan，已有主题不强制再次选题。用户本次明确提供的事实可作为有来源的任务输入，不必先建知识条目；模型回复本身不是事实证据，引用不得编造。

资料核查记录实际来源、版本和声明支持，字符串相符或模型判定不冒充人工审核；重要事实冲突、缺少执行必需内容或超出授权才进入必要决定，不为所有聊天定稿再设人工审核门。用户固定正文不能被核查或匹配素材静默改写，问题须定位到原句。写入核对当前Plan、适用Topic和草稿修订，等待期间来源、权限或内容变化则重新核验；已有稿只按明确替换范围修改，旧候选不得覆盖新编辑。固定请求身份的重复移交或方案创建回读同一结果；明确保存复用时，已采用文案通过现有ScriptLibrary保存并回查来源任务。

### 7.6 外部请求与业务回执

GUI、Pi、CLI、MCP和平台消息共用既有任务、输入与操作事实。可信适配器解析调用者、工作区、来源通道和原消息身份；请求绑定目标/引用、期望版本、实际指令、幂等身份及授权范围。平台身份字符串、任务名称或模型输出不产生成员资格。

每项有副作用操作保留可查询的原请求与结果关联，包括创建、采用、编辑、制作、取消及历史控制；协议消息ID与业务幂等身份分开。重复相同请求回读原结果，身份相同但内容不同明确冲突；结果未知先核对，不换ID重放。回执描述实际接收/运行/失败/完成、任务/作业/版本、可用动作、事件定位和受权结果引用，不在适配器里复制成功状态。

传输结束、消息回复失败与制作取消分别处理。平台回复有自身送达记录，重发回复不再次制作；导出产物和访问许可独立，不能把永久本地路径发给无权限远端。外部来源可关联持续会话，但每条命令仍绑定自己的作品，晚回包不写入新目标。

### 7.7 AgentRun、执行尝试、步骤与统一事件

`AgentRun` 是一次完整用户目标或自动任务目标的持久运行对象。它连接 Conversation、AutomationRun、CreationTask、JobRun、TimelineVersion、输出与用户决策，但不替代这些对象的事实源。Pi Agent session 只保存推理上下文，不能作为产品运行状态。

#### 7.7.1 AgentRun

AgentRun 至少保存以下字段：

- `id`、`workspace_id`、`kind`、`source`、`title`、`goal_summary`；
- `state`、`stage`、`progress`、`needs_user_action`、`waiting_reason`；
- `conversation_id`、`automation_id`、`automation_run_id`、`creation_request_id`、`creation_task_id`、`parent_run_id`；
- `idempotency_key`、`authorization_ref`、`current_attempt_id`、`current_step_id`、`current_job_id`、`current_device_request_id`、`current_timeline_version_id`、`decision_request_id`；
- `input_refs`、`output_refs`、`failure`、`unknown_result`、`trace_group_id`、`created_by`；
- `created_at`、`started_at`、`finished_at`、`updated_at`、`revision`。

`kind` 使用 `conversation`、`creation`、`edit`、`material_analysis`、`publish`、`automation`、`recovery`。`source` 使用 `desktop`、`mobile`、`conversation`、`scheduled_task`、`automation`、`system`。

AgentRun 的 `state` 为：

```text
created → planning → running
running → waiting_user | waiting_resource | interrupted | unknown
running → succeeded | failed | cancelled
waiting_user → running | cancelled
waiting_resource → running | failed | cancelled
interrupted → running | cancelled
unknown → running | succeeded | failed
```

`unknown` 只能由结果核查事件转换为已确认结果。结果未知时不能换用新的幂等身份盲目重放。`succeeded`、`failed` 和 `cancelled` 是最终状态。`stage` 表示当前业务阶段，不等于固定的用户流程顺序。

#### 7.7.2 RunAttempt

一个 AgentRun 可以拥有多个 RunAttempt。每次恢复、重试或执行器切换都创建新的 attempt，原 attempt 保留历史。自动接续产生新的 AgentRun 时，必须通过 `parent_run_id` 指向原目标运行。子运行使用自己的幂等键和 `trace_group_id`，不能把新的模型回合伪装成父运行的同一 attempt。轨迹与首页沿父运行引用回查接续链。

- `id`、`run_id`、`workspace_id`、`attempt_number`、`parent_attempt_id`；
- `trace_id`、`status`、`executor_kind`、`runtime_version`；
- `input_digest`、`output_digest`、`resume_from_event_id`、`checkpoint_ref`；
- `current_step_id`、`last_heartbeat_at`、`usage`、`failure`；
- `started_at`、`finished_at`、`created_at`、`updated_at`、`revision`。

`trace_id` 只标识本次执行尝试的遥测链。跨 attempt 的查看使用 AgentRun 的 `trace_group_id` 和业务事件关联，不能依赖单个 trace 是否被采样。

#### 7.7.3 AgentStep

AgentStep 是 AgentRun 内部可展开的步骤树。每个步骤必须归属于一个 attempt，并保存父步骤和顺序。

- `id`、`run_id`、`attempt_id`、`parent_step_id`、`sequence`；
- `kind`、`title`、`status`、`progress`、`summary`；
- `input_refs`、`output_refs`、`tool_receipt_id`、`job_id`、`decision_request_id`；
- `creation_task_id`、`timeline_version_id`、`retry_of_step_id`、`child_count`；
- `error`、`started_at`、`finished_at`、`duration_ms`；
- `created_at`、`updated_at`、`revision`。

`kind` 使用 `understand`、`plan`、`retrieve`、`material_analysis`、`model_call`、`tool_call`、`job_run`、`decision`、`timeline_edit`、`render`、`observe_output`、`evaluate`。`status` 使用 `pending`、`running`、`waiting`、`succeeded`、`failed`、`skipped`、`unknown`。

AgentStep 记录执行事实和业务摘要，不保存或展示模型私有推理过程。

#### 7.7.4 ToolReceipt

ToolReceipt 是工具调用的持久结果。工具调用过程由 AgentStep 表达，回执负责记录实际效果。

- `id`、`run_id`、`attempt_id`、`step_id`、`invocation_id`；
- `tool_name`、`tool_version`、`capability_id`、`request_digest`；
- `input_summary`、`input_refs`、`status`、`effect`；
- `output_summary`、`output_refs`、`business_refs`；
- `started_at`、`finished_at`、`duration_ms`、`retry_count`；
- `failure_reason`、`impact`、`repair_action`、`permission_scope`；
- `idempotency_key`、`created_at`、`revision`。

`status` 使用 `requested`、`started`、`succeeded`、`failed`、`cancelled`、`unknown`。`effect` 使用 `none`、`read`、`created`、`modified`、`published`、`scheduled`。

工具回执必须能回答实际调用、实际效果、可信结果、业务影响和修复动作。工具返回成功不代表 CreationTask、TimelineVersion 或发布已经完成，后续对象仍需各自回执。

#### 7.7.5 DecisionRequest

DecisionRequest 统一表达用户确认、补充输入、版本选择、授权和修复选择。

- `id`、`workspace_id`、`run_id`、`attempt_id`、`step_id`；
- `kind`、`title`、`question`、`context_summary`；
- `target_refs`、`impact_summary`、`options`、`default_option_id`；
- `status`、`response`、`requested_by`、`required_authority`、`blocking`；
- `expires_at`、`created_at`、`updated_at`、`revision`。

`kind` 使用 `approval`、`input`、`selection`、`permission`、`repair`、`publish_confirmation`。`status` 使用 `open`、`answered`、`expired`、`cancelled`。回答必须形成不可变响应记录，不能只修改页面上的当前选择。

#### 7.7.6 统一事件信封

所有 AgentRun、RunAttempt、AgentStep、ToolReceipt、DecisionRequest、JobRun、CreationTask 和 TimelineVersion 的运行变化，通过统一事件信封进入追加式事件流：

- `event_id`、`workspace_id`、`run_id`、`attempt_id`、`step_id`、`parent_step_id`；
- `sequence`、`event_type`、`schema_version`、`occurred_at`、`recorded_at`；
- `source`、`actor`、`causation_id`、`correlation_id`、`idempotency_key`；
- `trace_id`、`span_id`、`refs`、`status`、`visibility`、`redaction`；
- `payload_schema`、`payload`、`producer_version`。

事件必须幂等、可排序、可重投影。`payload` 按事件类型的 schema 校验，不能成为任意 JSON 的第二事实源。普通界面只读取 `user` 或 `workspace` 可见事件，诊断界面按权限读取脱敏后的 `diagnostic` 事件。

标准事件类型包括：

```text
run.created, run.started, planning.started, planning.completed,
model.requested, model.completed, retrieval.started, retrieval.completed,
tool.requested, tool.started, tool.progress, tool.completed, tool.failed,
decision.requested, decision.responded, decision.expired,
job.created, job.started, job.progress, job.completed, job.failed, job.unknown,
timeline.proposed, timeline.committed, output.observed, evaluation.recorded,
run.waiting, run.resumed, run.succeeded, run.failed, run.cancelled
```

事件来源对象继续拥有自己的事实。JobRun 负责作业状态，TimelineVersion 负责版本事实，AutomationRun 负责触发和来源快照，AgentRun 负责统一运行归属和可查询链路。

#### 7.7.7 对象关系

```text
Conversation / AutomationRun
              │
              ▼
           AgentRun
              │
              ├──< RunAttempt
              │       └──< AgentStep
              │                ├── ToolReceipt
              │                ├── DecisionRequest
              │                ├── JobRun ──> CreationTask
              │                │       └──> DeviceWorkRequest
              │                │                    └──> TimelineVersion
              │                └── RunEvaluation
              │
              └──> Output / Notification
```

轨迹和首页都是只读投影：`TrajectoryProjection` 读取运行事件和业务引用，`HomeRunProjection` 读取运行摘要、待处理决定、作业、版本和输出。二者不能成为新的可写状态库。

当前 HTTP 读取契约为 `GET /api/agent-runs/{run_id}/trajectory` 和 `GET /api/agent-runs/home`。轨迹响应包含 `attempts[].steps` 的递归树、事件追加游标、工具回执、决定请求、作业、时间线版本、输出引用、资源等待投影、`consistency` 和 `diagnostics`。`AgentRun.current_device_request_id` 只引用设备调度器已创建的请求，运行桥不创建或改变设备请求。资源等待投影必须同时匹配工作区、CreationTask、JobRun 和请求 ID，再读取 #142 的准入回执，缺少稳定绑定时保持未知。`diagnostics` 是从同一批持久事实派生的跨回合摘要，至少说明 attempt 数量、恢复次数、当前 attempt、模型名称、工具调用与失败、作业成功与失败/未知、输出观察、时间线版本和脱敏失败原因。模型用量诊断另外按 `known`、`estimated`、`unknown` 统计模型请求与重试，单个 attempt 可标识提供方、模型请求数、重试数和混合可信度。它不读取或创建第二套状态，也不把 Telemetry 采样缺口当成业务事实。首页响应以 `needs_user_decision`、`pending`、`running`、`recent_completed`、`automation_results`、`failed_unknown` 分组，卡片只包含用户下一步所需的运行摘要、业务引用和恢复次数。两条入口均按工作区和可信读取身份过滤，不能从投影响应反向写入事实表。

当前运行适配以业务入口的稳定幂等键接线。对话入口使用 `assistant-turn:{turn_id}`，自动任务发生使用 `automation-run:{automation_run_id}`。Pi 回调只负责补充工具和模型执行事实，`JobRun`、`CreationTask`、`TimelineVersion` 和 `AutomationRun` 的状态仍须先由原业务用例落盘，再由适配器写入引用和事件。适配器可在重启后复用同一运行和 attempt，不能以重复回调创建第二个工具步骤或把排队作业写成完成。

#### 7.7.8 Telemetry 诊断投影

Telemetry 是 AgentRun 的旁路诊断投影。`AgentTelemetry` 使用同一组 `run_id`、`attempt_id`、`step_id`、`trace_id` 和业务引用生成 span 层级、时间点 event 与指标，不创建第二套运行状态。当前 span 名称为 `invoke_agent`、`agent_attempt`、`chat`、`execute_tool`、`job_run` 和 `timeline_edit`。等待、失败、取消、未知结果和恢复尝试都保留可关联的诊断事实。

Telemetry 的安全字段分为四类：span 属性只保留低基数状态、模型与工具名称及数值用量，事件只保留状态变化与稳定引用，指标标签只保留可聚合维度，log 只保留受控 code。原始 prompt、用户内容、素材路径、凭据、工具参数、工具返回和私有推理一律剔除。摘要如果必须关联，只保存 digest，不保存原文。

span、event 和 metric 名称使用受控的小写标识符。挂在 span 上的事件自动继承 `run_id`、`attempt_id` 和可用的 `step_id`，独立事件、指标与日志至少带有 `run_id`。这保证诊断信号可以回到 AgentRun，同时阻止自由文本进入遥测名称和聚合维度。

同一 `RunAttempt` 内的模型请求还必须保留脱敏的 `model_request_id`、`gen_ai.request.sequence` 和 `gen_ai.request.kind`。`request.kind` 只能是 `initial`、`tool_followup`、`continuation`、`retry`、`recovery` 或 `unspecified`。工具后续调用、连续规划、重试和恢复由运行适配器显式标注，不能用时间戳或模型名称推断。`model_parent_request_id` 表示因果父请求，`model_retry_of` 表示被重试的请求。请求身份缺失时生成的诊断 ID 只用于关联，调用类型必须保持 `unspecified`。这组字段只用于 Telemetry 与轨迹诊断，不改变 AgentRun、RunAttempt 或业务事件的事实状态。

Telemetry 采样采用按运行 ID 的确定性 head sampling。错误、取消、等待和未知结果可以强制保留。采样或导出端故障不影响 AgentRun 事件、业务事务或轨迹投影。队列延迟只有在 `JobRun` 同时提供排队和开始时间时才记录，缺失数据保持未知，不以估计值填充。普通投影仍只读取持久 AgentRun 事实，受控本机诊断才可以读取脱敏快照。

迁移与旧数据边界见[AgentRun 迁移说明](agent-run-migration.md)。历史局部日志不自动拼接为新的 AgentRun，既有业务对象继续保留各自事实源。

## 8. 变换与依赖

### 8.1 TransformRun

记录一次分析、生成或渲染：

- transform_type；
- input_refs、output_refs；
- model_or_engine、parameters；
- status、started_at、finished_at；
- failure_reason、remediation。

所有生成产物必须能通过 TransformRun 追溯输入和执行条件。

### 8.2 DependencyEdge

表达产物之间的依赖。例如：

ScriptSegment → NarrationSegment → SubtitleCue

ScriptSegment + NarrationSegment + Clip → TimelineItem

TimelineVersion → PreviewOutput → FinalOutput

编辑操作只使依赖图中受影响的下游节点 invalidated。未受影响且仍满足输入摘要的节点保持 valid。

### 8.3 产物状态

- valid：输入和依赖未变化，可直接复用；
- invalidated：上游发生变化，需要重算；
- running：正在生成；
- failed：生成失败；
- unavailable：当前能力或环境不存在；
- superseded：已有新版本替代。

### 8.4 设备执行安排

执行安排是已有作业或素材分析的调度元数据，不是第二份CreationTask或成片状态。持久事实包含工作区、服务端成员身份（后台任务可无成员）、已有执行对象引用、输入版本摘要、工作类别、最早执行时间/允许窗口、原始就绪时间、等待原因、当前执行单元与最后有效检查点、资源许可/持有者标识及恢复信息。策略来自产品需求第12.1节，不由客户端或模型自行提高优先级。

“等待设备空闲”“等待指定时间”“等待资源”“等待依赖”“准备让出”“已让出”区别于失败和完成：请求让出时当前单元仍在运行；确认其检查点及资源释放后才能表示已让出。已取消或输入版本失效的请求不得重新获得许可。再次安排只改变调度元数据，不绕过原文案、制作、模型外发或发布确认，不抹掉历史等待时间。 原上传者取消私有素材自动场景分析时，协调者在同一事务核对归属、许可释放、检查点及活跃依赖，按原请求从待处理转为已取消并保存操作者、原状态、原等待原因及取消理由。同一操作者用相同理由重试时回读原回执。

拥有者有权读取设备请求详情时，`DeviceRequestReadAccess.view_for` 可附带同一 `creation_job` 请求的首次资源检查回执。回执只从已持久化的 `task_media_resource_admission` 事件读取，并再次核对工作区、成员、任务、作业、请求、输入摘要和执行单元。等待中的请求只有在 attempt 和最后许可代都一致时才显示为当前检查，已结束请求显示为历史记录。回执仅投影白名单指标、实际值、限值、单位、UTC 检查时点、摘要和恢复动作；无权访问者仍只看到原有的状态摘要，缺少或不匹配的回执不会由其他请求或实时主机值补齐。

## 9. 模板、自动任务与发布

### 9.1 Template

Template 保存可复用的 Plan 约束、内容结构、风格、素材选择规则、人物声音偏好、字幕封面策略和确认节点。内置模板与用户模板使用同一领域结构，用户模板必须版本化。

模板版本不可变，按 Workspace、模板 ID、版本定位；记录来源任务及时间线版本，但不复制来源文案、选题、镜头 ID、产物或完成状态。新 Plan 固化所用模板版本及设置，之后修改模板不能改变已有任务。

用户模板所有者可以修订名称和风格说明，按当前版本原子比较保存下一版本，继承原所有者、可见范围、其余设置与来源记录。共享读取不获得编辑权，内置模板不覆盖；过期版本不能替换当前版，已有Plan仍使用原固定版本。

Template区分制作结构、视觉组件与整片组合。视觉组件保存自包含HTML/CSS/JavaScript、画布、动画时长、文字/CSS变量绑定、默认参数，以及可选的文字/多行/数字/颜色/字体控件提示（旧定义默认单行文字，不改变参数字符串与渲染绑定），以及固定上游仓库/提交/文件摘要/许可证和显式依赖。作品的模板图层保存固定模板ID/版本与完整源码、参数快照、出现区间、位置、宽度、不透明度、叠放层级及位置/缩放/不透明度关键帧；修改源码、参数或动画同样形成TimelineVersion，复用既有编辑事务与撤销恢复，不建立另一套采用状态。

用户可另存视觉组件或追加自己的版本，修改仍保留上游来源与许可。整片组合仅复用视觉定义、相对区间和布局；每次实例化产生新图层ID、清除上条作品的实例参数，必须填入本次主题，不复制旧素材、正文、产物或完成状态。制作结构没有视觉样片，不以视觉组件的名称冒充整片风格。

复用必须重新检索本次目标的资料与镜头，并重新检查指定人物、声音版本和模型能力；依赖缺失给出修复原因，不静默切换。画面适配保存可复用的显示方式，不把旧镜头的裁切位置应用到新素材。字幕保存样式偏好，不保存旧字幕正文或时轴。尚未执行的风格、封面或模型设置不得在 UI 中宣称已经复用。

调色偏好仅在来源任务所有镜头的曝光、对比度、饱和度和冷暖一致时保存为统一设置，应用到新素材；逐镜头差异不取平均或任意选取一个镜头。裁切、变速、淡入淡出与人脸处理不属于统一调色。缺少调色设置的旧模板保留新素材原色。

### 9.2 Automation

Automation关联模板、触发规则、来源范围和确认策略，明确时区、重叠执行、错过时间、暂停和取消策略；恢复不能无条件补跑所有错过的任务。

Automation绑定原工作区、服务端所有者及固定模板版本，保存目标、明确来源范围、一次或每日触发规则及IANA时区。每日安排以当地日期的到期键去重，重启不得重复建立同次运行；暂停不建立新运行。修改定义形成新修订，仅影响后续运行，不改变已建立运行的固定输入。已有scheduled_tasks定义保留为历史记录，不能凭enabled字段自动运行。

AutomationRun记录某次触发及定义修订、固定模板和来源快照、来源同步记录、真实Plan/CreationTask/Job及输出引用、逐次确认记录、当前阶段、失败原因与恢复动作。同一Automation与到期键只有一条运行。运行只引用已有生产事实源；创建Plan/Task使用稳定请求身份回读同一结果，崩溃重试不能重复创建。选题、Plan、文案和制作要求沿既有采用入口及实际委托范围，用户设定的审核和发布确认仍保留；定时触发本身不授予新的采用或执行权限。失败恢复沿同一运行和既有作业，不重复生成或外发；取消或暂停正在运行的媒体单元按设备调度检查点处理。

状态为 active、paused、running、waiting_review、blocked 或 failed。自动任务不得绕过 ContentUseState、模型外发确认或发布确认。

### 9.3 PublishJob 与 AnalyticsSnapshot

PublishJob 记录目标平台、账号引用、PlatformVariant、用户确认、排队、发布和失败状态。AnalyticsSnapshot 保存某次拉取的表现数据并关联发布任务和时间。

## 10. 核心不变量

1. 所有业务对象必须属于明确 Workspace；跨工作区引用仅在有效显式共享授权范围内成立，原空间和所有者不变。授权规则见[认证边界第9节](auth-workspace-boundary.md#9-主账号邀请与共享授权)。
2. CreationTask 是生产链路唯一事实源；Episode、Batch 和聊天状态不得继续承担用户生产写入。
3. 用户给入工作区的内容默认 available；只有显式限制才能改变其使用范围。
4. 来源和版本必须保留，但逐条权利人或证据不是默认创作前置字段。
5. 原始资产不可覆盖；派生产物必须有 TransformRun。
6. 自然语言和精确编辑必须编译为同一组 EditOperation，并写入 TimelineVersion。
7. 需要用户决定但尚未采用的 EditProposal 不得改变任务或产物；明确自然语言和普通精确命令不以提案弹窗作为写入前提。
8. 局部编辑只使真实下游依赖失效，不得无理由重做整条任务。
9. 不可用能力必须返回 unavailable 或 blocked，不能使用虚假成功 fallback。
10. 平台发布、云端外发和删除等外部副作用按风险显式确认，客户自备模型连接依产品第2.6节。
11. 任务失败保留已经确认且仍有效的上游结果。
12. 旧对象只有在消费者、写路径、入口、样式和错误测试全部移除并通过不存在证明后，才达到 RETIRED。

## 11. 设备成员、共享和素材纠正对象

Workspace 仍是私有工作边界；设备成员关系承载使用名额和产品角色，工作空间关系承载操作范围，两者不可互代。团队共享范围有明确归属，跨空间可用性通过授权关系表达；授权不改写原所有者。邀请记录表达目标设备/空间、邀请人、到期、撤销、接受人及接受结果，不把二维码文本当用户身份。权限不变量见[认证边界第9节](auth-workspace-boundary.md#9-主账号邀请与共享授权)。

素材补充沿现有 MediaAsset/Clip 扩展：导入批次背景、关联业务对象、带时间区间的观察、用户纠正及其适用范围/来源/版本、用户评价、禁止自动选用、索引版本。观察和纠正不覆盖原始来源；评分与禁止使用分别表达。候选引用绑定资产、片段、原始时间、证据和版本，避免“03镜头”被解释为文件名或跨任务序号。

知识引用沿 KnowledgeItem/SourceItem 记录快照版本、页码/段落/表格位置及冲突关联；文案引用固定相应证据版本。声音克隆参考与当前视频录音是不同用途的音频资产，当前录音关联具体任务/段落。共享人物、声音与模板仍保留版本和使用授权。

录入、分析和制作的进度引用后台作业事实；预计等待与处理时长分别记录计算依据及更新时间，未知时为未知。页面关闭不改变作业状态；整机摘要只是按权限计算的视图，不成为第二套任务事实源。具体字段与迁移在实施合同中评审，不把此处概念名称当现有表/API。
