import 'dart:async';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:path_provider/path_provider.dart';
import 'package:video_player/video_player.dart';
import '../data/auth_session.dart';
import '../data/command_draft.dart';
import '../data/host_api.dart';
import '../data/mobile_store.dart';
import '../data/request_id.dart';

class TaskResultSheet extends StatefulWidget {
  const TaskResultSheet({
    super.key,
    required this.store,
    required this.taskId,
    this.origin,
    this.createPlayer = VideoPlayerController.file,
    this.supportDirectory = getApplicationSupportDirectory,
  });
  final MobileStore store;
  final String taskId;
  final ConversationTurn? origin;
  final VideoPlayerController Function(File) createPlayer;
  final Future<Directory> Function() supportDirectory;
  @override
  State<TaskResultSheet> createState() => _TaskResultSheetState();
}

class _TaskResultSheetState extends State<TaskResultSheet>
    with WidgetsBindingObserver {
  Map<String, dynamic>? task;
  ({TaskExecutionSnapshot snapshot, String? activity})? execution;
  AgentTraceSnapshot? trace;
  String? verifiedJobTurn;
  VideoPlayerController? player;
  String? error;
  Object? _operation;
  bool get loading => _operation != null;
  late bool _connected;
  int downloaded = 0;
  int? total;
  late final String binding;
  String get _binding =>
      widget.store.session == null ? '' : commandScope(widget.store.session!);
  bool get _current => mounted && binding == _binding && _connected;
  @override
  void initState() {
    super.initState();
    binding = _binding;
    _connected = widget.store.connected;
    WidgetsBinding.instance.addObserver(this);
    widget.store.addListener(_sessionChanged);
    unawaited(_load());
  }

  void _sessionChanged() {
    final connected = binding == _binding && widget.store.connected;
    if (connected == _connected) {
      if (!connected) setState(() {});
      return;
    }
    _connected = connected;
    if (connected) {
      unawaited(_load());
      return;
    }
    // A reconnect to the same host cannot validate a previous read or download.
    _operation = null;
    downloaded = 0;
    total = null;
    error = null;
    unawaited(_replaceTask(null));
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed) unawaited(player?.pause());
  }

  // A player holds the file accepted for this task snapshot. Drop it before
  // waiting on any slower execution or trace reads for a different version.
  Future<void> _replaceTask(Map<String, dynamic>? next) async {
    final keep =
        next != null &&
        next['output_ready'] == true &&
        next['current_timeline_version_id'] ==
            task?['current_timeline_version_id'] &&
        next['timeline_sequence'] == task?['timeline_sequence'];
    final stale = keep ? null : player;
    setState(() {
      task = next;
      if (!keep) {
        player = null;
        execution = null;
        verifiedJobTurn = null;
        trace = null;
      }
    });
    if (stale != null) {
      try {
        await stale.pause();
      } finally {
        await stale.dispose();
      }
    }
  }

  // Quality checks can become current after delivery. Ask about the execution
  // itself and still check the returned ID in case an older host ignores it.
  Future<String?> _readJobTurn(
    HostSession session,
    TaskExecutionSnapshot receipt,
  ) async {
    if (widget.origin?.taskId != widget.taskId ||
        widget.origin?.turnId == null ||
        receipt.jobId == null) {
      return null;
    }
    try {
      final job = await widget.store.api.taskJobProgress(
        session,
        widget.taskId,
        jobId: receipt.jobId,
      );
      if (job.jobId != receipt.jobId ||
          (receipt.assistantTurnId != null &&
              receipt.assistantTurnId != job.assistantTurnId)) {
        return null;
      }
      return job.assistantTurnId;
    } on AppFailure catch (failure) {
      if (failure.accessUnavailable) rethrow;
      // The execution remains readable even when ownership is unconfirmed.
      return null;
    }
  }

  Future<void> _load() async {
    if (loading || !_current) return;
    final operation = Object();
    bool isCurrent() => _current && _operation == operation;
    setState(() {
      _operation = operation;
      verifiedJobTurn = null;
      error = null;
    });
    try {
      final loaded = await widget.store.withSession((session) async {
        if (!isCurrent()) return null;
        final current = await widget.store.api.creationTask(
          session,
          widget.taskId,
        );
        if (!isCurrent()) return null;
        await _replaceTask(current);
        if (!isCurrent()) return null;
        TaskExecutionSnapshot runtime;
        String? jobTurn, activity;
        try {
          runtime = await widget.store.api.creationExecution(
            session,
            widget.taskId,
          );
          if (!isCurrent()) return null;
          jobTurn = await _readJobTurn(session, runtime);
        } on AppFailure catch (failure) {
          if (!isCurrent()) return null;
          if (failure.accessUnavailable) rethrow;
          if (failure.code == 'invalid_execution_receipt') {
            runtime = TaskExecutionSnapshot.unknown(
              widget.taskId,
              workspaceId: session.workspaceId,
              reason: failure.message,
            );
          } else {
            try {
              runtime = await widget.store.api.taskJobProgress(
                session,
                widget.taskId,
              );
              // Only /job-runs maps the job kind into stage. The current
              // activity can be unrelated to the unavailable execution.
              activity = switch (runtime.stage) {
                'creation_task_media' => '媒体预览与处理',
                'quality_check' => '质检',
                _ => null,
              };
            } on AppFailure catch (progressFailure) {
              if (progressFailure.accessUnavailable) rethrow;
              runtime = TaskExecutionSnapshot.unknown(
                widget.taskId,
                workspaceId: session.workspaceId,
                reason: failure.message,
              );
            }
          }
        }
        if (!isCurrent()) return null;
        AgentTraceSnapshot? observedTrace;
        final turnId = runtime.assistantTurnId;
        if (turnId != null) {
          try {
            observedTrace = await widget.store.api.assistantTurnTrace(
              session,
              turnId,
            );
          } on AppFailure catch (failure) {
            observedTrace = AgentTraceSnapshot.unknown(
              turnId,
              reason: failure.message,
            );
          }
        }
        return (
          execution: (snapshot: runtime, activity: activity),
          trace: observedTrace,
          jobTurn: jobTurn,
        );
      });
      if (isCurrent() && loaded != null) {
        setState(() {
          execution = loaded.execution;
          verifiedJobTurn = loaded.jobTurn;
          trace = loaded.trace;
        });
      }
    } on AppFailure catch (failure) {
      if (isCurrent() && failure.accessUnavailable) await _replaceTask(null);
      if (isCurrent()) setState(() => error = failure.message);
    } on AuthenticationFailure catch (failure) {
      if (isCurrent() && !failure.retryable) await _replaceTask(null);
      if (isCurrent()) setState(() => error = failure.message);
    } on Exception {
      if (isCurrent()) setState(() => error = '无法读取作品，请检查电脑连接后重试。');
    } finally {
      if (isCurrent()) setState(() => _operation = null);
    }
  }

  Future<void> _download() async {
    if (loading || !_current) return;
    final operation = Object();
    bool isCurrent() => _current && _operation == operation;
    setState(() {
      _operation = operation;
      error = null;
    });
    File? file;
    var retained = false;
    VideoPlayerController? candidate;
    try {
      final current = task;
      final version = current?['current_timeline_version_id'];
      final sequence = current?['timeline_sequence'];
      if (current == null ||
          current['id'] != widget.taskId ||
          sequence is! int ||
          current['output_ready'] != true ||
          version is! String ||
          version.isEmpty) {
        throw const AppFailure('当前版本还没有可播放成片，请稍后刷新。');
      }
      final directory = await widget.supportDirectory();
      if (!isCurrent()) return;
      file = File('${directory.path}/result-${newRequestId()}.mp4');
      await widget.store.withSession((session) async {
        if (!isCurrent()) return;
        await widget.store.api.downloadOutput(
          session,
          widget.taskId,
          file!,
          expectedVersionId: version,
          expectedSequence: sequence,
          onBytes: (received, length) {
            if (isCurrent()) {
              setState(() {
                downloaded = received;
                total = length;
              });
            }
          },
        );
      });
      if (!isCurrent()) return;
      candidate = widget.createPlayer(file);
      await candidate.initialize();
      if (!isCurrent()) return;
      final previous = player;
      setState(() {
        player = candidate;
        retained = true;
        candidate = null;
      });
      await previous?.dispose();
    } on AppFailure catch (failure) {
      if (isCurrent() &&
          (failure.accessUnavailable || failure.statusCode == 409)) {
        await _replaceTask(null);
      }
      if (isCurrent()) setState(() => error = failure.message);
    } on AuthenticationFailure catch (failure) {
      if (isCurrent() && !failure.retryable) await _replaceTask(null);
      if (isCurrent()) setState(() => error = failure.message);
    } on Exception {
      if (isCurrent()) setState(() => error = '成片尚不能播放，请检查连接后重新下载。');
    } finally {
      await candidate?.dispose();
      if (file != null && await file.exists() && !retained) {
        await file.delete();
      }
      if (isCurrent()) {
        setState(() {
          _operation = null;
          downloaded = 0;
          total = null;
        });
      }
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    widget.store.removeListener(_sessionChanged);
    unawaited(player?.dispose());
    super.dispose();
  }

  String get _versionLabel {
    final sequence = task?['timeline_sequence'];
    final version = sequence is int && sequence > 0
        ? '作品当前第 $sequence 版'
        : '作品当前版本';
    if (widget.origin == null || task?['output_ready'] != true) return version;
    // A later desktop edit can render a new version under the same job.
    return '$version · 无法确认这版成片是否来自本轮对话';
  }

  @override
  Widget build(BuildContext context) => SizedBox(
    height: MediaQuery.sizeOf(context).height * .84,
    child: Padding(
      padding: EdgeInsets.fromLTRB(
        22,
        14,
        22,
        22 + MediaQuery.paddingOf(context).bottom,
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  task?['name'] as String? ?? '作品进度与成片',
                  style: const TextStyle(
                    fontSize: 20,
                    fontWeight: FontWeight.w500,
                  ),
                ),
              ),
              IconButton(
                tooltip: '关闭作品',
                onPressed: () => Navigator.pop(context),
                icon: const Icon(Icons.close),
              ),
            ],
          ),
          if (loading) const LinearProgressIndicator(),
          const SizedBox(height: 12),
          if (task != null) Text(_versionLabel),
          Flexible(
            child: SingleChildScrollView(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (task?['stage_reason'] is String)
                    Text(
                      task!['stage_reason'] as String,
                      style: const TextStyle(height: 1.6),
                    ),
                  _ExecutionStatusView(
                    execution: execution,
                    origin: widget.origin,
                    verifiedJobTurn: verifiedJobTurn,
                  ),
                  _TraceStatusView(
                    trace: trace,
                    assistantTurnId:
                        execution?.snapshot.assistantTurnId ?? verifiedJobTurn,
                  ),
                ],
              ),
            ),
          ),
          if (error != null)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 12),
              child: Text(
                error!,
                style: const TextStyle(color: Color(0xffa33a3a)),
              ),
            ),
          Expanded(
            child: Center(
              child: player?.value.isInitialized == true
                  ? AspectRatio(
                      aspectRatio: player!.value.aspectRatio,
                      child: VideoPlayer(player!),
                    )
                  : Text(
                      binding != _binding
                          ? '连接身份已变化，请返回进度重新打开作品。'
                          : !_connected
                          ? widget.store.loading
                                ? '正在重新连接电脑'
                                : '已离线，重新连接后将读取当前版本。'
                          : downloaded > 0
                          ? '正在接收成片 ${(downloaded / 1048576).toStringAsFixed(1)} MB${total == null ? '' : ' / ${(total! / 1048576).toStringAsFixed(1)} MB'}'
                          : task == null
                          ? (loading ? '正在读取作品' : '请刷新作品状态')
                          : task?['output_ready'] == true
                          ? '当前作品有可播放成片'
                          : '当前版本尚无可播放成片',
                    ),
            ),
          ),
          if (player != null)
            ValueListenableBuilder<VideoPlayerValue>(
              valueListenable: player!,
              builder: (context, value, _) => FilledButton.icon(
                onPressed: !_current
                    ? null
                    : () async {
                        if (value.isPlaying) {
                          await player!.pause();
                        } else {
                          await player!.play();
                        }
                      },
                icon: Icon(value.isPlaying ? Icons.pause : Icons.play_arrow),
                label: Text(value.isPlaying ? '暂停' : '播放本次下载的成片'),
              ),
            ),
          const SizedBox(height: 10),
          OutlinedButton(
            onPressed:
                loading ||
                    binding != _binding ||
                    (!_connected && widget.store.loading)
                ? null
                : _connected
                ? _load
                : widget.store.refresh,
            child: Text(_connected ? '刷新作品状态' : '重新连接'),
          ),
          FilledButton(
            onPressed: loading || !_current || task?['output_ready'] != true
                ? null
                : _download,
            child: Text(player == null ? '下载并查看成片' : '重新读取成片'),
          ),
        ],
      ),
    ),
  );
}

