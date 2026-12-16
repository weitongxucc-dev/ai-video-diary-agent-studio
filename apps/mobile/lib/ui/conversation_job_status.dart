import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import '../data/command_draft.dart';
import '../data/host_api.dart';
import '../data/mobile_store.dart';
import 'companion_surfaces.dart';

/// Only the latest card per work is mounted. ListView can keep off-screen
/// children alive, so check the viewport before requesting job progress.
class ConversationJobStatus extends StatefulWidget {
  const ConversationJobStatus({
    super.key,
    required this.store,
    required this.taskId,
    required this.turnId,
    required this.taskStatus,
    this.playableVersion,
  });
  final MobileStore store;
  final String taskId;
  final String? turnId, taskStatus;
  final int? playableVersion;
  @override
  State<ConversationJobStatus> createState() => _ConversationJobStatusState();
}

class _ConversationJobStatusState extends State<ConversationJobStatus>
    with WidgetsBindingObserver {
  Timer? _timer;
  Object? _reading;
  late bool _connected;
  TaskExecutionSnapshot? _job;
  String? _error;
  late final String _scope = commandScope(widget.store.session!);

  @override
  void initState() {
    super.initState();
    _connected = widget.store.connected;
    widget.store.addListener(_connectionChanged);
    WidgetsBinding.instance.addObserver(this);
    _watch(WidgetsBinding.instance.lifecycleState == AppLifecycleState.resumed);
  }

  void _connectionChanged() {
    if (_connected == widget.store.connected) return;
    setState(() {
      _connected = widget.store.connected;
      _reading = null;
      _job = null;
      _error = null;
    });
    if (_connected) {
      WidgetsBinding.instance.addPostFrameCallback(
        (_) => unawaited(_refresh()),
      );
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) =>
      _watch(state == AppLifecycleState.resumed);

  void _watch(bool active) {
    _timer?.cancel();
    if (!active) {
      // A response begun before suspension cannot validate the resumed card.
      _reading = null;
      if (_job != null || _error != null) {
        setState(() {
          _job = null;
          _error = null;
        });
      }
      return;
    }
    WidgetsBinding.instance.addPostFrameCallback((_) => unawaited(_refresh()));
    WidgetsBinding.instance.ensureVisualUpdate();
    _timer = Timer.periodic(
      const Duration(seconds: 4),
      (_) => unawaited(_refresh()),
    );
  }

  bool get _current {
    if (!mounted || _timer?.isActive != true) return false;
    final session = widget.store.session;
    return session != null &&
        widget.store.connected &&
        commandScope(session) == _scope;
  }

  Future<void> _refresh() async {
    if (!_current ||
        _reading != null ||
        ModalRoute.of(context)?.isCurrent != true) {
      return;
    }
    final box = context.findRenderObject() as RenderBox;
    final viewport = RenderAbstractViewport.of(box);
    final bounds = MatrixUtils.transformRect(
      box.getTransformTo(viewport),
      box.paintBounds,
    );
    if (!viewport.paintBounds.overlaps(bounds)) return;
    final read = Object();
    _reading = read;
    bool isCurrent() => _current && _reading == read;
    try {
      final value = await widget.store.withSession((session) {
        if (!isCurrent()) throw const AppFailure('当前连接已变化。');
        return widget.store.api.taskJobProgress(session, widget.taskId);
      });
      if (isCurrent()) {
        setState(() {
          _error = null;
          _job = value;
        });
      }
    } on Exception {
      if (isCurrent()) {
        setState(() {
          _job = null;
          _error = '进度暂时无法读取，请刷新';
        });
      }
    } finally {
      if (_reading == read) _reading = null;
    }
  }

  @override
  void dispose() {
    _timer?.cancel();
    widget.store.removeListener(_connectionChanged);
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  String? get _label {
    if (!widget.store.connected) return '已离线';
    if (_error != null) return _error!;
    final job = _job;
    if (job == null) return widget.playableVersion == null ? '正在查看进度' : null;
    if (needsDesktopConfirmation(widget.taskStatus, job.status)) {
      return '请在电脑打开作品，确认下一步';
    }
    if (job.jobId == null) {
      if (widget.playableVersion != null) return null;
      return widget.taskStatus == 'completed'
          ? '请刷新查看当前版本'
          : '作品${taskStatusLabel(widget.taskStatus)}';
    }
    final progressText = workProgressText(
      job,
      activity: workActivityName(job.stage),
      requestTurn: widget.turnId,
      owner: job.assistantTurnId,
    );
    final label = widget.turnId == null ? '作品进度 · $progressText' : progressText;
    final progress = job.progress;
    if (job.rawStatus == 'running' &&
        progress != null &&
        progress >= 0 &&
        progress <= 100) {
      return '$label $progress%';
    }
    return label;
  }

  @override
  Widget build(BuildContext context) {
    final status = _label;
    final version = widget.playableVersion;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (status != null) Text(status),
        Text(
          version != null
              ? '作品当前第 $version 版可播放'
              : widget.store.connected
              ? '查看进度和结果'
              : '查看连接状态',
          style: const TextStyle(color: blue, fontSize: 13),
        ),
      ],
    );
  }
}

bool needsDesktopConfirmation(String? taskStatus, TaskRuntimeStatus status) =>
    taskStatus == 'waiting_for_user' &&
    status != TaskRuntimeStatus.running &&
    status != TaskRuntimeStatus.failed;

// Only /job-runs supplies a kind. /execution uses stage for a production step.
String? workActivityName(String? kind) => switch (kind) {
  'creation_task_media' => '媒体预览与处理',
  'quality_check' => '质检',
  _ => null,
};

String workProgressText(
  TaskExecutionSnapshot current, {
  required String? activity,
  required String? requestTurn,
  required String? owner,
}) {
  // Even a matching request identifies a step, never a playable version.
  final scope = requestTurn == null
      ? ''
      : owner == null
      ? '作品进度 · '
      : owner == requestTurn
      ? '这条请求 · '
      : '另一条请求 · ';
  final status = switch (current.rawStatus) {
    'queued' => '${activity ?? ''}排队中',
    'running' => activity == null ? '正在处理' : '$activity进行中',
    'succeeded' || 'completed' => activity == null ? '这一步已完成' : '$activity已完成',
    'failed' => '${activity ?? '处理'}失败',
    'cancelled' => '${activity ?? '处理'}已取消',
    'interrupted' => '${activity ?? '处理'}已中断',
    _ => '${activity ?? '进度'}暂时无法确认',
  };
  return '$scope$status';
}
