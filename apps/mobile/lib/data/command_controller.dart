import 'dart:async';
import 'package:flutter/foundation.dart';
import 'auth_session.dart';
import 'command_draft.dart';
import 'host_api.dart';
import 'mobile_store.dart';
import 'mobile_transfer.dart';
import 'request_id.dart';

class CommandController extends ChangeNotifier {
  CommandController(this.store, {CommandDraftRepository? repository})
    : _repository = repository ?? CommandDraftRepository() {
    store.addListener(_syncBinding);
    _syncBinding();
  }

  final MobileStore store;
  final CommandDraftRepository _repository;
  String? _scope;
  int _generation = 0;
  bool _watching = false, _connected = false, _reading = false;
  Timer? _timer;
  CommandDraft draft = const CommandDraft();
  ConversationHistory? _history;
  ConversationTurn? _latest;
  // A new send replaces the outgoing bubble, never a confirmed reply that
  // conversation history has not caught up with yet.
  final _receipts = <String, ConversationTurn>{};
  String? error, historyError;
  CommandDraft? _failedDraftSave;
  String? get draftSaveError =>
      identical(_failedDraftSave, draft) ? '草稿尚未保存，请检查手机存储。' : null;
  bool ready = false, busy = false;
  static const _changed = '电脑对话已切换。请点顶部重新选择目标，原文已保留。';
  static const _unconfirmed = '新对话尚未确认，请点顶部重新选择。草稿已保留。';
  String? targetNotice;
  bool get targetChanged => targetNotice != null;
  bool _posting = false, _accessDenied = false, _openingHome = false;
  bool _savingReceipt = false;
  // Cancelling a read must not replace a focused field or its IME composition.
  int _inputRevision = 0;
  int get inputRevision => _inputRevision;
  bool get canEdit => ready && !_posting;
  bool get pending => draft.requestId != null;
  bool get locked => !ready || busy || pending;
  bool get loaded => _history != null;
  bool get available => draft.taskId == null || tasks.containsKey(draft.taskId);
  bool get canSend =>
      !locked &&
      !targetChanged &&
      loaded &&
      store.connected &&
      available &&
      draft.valid &&
      !turns.any((t) => t.status == CommandStatus.running);
  Map<String, String> get tasks => {
    for (final task in store.tasks)
      if (task['workspace_id'] == store.session?.workspaceId)
        task['id'] as String: task['name'] as String,
  };

  List<ConversationTurn> get turns {
    final previous = _history?.turns ?? const <ConversationTurn>[];
    final local = _latest;
    if (_receipts.isEmpty && local == null) return previous;
    final merged = List.of(previous);
    for (final receipt in _receipts.values) {
      final index = previous.indexWhere(receipt.matches);
      if (index < 0) {
        merged.add(receipt);
        continue;
      }
      final row = previous[index];
      if (row.status != CommandStatus.running ||
          receipt.turnId == null ||
          receipt.turnId != row.turnId ||
          receipt.requestId != row.requestId) {
        continue;
      }
      merged[index] = ConversationTurn(
        turnId: row.turnId,
        requestId: row.requestId,
        message: row.message,
        createdAt: row.createdAt,
        taskId: row.taskId,
        status: receipt.status,
        reply: receipt.reply,
        replyOnly: receipt.replyOnly,
        modelBillingRequired: receipt.modelBillingRequired,
      );
    }
    if (local != null && !merged.any(local.matches)) merged.add(local);
    return merged;
  }

  void watch(bool active) {
    _watching = active;
    _timer?.cancel();
    if (active) {
      _timer = Timer.periodic(
        const Duration(seconds: 4),
        (_) => unawaited(sync()),
      );
      unawaited(sync());
    } else {
      _invalidateRead();
    }
  }

  void _invalidateRead() {
    // A received result must finish saving or report the storage failure.
    if (!_reading || _savingReceipt) return;
    // The next sync can query again without replacing the focused draft.
    _generation++;
    _reading = busy = false;
  }

  void _resetTarget() {
    _generation++;
    _inputRevision++;
    targetNotice = null;
    _reading = busy = _posting = _openingHome = _savingReceipt = false;
    _clearTurns();
    historyError = error = null;
    _failedDraftSave = null;
  }

  void _clearTurns() {
    _latest = null;
    _receipts.clear();
    _history = null;
  }

