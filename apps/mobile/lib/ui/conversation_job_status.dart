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
  });
  final MobileStore store;
  final String taskId;
  final String? turnId, taskStatus;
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
    if (!active) return;
    WidgetsBinding.instance.addPostFrameCallback((_) => unawaited(_refresh()));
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
          _error = '作业进度暂不可用';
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

  String get _label {
    if (!widget.store.connected) return '已离线';
    if (_error != null) return _error!;
    final job = _job;
    if (job == null) return '正在读取作业';
    if (job.jobId == null) {
      return '作品${taskStatusLabel(widget.taskStatus)}，暂无当前作业';
    }
    final kind = switch (job.stage) {
      'creation_task_media' => '媒体预览与处理',
      'quality_check' => '质检',
      _ => null,
    };
    final subject = switch (job.assistantTurnId) {
      null => kind ?? '作品当前作业',
      final id when id == widget.turnId => '本轮发起的${kind ?? '作业'}',
      _ => '其他回合发起的${kind ?? '作业'}',
    };
    final progress = job.progress;
    final status = switch (job.rawStatus) {
      'queued' => '排队中',
      'running' =>
        progress != null && progress >= 0 && progress <= 100
            ? '执行中 $progress%'
            : '执行中',
      'succeeded' || 'completed' => '已完成',
      'failed' => '失败',
      'cancelled' => '已取消',
      'interrupted' => '已中断',
      _ => '状态未知',
    };
    // The current preview or quality check can predate this conversation turn.
    if (kind != null && job.assistantTurnId == null && widget.turnId != null) {
      return '$subject$status（未确认与本轮有关）';
    }
    return '$subject$status';
  }

  @override
  Widget build(BuildContext context) => Text('$_label · 查看进度和结果');
}
