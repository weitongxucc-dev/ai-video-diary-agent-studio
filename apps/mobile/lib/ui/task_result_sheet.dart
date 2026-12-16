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
  bool _detailsOpen = false;
  Future<AgentTraceSnapshot?>? _details;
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
      _details = null;
      downloaded = 0;
      total = null;
    });
  }

  bool _sameVersion(Map<String, dynamic> next) =>
      next['current_timeline_version_id'] ==
          task?['current_timeline_version_id'] &&
      next['timeline_sequence'] == task?['timeline_sequence'];

  // A player holds the file accepted for this task snapshot. Drop it before
  // waiting on any slower execution reads for a different version.
  Future<void> _replaceTask(Map<String, dynamic>? next) async {
    final keep =
        next != null && playableSequence(next) != null && _sameVersion(next);
    final stale = keep ? null : playback;
    setState(() {
      task = next;
      if (next == null) _detailsOpen = false;
      if (!keep) {
        playback = null;
        execution = null;
        verifiedJobTurn = null;
        _details = null;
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
      _details = null;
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
        return (
          execution: (snapshot: runtime, activity: activity),
          jobTurn: jobTurn,
        );
      });
      if (isCurrent() && loaded != null) {
        setState(() {
          execution = loaded.execution;
          verifiedJobTurn = loaded.jobTurn;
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
      if (isCurrent()) {
        setState(() => _operation = null);
        _loadDetails();
      }
    }
  }

  String? get _detailsTurn {
    final snapshot = execution?.snapshot;
    if (snapshot == null || snapshot.jobId == null) return null;
    return widget.origin == null ? snapshot.assistantTurnId : verifiedJobTurn;
  }

  void _toggleDetails(bool open) {
    setState(() {
      _detailsOpen = open;
      _details = null;
    });
    if (open) _loadDetails();
  }

  void _loadDetails() {
    final turn = _detailsTurn;
    if (!_current ||
        !_detailsOpen ||
        loading ||
        _details != null ||
        turn == null) {
      return;
    }
    late final Future<AgentTraceSnapshot?> read;
    bool isCurrent() => _current && _details == read;
    read = (() async {
      try {
        return await widget.store.withSession((session) async {
          if (!isCurrent() || commandScope(session) != binding) {
            return null;
          }
          try {
            return await widget.store.api.assistantTurnTrace(session, turn);
          } on AppFailure {
            // The original conversation can deny details for a visible work.
            return null;
          }
        });
      } on Exception catch (failure) {
        if (isCurrent() &&
            (failure is AppFailure && failure.accessUnavailable ||
                failure is AuthenticationFailure && !failure.retryable)) {
          _dropResult(_failureHint(failure));
        }
        return null;
      }
    })();
    setState(() {
      _details = read;
    });
  }

  Future<void> _download() async {
    if (loading || !_current) return;
    final operation = Object();
    bool isCurrent() => _current && _operation == operation;
    setState(() {
      _operation = operation;
      // The download rechecks access. Fence off earlier details answers.
      _details = null;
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
        _loadDetails();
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
                        detailsOpen: _detailsOpen,
                        onDetailsChanged: _toggleDetails,
                        details: _details,
                        hasDetailsTurn: _detailsTurn != null,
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
    required this.detailsOpen,
    required this.onDetailsChanged,
    required this.details,
    required this.hasDetailsTurn,
    required this.ready,
    required this.taskStatus,
  });
  final String? verifiedJobTurn;
  final Future<AgentTraceSnapshot?>? details;
  final ValueChanged<bool> onDetailsChanged;
  final bool ready, detailsOpen, hasDetailsTurn;
  final String? taskStatus;
  final ConversationTurn? origin;

  final ({TaskExecutionSnapshot snapshot, String? activity}) execution;

  @override
  Widget build(BuildContext context) {
    final current = execution.snapshot;
    final activity = execution.activity;
    final status = current.status;
    final showConfirmation = needsDesktopConfirmation(taskStatus, status);
    final label = workProgressText(
      current,
      activity: activity,
      requestTurn: origin?.turnId,
      owner: verifiedJobTurn,
    );
    final color = switch (status) {
      TaskRuntimeStatus.running => const Color(0xff315f9b),
      TaskRuntimeStatus.completed => const Color(0xff28754d),
      TaskRuntimeStatus.failed => const Color(0xffa33a3a),
      TaskRuntimeStatus.unknown => const Color(0xff6d6672),
    };

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (!ready && showConfirmation)
          const Text('请在电脑打开作品，确认下一步。')
        else if (!ready) ...[
          Text(
            label,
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
          initiallyExpanded: detailsOpen,
          onExpansionChanged: onDetailsChanged,
          tilePadding: EdgeInsets.zero,
          expandedAlignment: Alignment.centerLeft,
          expandedCrossAxisAlignment: CrossAxisAlignment.start,
          title: const Text('问题详情', style: TextStyle(fontSize: 14)),
          children: [
            if (ready || showConfirmation)
              Text(label, style: TextStyle(color: color)),
            if ((ready || showConfirmation) && current.progress != null)
              Text('进度：${current.progress}%'),
            if ((ready || showConfirmation) && activity != null)
              const Text('制作状态未确认'),
            if (detailsOpen)
              _ProblemDetailView(details: details, hasTurn: hasDetailsTurn),
          ],
        ),
      ],
    );
  }
}

class _ProblemDetailView extends StatelessWidget {
  const _ProblemDetailView({required this.details, required this.hasTurn});
  final Future<AgentTraceSnapshot?>? details;
  final bool hasTurn;

  @override
  Widget build(BuildContext context) {
    if (!hasTurn) return const Text('没有可核实的相关处理记录。');
    return FutureBuilder<AgentTraceSnapshot?>(
      future: details,
      builder: (context, snapshot) {
        if (snapshot.connectionState != ConnectionState.done) {
          return const Text('正在读取处理详情。');
        }
        final current = snapshot.data;
        if (current == null) return const Text('处理详情暂时无法查看。');
        final status = switch (current.status) {
          'running' => '处理仍在进行',
          'completed' => '处理记录已结束',
          'failed' => '处理未完成',
          'stopped' => '处理已停止',
          _ => '处理状态暂时无法确认',
        };
        final usage = switch (current.usageStatus) {
          'known' || 'reported' => '用量已记录',
          'estimated' => '用量为估算',
          'unknown' => '用量暂未核实',
          _ => null,
        };
        return Text(
          [
            status,
            if ((current.eventCount ?? -1) >= 0) '记录 ${current.eventCount} 条',
            if ((current.durationMs ?? -1) >= 0)
              '处理耗时 ${current.durationMs} 毫秒',
            ?usage,
          ].join(' · '),
        );
      },
    );
  }
}