  void _syncBinding() {
    final session = store.session;
    final scope = session == null ? null : commandScope(session);
    final reconnect = !_connected && store.connected;
    _connected = store.connected;
    final denied = !_accessDenied && store.accessError != null;
    _accessDenied = store.accessError != null;
    if (scope != _scope) {
      _scope = scope;
      _resetTarget();
      ready = false;
      draft = const CommandDraft();
      if (scope != null) unawaited(restore());
    } else if (denied && ready) {
      // Keep the bound draft, but fence off pre-denial history and receipts.
      final notice = _openingHome ? _unconfirmed : targetNotice;
      _resetTarget();
      targetNotice = notice;
    } else if (!store.connected && _openingHome) {
      // A reconnect cannot determine whether the computer created a new home.
      _generation++;
      _openingHome = busy = _posting = false;
      targetNotice = _unconfirmed;
    } else if (!store.connected && _reading) {
      _invalidateRead();
    } else if (reconnect) {
      unawaited(sync());
    }
    notifyListeners();
  }

  Future<void> restore() async {
    final generation = _generation;
    error = null;
    notifyListeners();
    try {
      final saved = await _repository.read(_scope!);
      if (generation != _generation) return;
      draft = saved;
      if (pending && !_accessDenied) _latest = _outgoing(saved);
      ready = true;
      unawaited(sync());
    } on Exception {
      if (generation == _generation) error = '无法读取上次指令，请检查手机存储后重试。';
    } finally {
      if (generation == _generation) notifyListeners();
    }
  }

  void edit(String message) {
    if (!canEdit) return;
    if (pending) {
      _change(
        CommandDraft(
          message: draft.message,
          followUp: message,
          taskId: draft.taskId,
          conversationId: draft.conversationId,
          requestId: draft.requestId,
          videos: draft.videos,
        ),
      );
      return;
    }
    _change(
      CommandDraft(
        message: message,
        taskId: draft.taskId,
        videos: draft.videos,
        conversationId: message.trim().isEmpty && draft.videos.isEmpty
            ? null
            : draft.conversationId ?? _history?.id,
      ),
    );
  }

  String? get videoBlockReason {
    if (!ready) return '请先在对话里确认原草稿。';
    if (busy || pending) return '上一条指令还在确认，请先查看原对话。';
    if (targetChanged) return targetNotice;
    if (draft.taskId != null) return '当前对话指定了作品，请先回到首页对话。';
    if (draft.videos.isNotEmpty) return '草稿里已有视频，请先查看或移除后再添加。';
    return null;
  }

  bool attachVideos(List<TransferDraft> batch) {
    final session = store.session;
    if (session == null ||
        !store.connected ||
        store.accessError != null ||
        videoBlockReason != null ||
        batch.isEmpty ||
        batch.length > CommandDraft.maxVideos) {
      return false;
    }
    final ids = <String>{};
    final videos = <CommandVideo>[];
    for (final row in batch) {
      final receipt = row.receipt;
      if (!row.belongsTo(session.samplingBinding) ||
          !isCommandUuid(row.requestId) ||
          !ids.add(row.requestId.toLowerCase()) ||
          row.filename.isEmpty ||
          receipt == null ||
          receipt.state != 'completed' ||
          receipt.receivedBytes != row.byteLength ||
          (receipt.assetId?.isEmpty ?? true)) {
        return false;
      }
      try {
        row.verify(receipt);
      } on FormatException {
        return false;
      }
      videos.add((requestId: row.requestId, filename: row.filename));
    }
    _change(
      CommandDraft(
        message: draft.message,
        conversationId: draft.conversationId ?? _history?.id,
        videos: List.unmodifiable(videos),
      ),
    );
    return true;
  }

  void removeVideo(CommandVideo video) {
    if (locked || !draft.videos.contains(video)) return;
    final remaining = [...draft.videos]..remove(video);
    _change(
      CommandDraft(
        message: draft.message,
        conversationId: remaining.isEmpty && draft.message.trim().isEmpty
            ? null
            : draft.conversationId,
        videos: List.unmodifiable(remaining),
      ),
    );
  }

  // Capture what the user saw before opening the destination picker. A later
  // background sync must not silently advance the comparison point.
  HomeOrigin? get homeOrigin {
    final history = _history;
    final id = history?.id;
    final last = history?.turns.lastOrNull?.turnId;
    if (draft.taskId != null || id == null || last == null) return null;
    return (conversationId: id, lastTurnId: last);
  }

  bool canOpenHome(HomeOrigin from) =>
      !locked &&
      !targetChanged &&
      store.connected &&
      !store.loading &&
      !_accessDenied &&
      store.session != null &&
      commandScope(store.session!) == _scope &&
      historyError == null &&
      _latest == null &&
      _receipts.isEmpty &&
      homeOrigin == from &&
      (draft.conversationId == null ||
          draft.conversationId == from.conversationId) &&
      !_history!.turns.any((turn) => turn.status == CommandStatus.running);

