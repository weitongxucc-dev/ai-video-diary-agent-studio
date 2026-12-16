import 'package:flutter/material.dart';
import '../data/command_controller.dart';
import '../data/command_draft.dart';
import '../data/host_api.dart';
import 'companion_surfaces.dart';
import 'conversation_target.dart';
import 'conversation_job_status.dart';
import 'task_result_sheet.dart';

typedef _ConversationRow = ({
  ConversationTurn turn,
  List<ConversationTurn> steps,
});

bool _isTextOnlyTurn(ConversationTurn turn) =>
    turn.status == CommandStatus.completed &&
    turn.replyOnly &&
    !turn.awaitingRenderDevice;

// Only fold a verified block in its original position. Never move a reply
// across another command, or use the playable version as proof of success.
List<_ConversationRow> _conversationRows(
  List<ConversationTurn> turns,
  Map<String, ConversationTurn> taskCards,
  Map<String, Map<String, dynamic>> playableTasks,
) {
  final rows = <_ConversationRow>[];
  for (var i = 0; i < turns.length; i++) {
    final turn = turns[i];
    final task = playableTasks[turn.taskId];
    var end = i + 1;
    var failed = false;
    if (turn.hasUserInput &&
        turn.turnId != null &&
        turn.status == CommandStatus.completed &&
        !turn.awaitingRenderDevice &&
        !turn.replyOnly &&
        taskCards[turn.taskId] == turn &&
        task != null) {
      while (end < turns.length) {
        final step = turns[end];
        final hasReply =
            step.status == CommandStatus.completed &&
            step.reply?.trim().isNotEmpty == true;
        if (step.sourceTurnId != turn.turnId ||
            step.taskId != turn.taskId ||
            step.hasUserInput ||
            step.awaitingRenderDevice ||
            step.replyOnly ||
            (!hasReply && step.status != CommandStatus.failed)) {
          break;
        }
        if (step.status == CommandStatus.failed) failed = true;
        end++;
      }
    }
    // Rendered works wait for review. A playable older version during a
    // different stage is not enough to hide a new decision or a lone reply.
    final stepCount = end - i - 1;
    final fold =
        failed ||
        (stepCount >= 2 &&
            task?['stage'] == 'review' &&
            (task?['status'] == 'waiting_for_user' ||
                task?['status'] == 'completed'));
    rows.add((turn: turn, steps: fold ? turns.sublist(i + 1, end) : const []));
    if (fold) i = end - 1;
  }
  return rows;
}

class ConversationPage extends StatefulWidget {
  const ConversationPage({
    super.key,
    required this.commands,
    required this.onConnect,
  });
  final CommandController commands;
  final VoidCallback onConnect;
  @override
  State<ConversationPage> createState() => _ConversationPageState();
}

