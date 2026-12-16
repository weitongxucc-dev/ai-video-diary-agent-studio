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
import 'companion_surfaces.dart';
import 'conversation_job_status.dart'
    show needsDesktopConfirmation, workActivityName, workProgressText;

class TaskResultSheet extends StatefulWidget {
  const TaskResultSheet({
    super.key,
    required this.store,
    required this.taskId,
    this.origin,
    this.createPlayer = VideoPlayerController.file,
    this.playbackDirectory = getTemporaryDirectory,
  });
  final MobileStore store;
  final String taskId;
  final ConversationTurn? origin;
  final VideoPlayerController Function(File) createPlayer;
  final Future<Directory> Function() playbackDirectory;
  @override
  State<TaskResultSheet> createState() => _TaskResultSheetState();
}

class _TaskResultSheetState extends State<TaskResultSheet>
    with WidgetsBindingObserver {
  Map<String, dynamic>? task, _taskAtSyncStart;
  ({TaskExecutionSnapshot snapshot, String? activity})? execution;
  AgentTraceSnapshot? trace;
  String? verifiedJobTurn;
  ({VideoPlayerController controller, File file})? playback;
  VideoPlayerController? get player => playback?.controller;

  // Only retire the private preview created for this controller. A late
  // release must not touch another download, a user export or a source file.
  Future<void> _release(VideoPlayerController? controller, File? file) async {
    try {
      await controller?.dispose();
    } finally {
      if (file != null && await file.exists()) await file.delete();
    }
  }

  String? error;
  Object? _operation;
  bool get loading => _operation != null;
  late bool _connected;
  bool _backgrounded = false, _refreshScheduled = false;
  int downloaded = 0;
  int? total;
  late final String binding;
  String get _binding =>
      widget.store.session == null ? '' : commandScope(widget.store.session!);
  bool get _current =>
      mounted && !_backgrounded && binding == _binding && _connected;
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
    final store = widget.store;
    final connected = binding == _binding && store.connected;
    final previous = _taskAtSyncStart;
    _taskAtSyncStart = connected && store.loading ? task : null;
    if (connected == _connected) {
      if (!connected) {
        setState(() {});
      } else if (!store.loading &&
          previous != null &&
          identical(task, previous) &&
          playableSequence(previous) != null) {
        // A list read started before this detail was opened or replaced
        // cannot invalidate it. A missing row is not proof of a new version.
        final latest = store.tasks
            .where(
              (item) =>
                  item['id'] == widget.taskId &&
                  item['workspace_id'] == previous['workspace_id'],
            )
            .firstOrNull;
        if (latest != null &&
            (latest['output_ready'] == false ||
                (playableSequence(latest) != null && !_sameVersion(latest)))) {
          _dropResult('电脑上的成片状态已变化。');
          _refreshVisible();
        }
      }
      return;
    }
    _connected = connected;
    if (connected) {
      unawaited(_load());
      return;
    }
    _dropResult(null);
  }

  // Invalidate any pending read or download before releasing its old player.
  void _dropResult(String? message) {
    _operation = null;
    downloaded = 0;
    total = null;
    error = message;
    unawaited(_replaceTask(null));
  }

  void _refreshVisible() {
    if (_backgrounded || _refreshScheduled) return;
    _refreshScheduled = true;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      _refreshScheduled = false;
      if (_current && ModalRoute.of(context)?.isCurrent == true) {
        unawaited(_load());
      }
    });
    WidgetsBinding.instance.ensureVisualUpdate();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      if (!_backgrounded) return;
      _backgrounded = false;
      _refreshVisible();
      return;
    }
    unawaited(player?.pause());
    if (state == AppLifecycleState.inactive || _backgrounded) return;
    _backgrounded = true;
    // A read or download started before the app left the foreground cannot
    // validate the result when it comes back. Keep a fully loaded same-version
    // player paused until the fresh snapshot confirms it.
    setState(() {
      _operation = null;
      downloaded = 0;
      total = null;
    });
  }

  bool _sameVersion(Map<String, dynamic> next) =>
      next['current_timeline_version_id'] ==
          task?['current_timeline_version_id'] &&
      next['timeline_sequence'] == task?['timeline_sequence'];

  // A player holds the file accepted for this task snapshot. Drop it before
  // waiting on any slower execution or trace reads for a different version.
  Future<void> _replaceTask(Map<String, dynamic>? next) async {
    final keep =
        next != null && playableSequence(next) != null && _sameVersion(next);
    final stale = keep ? null : playback;
    setState(() {
      task = next;
      if (!keep) {
        playback = null;
        execution = null;
        verifiedJobTurn = null;
        trace = null;
      }
    });
    if (stale != null) {
      try {
        await stale.controller.pause();
      } finally {
        await _release(stale.controller, stale.file);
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
              activity = workActivityName(runtime.stage);
              // The fallback already supplied this job's scoped progress.
              if (widget.origin?.taskId == widget.taskId &&
                  widget.origin?.turnId != null &&
                  runtime.jobId != null) {
                jobTurn = runtime.assistantTurnId;
              }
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
      if (isCurrent()) setState(() => error = _failureHint(failure));
    } on AuthenticationFailure catch (failure) {
      if (isCurrent() && !failure.retryable) await _replaceTask(null);
      if (isCurrent()) setState(() => error = _failureHint(failure));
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
      final directory = await widget.playbackDirectory();
      if (!isCurrent()) return;
      final preview = File('${directory.path}/result-${newRequestId()}.mp4');
      file = preview;
      await widget.store.withSession((session) async {
        if (!isCurrent()) return;
        await widget.store.api.downloadOutput(
          session,
          widget.taskId,
          preview,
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
      candidate = widget.createPlayer(preview);
      await candidate.initialize();
      if (!isCurrent()) return;
      final previous = playback;
      final next = (controller: candidate, file: preview);
      setState(() => playback = next);
      candidate = null;
      file = null;
      if (previous != null) await _release(previous.controller, previous.file);
      // Only the explicit download-and-play action starts playback.
      if (mounted &&
          isCurrent() &&
          WidgetsBinding.instance.lifecycleState == AppLifecycleState.resumed &&
          ModalRoute.of(context)?.isCurrent == true) {
        await player!.play();
      }
    } on AppFailure catch (failure) {
      if (isCurrent() &&
          (failure.accessUnavailable || failure.statusCode == 409)) {
        await _replaceTask(null);
      }
      if (isCurrent()) setState(() => error = _failureHint(failure));
    } on AuthenticationFailure catch (failure) {
      if (isCurrent() && !failure.retryable) await _replaceTask(null);
      if (isCurrent()) setState(() => error = _failureHint(failure));
    } on Exception {
      if (isCurrent()) setState(() => error = '成片尚不能播放，请检查连接后重新下载。');
    } finally {
      await _release(candidate, file);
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
    final active = playback;
    if (active != null) unawaited(_release(active.controller, active.file));
    super.dispose();
  }

  String get _versionLabel {
    final sequence = task?['timeline_sequence'];
    final version = sequence is int && sequence > 0
        ? '作品当前第 $sequence 版'
        : '作品当前版本';
    if (widget.origin == null || playableSequence(task) == null) return version;
    // A later desktop edit can render a new version under the same job.
    return '$version\n这版成片不一定对应这条请求。';
  }

  String _failureHint(Object failure) => switch (failure) {
    AppFailure(statusCode: 403) => '当前账号未获授权，请在电脑检查成员权限。',
    AppFailure(statusCode: 409) => '作品版本已变化，请刷新后再下载。',
    AppFailure(accessUnavailable: true) ||
    AuthenticationFailure(retryable: false) => '无法访问这部作品，请检查电脑连接和当前账号。',
    _ => '暂时无法读取作品，请检查连接后重试。',
  };

  Widget _preview() {
    final video = player;
    if (video != null && video.value.isInitialized) {
      final duration = video.value.duration;
      return Column(
        children: [
          ConstrainedBox(
            constraints: BoxConstraints(
              maxHeight: MediaQuery.sizeOf(context).height * .43,
            ),
            child: AspectRatio(
              aspectRatio: video.value.aspectRatio,
              child: VideoPlayer(video),
            ),
          ),
          if (duration > Duration.zero)
            Text(
              '${duration.inMinutes}:${(duration.inSeconds % 60).toString().padLeft(2, '0')}',
            ),
        ],
      );
    }
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 20),
      child: Text(
        binding != _binding
            ? '连接身份已变化，请返回进度重新打开作品。'
            : !_connected
            ? widget.store.reconnectHint
            : task == null
            ? (loading ? '正在读取作品' : '请刷新作品状态')
            : playableSequence(task) != null
            ? '当前作品有可播放成片'
            : task?['output_ready'] == true
            ? '还不能确认成片版本，请刷新作品状态。'
            : '当前版本尚无可播放成片',
        textAlign: TextAlign.center,
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final video = player;
    final ready = _connected && playableSequence(task) != null;
    final refresh =
        loading || binding != _binding || (!_connected && widget.store.loading)
        ? null
        : _connected
        ? _load
        : widget.store.refresh;
    if (!_connected) {
      final cachedName = binding != _binding || widget.store.accessError != null
          ? null
          : widget.store.tasks
                    .where(
                      (item) =>
                          item['id'] == widget.taskId &&
                          item['workspace_id'] ==
                              widget.store.session?.workspaceId,
                    )
                    .firstOrNull?['name']
                as String?;
      return SafeArea(
        top: false,
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Row(
                children: [
                  Expanded(
                    child: Text(
                      cachedName ?? '作品进度与成片',
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                    ),
                  ),
                  IconButton(
                    tooltip: '关闭作品',
                    onPressed: () => Navigator.pop(context),
                    icon: const Icon(Icons.close),
                  ),
                ],
              ),
              _preview(),
              if (binding == _binding)
                FilledButton(onPressed: refresh, child: const Text('重新连接')),
            ],
          ),
        ),
      );
    }
    return SizedBox(
      height: MediaQuery.sizeOf(context).height * .84,
      child: Padding(
        padding: EdgeInsets.fromLTRB(
          20,
          12,
          20,
          12 + MediaQuery.paddingOf(context).bottom,
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    task?['name'] as String? ?? '作品进度与成片',
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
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
            Expanded(
              child: SingleChildScrollView(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    if (task != null) Text(_versionLabel),
                    _preview(),
                    if (downloaded > 0)
                      Text(
                        '正在接收成片 ${(downloaded / 1048576).toStringAsFixed(1)} MB${total == null ? '' : ' / ${(total! / 1048576).toStringAsFixed(1)} MB'}',
                      ),
                    if (error != null)
                      Text(
                        error!,
                        style: const TextStyle(color: Color(0xffa33a3a)),
                      ),
                    if (execution != null)
                      _ExecutionStatusView(
                        execution: execution!,
                        origin: widget.origin,
                        verifiedJobTurn: verifiedJobTurn,
                        trace: trace,
                        ready: ready,
                        taskStatus: task?['status'] as String?,
                      ),
                  ],
                ),
              ),
            ),
            if (ready)
              Wrap(
                alignment: WrapAlignment.center,
                children: [
                  TextButton(onPressed: refresh, child: const Text('刷新作品状态')),
                  if (video != null)
                    TextButton(
                      onPressed: loading || !_current ? null : _download,
                      child: const Text('重新读取成片'),
                    ),
                ],
              ),
            if (video != null)
              ValueListenableBuilder<VideoPlayerValue>(
                valueListenable: video,
                builder: (context, value, _) => FilledButton.icon(
                  onPressed: !_current || loading
                      ? null
                      : value.isPlaying
                      ? video.pause
                      : video.play,
                  icon: Icon(value.isPlaying ? Icons.pause : Icons.play_arrow),
                  label: Text(value.isPlaying ? '暂停' : '播放'),
                ),
              )
            else if (ready)
              FilledButton.icon(
                onPressed: loading || !_current ? null : _download,
                icon: const Icon(Icons.play_arrow),
                label: const Text('下载并播放'),
              )
            else
              FilledButton(
                onPressed: refresh,
                child: Text(_connected ? '刷新作品状态' : '重新连接'),
              ),
          ],
        ),
      ),
    );
  }
}