  Future<void> openHome(HomeOrigin from) async {
    if (!canOpenHome(from)) return;
    final generation = ++_generation;
    _reading = false;
    _openingHome = busy = _posting = true;
    error = null;
    notifyListeners();
    try {
      final fresh = await store.withSession((session) async {
        if (generation != _generation) return null;
        final context = await store.api.commandContext(
          session,
          null,
          newHomeFrom: from,
        );
        if (generation != _generation) return null;
        final home = await store.api.conversation(session, null);
        if (home.id != context['conversation_id'] || home.turns.isNotEmpty) {
          throw const AppFailure(_unconfirmed);
        }
        return home;
      });
      if (generation != _generation || fresh == null) return;
      _resetTarget();
      _history = fresh;
      _change(
        CommandDraft(
          conversationId: fresh.id,
          message: draft.message,
          videos: draft.videos,
        ),
      );
    } on AppFailure catch (failure) {
      if (generation != _generation) return;
      if (failure.accessUnavailable) _clearTurns();
      targetNotice =
          failure.accessUnavailable ||
              failure.code == AppFailure.commandConflict
          ? '${failure.message} 请点顶部重新选择。'
          : _unconfirmed;
    } on AuthenticationFailure catch (failure) {
      if (generation != _generation) return;
      if (!failure.retryable) _clearTurns();
      targetNotice = '${failure.message} 请点顶部重新选择。';
    } finally {
      if (generation == _generation) {
        _openingHome = busy = _posting = false;
        notifyListeners();
      }
    }
  }

  bool canSelect(String? taskId) =>
      !locked && (taskId == null || draft.videos.isEmpty);

  void select(String? taskId) {
    if (!canSelect(taskId)) return;
    _resetTarget();
    _change(
      CommandDraft(
        message: draft.message,
        taskId: taskId,
        videos: draft.videos,
      ),
    );
    unawaited(sync());
  }

  void _change(CommandDraft next) {
    draft = next;
    _failedDraftSave = null;
    if (!pending) error = null;
    unawaited(_saveEdit(_scope!, next, _inputRevision));
    notifyListeners();
  }

  Future<void> _saveEdit(
    String scope,
    CommandDraft next,
    int inputRevision,
  ) async {
    try {
      await _repository.save(scope, next);
    } on Exception {
      if (scope == _scope &&
          inputRevision == _inputRevision &&
          identical(draft, next)) {
        _failedDraftSave = next;
        notifyListeners();
      }
    }
  }

  Future<void> sync() async {
    if (!_watching ||
        !ready ||
        busy ||
        _reading ||
        !store.connected ||
        targetChanged) {
      return;
    }
    final generation = _generation;
    final target = draft.taskId;
    _reading = true;
    try {
      var missingReceipt = false;
      if (pending) {
        missingReceipt = await _run(query: true) == null;
        if (generation != _generation ||
            !_watching ||
            !store.connected ||
            busy ||
            error != null) {
          return;
        }
      }
      final history = await store.withSession(
        (session) => store.api.conversation(session, target),
      );
      if (generation != _generation || busy) return;
      final expected = draft.conversationId ?? _history?.id;
      if (expected != null && history.id != expected) {
        if (!pending) targetNotice = _changed;
        if (missingReceipt) historyError = '无法核对原对话，指令结果仍未确认。';
        return;
      }
      _history = history;
      if (missingReceipt) _latest = _outgoing(draft);
      historyError = missingReceipt ? '主机暂未找到原请求，结果仍未确认。' : null;
      for (final row in history.turns) {
        final receipt = _receipts[row.requestId];
        if (receipt != null &&
            row.status != CommandStatus.running &&
            (receipt.turnId == null || receipt.turnId == row.turnId)) {
          _receipts.remove(row.requestId);
        }
      }
      final latest = _latest;
      if (latest != null && history.turns.any(latest.matches)) _latest = null;
    } on AppFailure catch (failure) {
      if (generation != _generation) return;
      historyError = failure.message;
      if (failure.accessUnavailable) _clearTurns();
    } on AuthenticationFailure catch (failure) {
      if (generation == _generation) {
        _clearTurns();
        historyError = failure.message;
      }
    } on Exception {
      if (generation == _generation) historyError = '无法同步电脑对话，请检查连接和手机存储。';
    } finally {
      if (generation == _generation) {
        _reading = false;
        notifyListeners();
      }
    }
  }

  ConversationTurn _outgoing(
    CommandDraft original, [
    CommandReceipt? receipt,
  ]) => ConversationTurn(
    message: original.message.trim(),
    reply: receipt?.reply,
    replyOnly: receipt?.replyOnly ?? false,
    modelBillingRequired: receipt?.modelBillingRequired ?? false,
    requestId: original.requestId,
    status: receipt?.status,
    taskId: receipt?.taskId,
    turnId: receipt?.turnId,
  );