class _ConversationPageState extends State<ConversationPage>
    with WidgetsBindingObserver {
  CommandController get commands => widget.commands;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) commands.watch(true);
    });
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) =>
      commands.watch(state == AppLifecycleState.resumed);

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    commands.watch(false);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: commands,
    builder: (context, _) {
      final store = commands.store;
      final session = store.session;
      final turns = commands.turns;
      // Keep one card per work. A confirmed discussion or an assistant-only
      // continuation must not displace the latest possible user command.
      final taskCards = <String, ConversationTurn>{};
      for (final turn in turns.reversed) {
        final taskId = turn.taskId;
        if (taskId == null) continue;
        final selected = taskCards[taskId];
        if (selected == null ||
            (turn.hasUserInput &&
                (!selected.hasUserInput ||
                    (_isTextOnlyTurn(selected) && !_isTextOnlyTurn(turn))))) {
          taskCards[taskId] = turn;
        }
      }
      final rows = _conversationRows(turns, taskCards, {
        if (commands.draft.taskId == null && store.connected)
          for (final task in store.tasks)
            if (task['workspace_id'] == session?.workspaceId &&
                playableSequence(task) != null)
              task['id'] as String: task,
      });
      final error =
          commands.targetNotice ?? commands.error ?? commands.historyError;
      final draftSaveError = commands.draftSaveError;
      return Scaffold(
        appBar: AppBar(
          titleSpacing: 0,
          title: session == null
              ? const Text('创作对话')
              : ConversationTarget(
                  commands: commands,
                  onConnect: widget.onConnect,
                ),
          actions: [
            IconButton(
              tooltip: store.connected ? '同步对话' : '重新连接',
              onPressed: session == null || store.loading || commands.busy
                  ? null
                  : store.connected
                  ? commands.sync
                  : store.refresh,
              icon: Icon(
                store.connected ? Icons.sync : Icons.wifi_off,
                color: blue,
              ),
            ),
          ],
        ),
        body: session == null
            ? Center(
                child: FilledButton(
                  onPressed: widget.onConnect,
                  child: const Text('连接曜核'),
                ),
              )
            : SafeArea(
                child: Column(
                  children: [
                    Expanded(
                      child: turns.isEmpty
                          ? Center(
                              child:
                                  !commands.loaded &&
                                      store.connected &&
                                      error == null
                                  ? const CircularProgressIndicator()
                                  : SingleChildScrollView(
                                      child: Column(
                                        mainAxisSize: MainAxisSize.min,
                                        children: [
                                          const Icon(
                                            Icons.forum_outlined,
                                            color: blue,
                                            size: 32,
                                          ),
                                          const SizedBox(height: 12),
                                          Text(
                                            commands.draft.taskId == null
                                                ? '你想做什么视频？'
                                                : '想怎么修改这部作品？',
                                            style: const TextStyle(
                                              fontSize: 20,
                                              fontWeight: FontWeight.w600,
                                            ),
                                          ),
                                          const SizedBox(height: 8),
                                          const Text(
                                            '在这里告诉曜核，和电脑同步对话。',
                                            style: TextStyle(
                                              color: Color(0xff697183),
                                            ),
                                          ),
                                        ],
                                      ),
                                    ),
                            )
                          : Align(
                              alignment: Alignment.topCenter,
                              child: ListView.builder(
                                key: ValueKey((
                                  commandScope(session),
                                  commands.draft.taskId,
                                )),
                                keyboardDismissBehavior:
                                    ScrollViewKeyboardDismissBehavior.onDrag,
                                reverse: true,
                                shrinkWrap: true,
                                padding: const EdgeInsets.fromLTRB(
                                  16,
                                  14,
                                  16,
                                  10,
                                ),
                                itemCount: rows.length,
                                itemBuilder: (context, index) {
                                  final (:turn, :steps) =
                                      rows[rows.length - 1 - index];
                                  return _TurnView(
                                    key: ValueKey(
                                      turn.turnId ?? turn.requestId,
                                    ),
                                    turn: turn,
                                    steps: steps,
                                    commands: commands,
                                    showTask: taskCards[turn.taskId] == turn,
                                  );
                                },
                              ),
                            ),
                    ),
                    if (!store.connected)
                      _Notice('${store.reconnectHint} 草稿不会自动发送。'),
                    if (error != null) _Notice(error),
                    if (draftSaveError != null) _Notice(draftSaveError),
                    if (!commands.ready && commands.error != null)
                      TextButton(
                        onPressed: commands.restore,
                        child: const Text('重新读取草稿'),
                      ),
                    if (commands.ready)
                      _Composer(
                        key: ValueKey(commandScope(session)),
                        commands: commands,
                      ),
                  ],
                ),
              ),
      );
    },
  );
}

class _Notice extends StatelessWidget {
  const _Notice(this.message);
  final String message;
  @override
  Widget build(BuildContext context) => Semantics(
    liveRegion: true,
    child: Padding(
      padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 4),
      child: Text(
        message,
        style: const TextStyle(color: Color(0xff93471d), fontSize: 13),
      ),
    ),
  );
}

class _Composer extends StatelessWidget {
  const _Composer({super.key, required this.commands});
  final CommandController commands;