class _ExecutionStatusView extends StatelessWidget {
  const _ExecutionStatusView({
    required this.execution,
    required this.origin,
    required this.verifiedJobTurn,
    required this.trace,
    required this.ready,
    required this.taskStatus,
  });
  final String? verifiedJobTurn;
  final AgentTraceSnapshot? trace;
  final bool ready;
  final String? taskStatus;
  final ConversationTurn? origin;

  String get _jobOwner {
    if (origin == null) return '';
    if (verifiedJobTurn == null) return '作业发起回合未确认 · ';
    return verifiedJobTurn == origin!.turnId ? '本轮发起的作业 · ' : '其他回合发起的作业 · ';
  }

  final ({TaskExecutionSnapshot snapshot, String? activity}) execution;

  @override
  Widget build(BuildContext context) {
    final current = execution.snapshot;
    final activity = execution.activity;
    final status = current.status;
    final showConfirmation = needsDesktopConfirmation(taskStatus, status);
    final label = switch (status) {
      TaskRuntimeStatus.running when current.rawStatus == 'queued' => '排队中',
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

    final turnId = current.assistantTurnId ?? verifiedJobTurn;
    final associations = <String>[
      '任务 ${_identifier(current.taskId)}',
      if (current.jobId != null) '作业 ${_identifier(current.jobId!)}',
      if (current.requestId != null) '请求 ${_identifier(current.requestId!)}',
      if (turnId != null) '回合 ${_identifier(turnId)}',
    ];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (!ready && showConfirmation)
          const Text('请在电脑打开作品，确认下一步。')
        else if (!ready) ...[
          Text(
            workProgressText(
              current,
              activity: activity,
              requestTurn: origin?.turnId,
              owner: verifiedJobTurn,
            ),
            style: TextStyle(color: color, fontWeight: FontWeight.w600),
          ),
          if (current.progress != null) Text('进度：${current.progress}%'),
          if (activity != null) const Text('制作状态未确认'),
          if (status == TaskRuntimeStatus.failed)
            const Text('请在电脑打开作品，查看原因和下一步。')
          else if (status == TaskRuntimeStatus.unknown ||
              activity != null ||
              status == TaskRuntimeStatus.completed)
            const Text('请刷新查看最新制作状态。'),
        ],
        ExpansionTile(
          tilePadding: EdgeInsets.zero,
          expandedAlignment: Alignment.centerLeft,
          expandedCrossAxisAlignment: CrossAxisAlignment.start,
          title: const Text('问题详情', style: TextStyle(fontSize: 14)),
          children: [
            if (ready || showConfirmation || origin != null)
              Text(
                '$_jobOwner${activity ?? ''}$label',
                style: TextStyle(color: color),
              ),
            if ((ready || showConfirmation) && current.progress != null)
              Text('进度：${current.progress}%'),
            if ((ready || showConfirmation) && activity != null)
              const Text('制作状态未确认'),
            if (activity == null &&
                const {
                  'render',
                  'topic',
                  'montage',
                  'review',
                  'script',
                  'subtitle',
                  'narration',
                  'publish',
                }.contains(current.stage))
              Text('阶段：${current.stage}'),
            Text(
              associations.join(' · '),
              style: const TextStyle(fontSize: 12),
            ),
            _TraceStatusView(trace: trace, assistantTurnId: turnId),
          ],
        ),
      ],
    );
  }

  String _identifier(String id) {
    if (!RegExp(r'^[a-zA-Z0-9_-]+$').hasMatch(id)) return '已隐藏';
    return id.length > 8 ? '…${id.substring(id.length - 8)}' : id;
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
      if (const {
        'known',
        'unknown',
        'reported',
        'estimated',
      }.contains(current.usageStatus))
        '用量 ${current.usageStatus}',
    ];
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Text(
        current.reason == null
            ? 'Trace：${const {'running', 'completed', 'failed', 'stopped'}.contains(current.status) ? current.status : '未知'}${summary.isEmpty ? '' : ' · ${summary.join(' · ')}'}'
            : 'Trace：暂不可用',
        style: const TextStyle(fontSize: 12),
      ),
    );
  }
}