  Future<void> send() async {
    if (!canSend) return;
    // Ignore any history fetch that started before this explicit send.
    _generation++;
    _inputRevision++;
    _reading = false;
    await _run(query: false);
    if (!pending && !targetChanged && error == null) unawaited(sync());
  }

  Future<CommandReceipt> _submit(
    HostSession session,
    CommandDraft original,
    int generation,
    String scope,
  ) async {
    final context = await store.api.commandContext(session, original.taskId);
    final conversation = context['conversation_id'] as String;
    if (generation != _generation || !store.connected || !available) {
      throw const AppFailure('连接或目标作品已变化，请重新确认后发送。');
    }
    final expected = original.conversationId ?? _history?.id;
    if (expected != null && expected != conversation) {
      targetNotice = _changed;
      throw const AppFailure('电脑对话已切换，指令未发送。');
    }
    final request = CommandDraft(
      message: original.message,
      taskId: original.taskId,
      conversationId: conversation,
      requestId: newRequestId(),
      videos: original.videos,
    );
    await _repository.save(scope, request);
    if (generation != _generation || !store.connected || !available) {
      await _repository.save(scope, original);
      throw const AppFailure('连接或目标作品已变化，指令未发送。');
    }
    draft = request;
    _failedDraftSave = null;
    _latest = _outgoing(request);
    try {
      return await store.api.sendCommand(session, request, context);
    } on AppFailure catch (failure) {
      // Only a definite rejection releases the original request for editing.
      const rejected = {400, 401, 403, 404, 422};
      if (generation == _generation &&
          (rejected.contains(failure.statusCode) ||
              failure.code == AppFailure.commandConflict)) {
        await _repository.save(scope, original);
        if (generation == _generation) draft = original;
      }
      rethrow;
    }
  }

  Future<CommandReceipt?> _run({required bool query}) async {
    final generation = _generation;
    final scope = _scope!;
    final original = draft;
    busy = true;
    _posting = !query;
    error = null;
    if (!query) _latest = _outgoing(original);
    notifyListeners();
    try {
      final result = await store.withSession((session) async {
        if (generation != _generation || commandScope(session) != scope) {
          throw const AppFailure('连接已切换，请重新确认目标。');
        }
        if (query) return store.api.readCommand(session, original);
        return _submit(session, original, generation, scope);
      });
      if (generation != _generation) return null;
      if (result == null) {
        // The host also returns 404 for a revoked work. Hide stale turns until
        // sync verifies access to the same conversation, keeping the pending ID.
        _clearTurns();
        return null;
      }
      final receipt = _outgoing(draft, result);
      if (result.status == CommandStatus.running) {
        _latest = receipt;
      } else {
        _latest = null;
        _receipts[receipt.requestId!] = receipt;
        // A follow-up may be typed while an earlier receipt is being read.
        // Keep the original ID until the latest draft is safely persisted.
        _savingReceipt = true;
        while (generation == _generation) {
          final previous = draft;
          final useFollowUp =
              result.status == CommandStatus.completed ||
              previous.followUp.isNotEmpty;
          final next = CommandDraft(
            taskId: previous.taskId,
            conversationId: previous.conversationId,
            message: useFollowUp ? previous.followUp : previous.message,
            videos: useFollowUp ? const [] : previous.videos,
          );
          await _repository.save(scope, next);
          if (generation != _generation) return null;
          if (draft != previous) continue;
          // A receipt can restore the rejected original when no follow-up
          // was typed. Otherwise the focused composer already holds this text.
          if (next.message != previous.followUp) _inputRevision++;
          draft = next;
          _failedDraftSave = null;
          break;
        }
        unawaited(store.refresh());
      }
      return result;
    } on AppFailure catch (failure) {
      if (generation != _generation) return null;
      if (failure.accessUnavailable) _clearTurns();
      error = switch (failure.statusCode) {
        409 when pending => '发送结果未确认，正在按原请求查询。',
        422 when !query => '主机未接受指令，请检查内容和目标后再发送。',
        _ => failure.message,
      };
    } on AuthenticationFailure catch (failure) {
      if (generation == _generation) {
        if (!failure.retryable) _clearTurns();
        error = failure.message;
      }
    } on Exception {
      if (generation == _generation) error = '无法保存指令状态，请检查手机存储。';
    } finally {
      if (generation == _generation) {
        if (!pending && error != null) _latest = null;
        _posting = busy = _savingReceipt = false;
        notifyListeners();
      }
    }
    return null;
  }

  @override
  void dispose() {
    store.removeListener(_syncBinding);
    _timer?.cancel();
    _generation++;
    _inputRevision++;
    super.dispose();
  }
}