  @override
  Widget build(BuildContext context) {
    final draft = commands.draft;
    final locked = commands.locked;
    final hideDraft = !commands.canEdit && !commands.pending;
    final text = commands.pending
        ? draft.followUp
        : hideDraft
        ? ''
        : draft.message;
    final length = text.trim().runes.length;
    return Padding(
      padding: const EdgeInsets.fromLTRB(14, 8, 14, 12),
      child: Material(
        color: Colors.white,
        borderRadius: BorderRadius.circular(26),
        child: Padding(
          padding: const EdgeInsets.fromLTRB(16, 6, 6, 6),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (!locked &&
                  draft.videos.isNotEmpty &&
                  commands.store.accessError == null)
                _SelectedVideos(commands: commands),
              Row(
                crossAxisAlignment: CrossAxisAlignment.end,
                children: [
                  Expanded(
                    child: TextFormField(
                      key: ValueKey((commands.inputRevision, hideDraft)),
                      initialValue: text,
                      readOnly: !commands.canEdit,
                      textInputAction: TextInputAction.newline,
                      minLines: 1,
                      maxLines: 4,
                      decoration: InputDecoration(
                        filled: false,
                        border: InputBorder.none,
                        contentPadding: const EdgeInsets.symmetric(
                          vertical: 12,
                        ),
                        hintText: !commands.canEdit
                            ? '等待电脑确认…'
                            : commands.pending
                            ? '可先写下追问，确认后发送'
                            : draft.videos.isNotEmpty
                            ? '想怎么剪这 ${draft.videos.length} 段视频？'
                            : commands.turns.isEmpty
                            ? '例如，开始剪辑视频'
                            : '继续说说你的想法…',
                        errorText: length > 1000
                            ? '请缩短到 1000 字以内'
                            : length == 1
                            ? '请至少输入 2 个字'
                            : null,
                      ),
                      onChanged: commands.edit,
                    ),
                  ),
                  IconButton.filled(
                    tooltip: '发送',
                    onPressed: commands.canSend ? commands.send : null,
                    icon: const Icon(Icons.arrow_upward_rounded),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _SelectedVideos extends StatelessWidget {
  const _SelectedVideos({required this.commands});
  final CommandController commands;

  @override
  Widget build(BuildContext context) {
    final videos = commands.draft.videos;
    return SizedBox(
      height: 48,
      child: ListView.separated(
        scrollDirection: Axis.horizontal,
        itemCount: videos.length,
        separatorBuilder: (_, _) => const SizedBox(width: 6),
        itemBuilder: (context, index) {
          final video = videos[index];
          return InputChip(
            key: ValueKey(video.requestId),
            label: ConstrainedBox(
              constraints: BoxConstraints(
                maxWidth: MediaQuery.sizeOf(context).width * .4,
              ),
              child: Tooltip(
                message: video.filename,
                child: Text(
                  '${index + 1} · ${video.filename}',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
              ),
            ),
            deleteButtonTooltipMessage: '移除第 ${index + 1} 段视频',
            onDeleted: () => commands.removeVideo(video),
          );
        },
      ),
    );
  }
}

class _TurnView extends StatelessWidget {
  const _TurnView({
    super.key,
    required this.turn,
    required this.commands,
    required this.showTask,
    required this.steps,
  });
  final bool showTask;
  final List<ConversationTurn> steps;
  final ConversationTurn turn;
  final CommandController commands;

  @override
  Widget build(BuildContext context) {
    final time = turn.createdAt?.toLocal();
    // A completed step can still report a missed duration or unchecked audio.
    // Without a typed outcome, keep its last public reply beside the work.
    final lastReply = steps
        .where((step) => step.reply?.trim().isNotEmpty == true)
        .lastOrNull;
    final taskId = turn.taskId;
    final task =
        taskId == null || (!showTask && turn.status != CommandStatus.failed)
        ? null
        : commands.store.tasks
              .where(
                (item) =>
                    item['id'] == taskId &&
                    item['workspace_id'] == commands.store.session?.workspaceId,
              )
              .firstOrNull;
    final playable = commands.store.connected ? playableSequence(task) : null;
    final reply = turn.reply;
    final textOnlyTurn = _isTextOnlyTurn(turn);
    final onlyText = textOnlyTurn && reply != null && reply.trim().isNotEmpty;
    final workOrigin = textOnlyTurn ? null : turn;
    final needsDevice =
        turn.awaitingRenderDevice &&
        turn.status == CommandStatus.completed &&
        commands.store.connected &&
        turn.hasUserInput &&
        commands.draft.taskId == null &&
        task != null &&
        task['output_ready'] != true;
    final status = needsDevice
        ? '剪辑已保存。请在电脑完成设备准备，完成后将继续制作。'
        : switch (turn.status) {
            null => commands.pending ? '正在确认电脑是否收到' : '正在发送…',
            CommandStatus.running => '曜核正在处理…',
            CommandStatus.completed when onlyText => '本轮仅回复文字，未启动制作。',
            CommandStatus.completed =>
              turn.reply == null ? '本轮对话已结束，请在电脑查看详情。' : null,
            CommandStatus.failed when playable != null =>
              '这一步未完成。当前作品的第 $playable 版仍可播放。',
            CommandStatus.failed when !turn.hasUserInput =>
              '这一步未完成，可在电脑查看当时的原因。',
            CommandStatus.failed when turn.modelBillingRequired =>
              '本轮模型服务可能余额不足，请到模型服务商的账号页面核对余额和计费状态。',
            CommandStatus.failed => '这条请求未完成，可在电脑查看原因。',
            CommandStatus.stopped => '本轮对话已停止。',
            CommandStatus.recovered => '主机已恢复本轮对话，请在电脑核对结果。',
          };
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (time != null)
          Center(
            child: Text(
              time.toString().substring(5, 16),
              style: const TextStyle(color: Color(0xff697183), fontSize: 12),
            ),
          ),
        if (turn.message != null) _Bubble(text: turn.message!, mine: true),
        if (!onlyText && reply != null) _Bubble(text: reply, mine: false),
        if (status != null)
          Padding(
            padding: const EdgeInsets.only(left: 6, top: 8),
            child: Text(
              status,
              style: const TextStyle(color: Color(0xff5e687c), fontSize: 13),
            ),
          ),
        if (onlyText)
          ExpansionTile(
            key: PageStorageKey(('text-reply', turn.turnId ?? turn.requestId)),
            tilePadding: const EdgeInsets.symmetric(horizontal: 6),
            childrenPadding: const EdgeInsets.fromLTRB(6, 0, 6, 8),
            expandedAlignment: Alignment.centerLeft,
            expandedCrossAxisAlignment: CrossAxisAlignment.start,
            title: const Text('查看文字回复', style: TextStyle(fontSize: 14)),
            children: [
              const Text(
                '曜核原回复',
                style: TextStyle(color: Color(0xff5e687c), fontSize: 13),
              ),
              SelectableText(
                reply,
                key: PageStorageKey((
                  'text-reply-body',
                  turn.turnId ?? turn.requestId,
                )),
                style: const TextStyle(fontSize: 16, height: 1.5, color: ink),
              ),
            ],
          ),
        if (lastReply != null) _Bubble(text: lastReply.reply!, mine: false),
        if (showTask && task != null && taskId != null)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Material(
              color: Colors.white,
              borderRadius: BorderRadius.circular(18),
              child: ListTile(
                leading: const Icon(Icons.movie_outlined, color: blue),
                title: Text(
                  task['name'] as String,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
                subtitle: ConversationJobStatus(
                  // A new version or changed playback availability needs a
                  // fresh progress read even if the old request is in flight.
                  key: ValueKey((
                    taskId,
                    task['current_timeline_version_id'],
                    playable,
                  )),
                  store: commands.store,
                  taskId: taskId,
                  turnId: workOrigin?.turnId,
                  taskStatus: task['status'] as String?,
                  playableVersion: playable,
                ),
                trailing: const Icon(Icons.chevron_right_rounded),
                onTap: () => showModalBottomSheet<void>(
                  context: context,
                  useSafeArea: true,
                  isScrollControlled: true,
                  builder: (_) => TaskResultSheet(
                    store: commands.store,
                    taskId: taskId,
                    origin: workOrigin,
                  ),
                ),
              ),
            ),
          ),
        if (steps.isNotEmpty)
          ExpansionTile(
            key: PageStorageKey((turn.turnId, taskId)),
            tilePadding: const EdgeInsets.symmetric(horizontal: 6),
            dense: true,
            expandedAlignment: Alignment.centerLeft,
            expandedCrossAxisAlignment: CrossAxisAlignment.start,
            title: Text(
              steps.any((step) => step.status == CommandStatus.failed)
                  ? '此前有制作步骤未完成'
                  : '制作过程',
              style: const TextStyle(fontSize: 14, color: Color(0xff5e687c)),
            ),
            children: [
              for (final step in steps)
                if (step != lastReply)
                  Padding(
                    key: PageStorageKey(step.turnId),
                    padding: const EdgeInsets.fromLTRB(6, 0, 6, 8),
                    child: SelectableText(
                      step.reply ??
                          (step.status == CommandStatus.failed
                              ? '这一步未完成。'
                              : '这一步已结束。'),
                      style: const TextStyle(
                        fontSize: 14,
                        color: Color(0xff5e687c),
                      ),
                    ),
                  ),
            ],
          ),
        const SizedBox(height: 18),
      ],
    );
  }
}

class _Bubble extends StatelessWidget {
  const _Bubble({required this.text, required this.mine});
  final String text;
  final bool mine;
  @override
  Widget build(BuildContext context) => Align(
    alignment: mine ? Alignment.centerRight : Alignment.centerLeft,
    child: Container(
      constraints: BoxConstraints(
        maxWidth: MediaQuery.sizeOf(context).width * .8,
      ),
      margin: const EdgeInsets.only(top: 10),
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
      decoration: BoxDecoration(
        color: mine ? blue : Colors.white,
        borderRadius: BorderRadius.circular(19),
      ),
      child: Semantics(
        label: mine ? '我' : '曜核',
        child: SelectableText(
          text,
          style: TextStyle(
            fontSize: 16,
            height: 1.5,
            color: mine ? Colors.white : ink,
          ),
        ),
      ),
    ),
  );
}