class _ExecutionStatusView extends StatelessWidget {
  const _ExecutionStatusView({
    required this.execution,
    required this.origin,
    required this.verifiedJobTurn,
  });
  final String? verifiedJobTurn;
  final ConversationTurn? origin;

  String get _jobOwner {
    if (origin == null) return '';
    if (verifiedJobTurn == null) return '作业发起回合未确认 · ';
    return verifiedJobTurn == origin!.turnId ? '本轮发起的作业 · ' : '其他回合发起的作业 · ';
  }

  final ({TaskExecutionSnapshot snapshot, String? activity})? execution;

  @override
  Widget build(BuildContext context) {
    final current = execution?.snapshot;
    final activity = execution?.activity;
    final status = current?.status ?? TaskRuntimeStatus.unknown;
    final label = switch (status) {
      TaskRuntimeStatus.running when current?.rawStatus == 'queued' => '排队中',
      TaskRuntimeStatus.running => '执行中',
      TaskRuntimeStatus.completed => activity == null ? '执行已完成' : '已完成',
      TaskRuntimeStatus.failed => '执行失败',
      TaskRuntimeStatus.unknown => '执行状态未知',
    };
    final color = switch (status) {
      TaskRuntimeStatus.running => const Color(0xff315f9b),
      TaskRuntimeStatus.completed => const Color(0xff28754d),
      TaskRuntimeStatus.failed => const Color(0xffa33a3a),
      TaskRuntimeStatus.unknown => const Color(0xff6d6672),
    };
    final turnId = current?.assistantTurnId ?? verifiedJobTurn;
    final associations = <String>[
      if (current != null) '任务 ${current.taskId}',
      if (current?.jobId != null) '作业 ${current!.jobId}',
      if (current?.requestId != null) '请求 ${current!.requestId}',
      if (turnId != null) '回合 $turnId',
    ];
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              '$_jobOwner${activity ?? ''}$label',
              style: TextStyle(color: color, fontWeight: FontWeight.w600),
            ),
            if (activity == null && current?.stage != null)
              Text('阶段：${current!.stage}'),
            if (current?.progress != null) Text('进度：${current!.progress}%'),
            if (activity != null) const Text('制作状态未确认'),
            if (associations.isNotEmpty)
              Text(
                associations.join(' · '),
                style: const TextStyle(fontSize: 12),
              ),
            if (current != null && current.requestId == null && turnId == null)
              const Text(
                '本次主机回执未返回原请求或助手回合关联。',
                style: TextStyle(fontSize: 12),
              ),
            if (current?.reason != null)
              Text(
                current!.reason!,
                style: TextStyle(color: color, height: 1.4),
              ),
            if (current?.impact != null) Text('影响：${current!.impact}'),
            if (current?.repairAction != null)
              Text('处理：${current!.repairAction}'),
            if (status == TaskRuntimeStatus.unknown && current?.reason == null)
              const Text('主机没有返回可核验的执行状态，请刷新或查询原请求。'),
          ],
        ),
      ),
    );
  }
}

class _TraceStatusView extends StatelessWidget {
  const _TraceStatusView({required this.trace, required this.assistantTurnId});
  final AgentTraceSnapshot? trace;
  final String? assistantTurnId;

  @override
  Widget build(BuildContext context) {
    if (assistantTurnId == null) {
      return const Text('当前回执未提供助手回合 ID，Trace 状态未知。');
    }
    final current = trace;
    if (current == null) return const SizedBox.shrink();
    final summary = <String>[
      if (current.eventCount != null) '事件 ${current.eventCount}',
      if (current.durationMs != null) '耗时 ${current.durationMs}ms',
      if (current.usageStatus != null) '用量 ${current.usageStatus}',
    ];
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Text(
        current.reason == null
            ? 'Trace：${current.status ?? '未知'}${summary.isEmpty ? '' : ' · ${summary.join(' · ')}'}'
            : 'Trace：未知（${current.reason}）',
        style: const TextStyle(fontSize: 12),
      ),
    );
  }
}
