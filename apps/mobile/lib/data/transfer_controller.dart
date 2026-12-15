import 'dart:async';
import 'dart:io';
import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'auth_session.dart';
import 'host_api.dart';
import 'local_media_draft.dart';
import 'mobile_store.dart';
import 'mobile_transfer.dart';
import 'request_id.dart';
import 'voice_sampling_draft.dart';

class TransferController extends ChangeNotifier {
  TransferController(this.store, {TransferDraftRepository? repository})
    : repository = repository ?? TransferDraftRepository() {
    store.addListener(_connectionChanged);
    _connectionChanged();
  }
  final MobileStore store;
  final TransferDraftRepository repository;
  List<TransferDraft> drafts = [];
  // Only the declaration pass can associate the current selection with requests.
  // Never recover this transient grouping from names, paths or upload order.
  List<DraftVideo> _selection = const [];
  String _description = '';
  Set<String> _batch = const {};

  List<TransferDraft> batchFor(List<DraftVideo> files, String notes) {
    if (store.accessError != null ||
        !listEquals(files, _selection) ||
        notes.trim() != _description) {
      return const [];
    }
    // Reused declarations may be in a different order in the transfer log.
    final selected = {
      for (final draft in drafts)
        if (_batch.contains(draft.requestId)) draft.requestId: draft,
    };
    return [
      for (final id in _batch)
        if (selected.containsKey(id)) selected[id]!,
    ];
  }

  bool busy = false, restoring = false;
  String? error, activeId;
  int sentBytes = 0;
  String? _scope;
  bool _disposed = false;
  int _generation = 0;
  Completer<void>? _abort;
  Future<TransferDraft?>? _cancelAfterStop;
  Future<void> _draftWrite = Future.value();
  bool _stopRequested = false;
  String _key(SamplingBinding binding) =>
      '${binding.deviceId}:${binding.workspaceId}:${binding.memberId}';
  bool _current(int generation) => !_disposed && generation == _generation;
  void _connectionChanged() {
    final session = store.session;
    final next = session == null ? null : _key(session.samplingBinding);
    if (next == _scope) return;
    _scope = next;
    _generation++;
    if (_abort?.isCompleted == false) _abort!.complete();
    _abort = null;
    _cancelAfterStop = null;
    _stopRequested = false;
    drafts = [];
    restoring = false;
    _selection = const [];
    _batch = const {};
    busy = false;
    error = null;
    activeId = null;
    sentBytes = 0;
    if (session != null) {
      unawaited(_restore(session.samplingBinding, _generation));
    }
    if (!_disposed) notifyListeners();
  }

  Future<void> _restore(SamplingBinding binding, int generation) async {
    restoring = true;
    try {
      final values = await repository.read(binding);
      if (_current(generation)) drafts = values;
    } on Exception {
      if (_current(generation)) error = '无法读取发送记录，原素材仍保留在手机。';
    } finally {
      if (_current(generation)) {
        restoring = false;
        notifyListeners();
      }
    }
  }

  String _mime(String filename) =>
      switch (filename.split('.').last.toLowerCase()) {
        'mp4' => 'video/mp4',
        'mov' => 'video/quicktime',
        'm4v' => 'video/x-m4v',
        'webm' => 'video/webm',
        _ => 'application/octet-stream',
      };
  // Verify historical declarations only when the user opens the selection.
  // No startup hashing, host query, new request or implicit upload.
  Future<void> verifyCompletedSelection(
    List<DraftVideo> files,
    String notes,
  ) async {
    if (busy || restoring || files.isEmpty) return;
    final session = store.session;
    if (session == null || !store.connected || store.accessError != null) {
      return;
    }
    final current = batchFor(files, notes);
    if (current.any((draft) => draft.receipt?.state != 'completed')) return;
    final generation = _generation;
    final description = notes.trim();
    final binding = session.samplingBinding;
    _batch = const {};
    _selection = const [];
    restoring = true;
    notifyListeners();
    try {
      final batch = <String>{};
      for (final video in files) {
        final path = video.path;
        if (path == null) return;
        final candidates = drafts.where(
          (draft) =>
              draft.belongsTo(binding) &&
              draft.path == path &&
              draft.filename == video.name &&
              draft.description == description &&
              draft.receipt?.state == 'completed',
        );
        if (candidates.isEmpty) return;
        final file = File(path);
        final length = await file.length();
        final digest = (await sha256.bind(file.openRead()).first).toString();
        if (!_current(generation) ||
            !store.connected ||
            store.accessError != null) {
          return;
        }
        final matches = candidates.where(
          (item) => item.byteLength == length && item.sha256 == digest,
        );
        if (matches.length != 1) return;
        final draft = matches.single;
        final receipt = draft.receipt!;
        draft.verify(receipt);
        if (receipt.receivedBytes != length ||
            receipt.assetId!.isEmpty ||
            !batch.add(draft.requestId)) {
          return;
        }
      }
      _batch = Set.unmodifiable(batch);
      _selection = List.unmodifiable(files);
      _description = description;
    } on FileSystemException {
      // A deleted or inaccessible local copy cannot establish a match.
      if (_current(generation)) error = '无法读取手机里的视频，请重新选择。';
    } on FormatException {
      if (_current(generation)) error = '无法核对上次的发送记录，请在进度页查询。';
    } finally {
      if (_current(generation)) {
        restoring = false;
        notifyListeners();
      }
    }
  }

  Future<void> prepareAndSend(
    List<DraftVideo> files,
    String description,
  ) async {
    if (busy || restoring || files.isEmpty) return;
    _batch = const {};
    _selection = List.unmodifiable(files);
    _description = description.trim();
    final session = store.session;
    if (session == null) {
      error = '请先连接自己的电脑。';
      notifyListeners();
      return;
    }
    final generation = _generation;
    busy = true;
    error = null;
    notifyListeners();
    try {
      final next = [...drafts];
      final batch = <String>{};
      for (final video in files) {
        if (video.path == null) throw const AppFailure('素材没有可读取的本地文件，请重新选择。');
        final file = File(video.path!);
        final length = await file.length();
        final digest = (await sha256.bind(file.openRead()).first).toString();
        if (!_current(generation)) return;
        // A repeated tap resumes the same immutable declaration.
        final existing = next
            .where(
              (draft) =>
                  draft.path == video.path &&
                  draft.sha256 == digest &&
                  draft.description == description.trim() &&
                  !draft.isCancelled,
            )
            .firstOrNull;
        if (existing == null) {
          next.add(
            TransferDraft(
              binding: session.samplingBinding,
              requestId: newRequestId(),
              path: video.path!,
              filename: video.name,
              mimeType: _mime(video.name),
              byteLength: length,
              sha256: digest,
              description: description.trim(),
              declarationState: TransferDeclarationState.notSent,
            ),
          );
        }
        batch.add((existing ?? next.last).requestId);
      }
      await repository.save(session.samplingBinding, next);
      if (!_current(generation)) return;
      drafts = next;
      _batch = Set.unmodifiable(batch);
    } on AppFailure catch (failure) {
      if (_current(generation)) error = failure.message;
    } on Exception {
      if (_current(generation)) error = '素材读取或发送记录保存失败，尚未开始发送。';
    } finally {
      if (_current(generation)) {
        busy = false;
        notifyListeners();
      }
    }
    if (_current(generation) && error == null) await resumeBatch();
  }

  Future<void> _remember(
    TransferDraft original,
    TransferReceipt receipt,
    int generation,
  ) async {
    original.verify(receipt);
    await _updateDraft(
      original,
      generation,
      (draft) => draft.withReceipt(receipt),
    );
  }

  Future<TransferDraft?> _updateDraft(
    TransferDraft original,
    int generation,
    TransferDraft Function(TransferDraft) update,
  ) {
    final operation = _draftWrite.then((_) async {
      if (!_current(generation)) return null;
      final index = drafts.indexWhere(
        (draft) => draft.requestId == original.requestId,
      );
      if (index < 0) return null;
      final previous = drafts[index];
      final updated = update(previous);
      if (identical(updated, previous)) return updated;
      final next = [...drafts]..[index] = updated;
      await repository.save(original.binding, next);
      if (!_current(generation)) return null;
      drafts = next;
      notifyListeners();
      return updated;
    });
    _draftWrite = operation.then<void>(
      (_) {},
      onError: (Object _, StackTrace _) {},
    );
    return operation;
  }

  Future<TransferReceipt?> _readReceipt(TransferDraft draft) =>
      store.withSession((session) async {
        try {
          return await store.api.transfer(session, draft);
        } on AppFailure catch (failure) {
          if (failure.statusCode == 404) return null;
          rethrow;
        }
      });

  Future<TransferReceipt?> _queryOrDeclare(
    TransferDraft draft,
    int generation,
  ) async {
    final receipt = await _readReceipt(draft);
    if (receipt != null || !_current(generation) || _stopRequested) {
      return receipt;
    }
    return store.withSession((session) async {
      if (!_current(generation) || _stopRequested) return null;
      if (draft.declarationState == TransferDeclarationState.notSent) {
        // After this point a crash must leave a possible write to reconcile.
        await _updateDraft(
          draft,
          generation,
          (current) => current.withDeclarationAttempt(),
        );
      }
      if (!_current(generation) || _stopRequested) return null;
      return store.api.transfer(
        session,
        draft,
        method: 'PUT',
        declaration: true,
      );
    });
  }

  Future<void> resumeBatch() => _resume(_batch);
  Future<void> resumeAll() => _resume(null);

  Future<void> _resume(Set<String>? requestIds) async {
    if (busy || restoring) return;
    final generation = _generation;
    _stopRequested = false;
    busy = true;
    error = null;
    notifyListeners();
    var missingBeforeStop = false;
    try {
      for (final draft in [...drafts]) {
        if (draft.cancellationPending ||
            draft.isCancelled ||
            (requestIds != null && !requestIds.contains(draft.requestId))) {
          continue;
        }
        if (!_current(generation)) return;
        activeId = draft.requestId;
        sentBytes = 0;
        notifyListeners();
        var receipt = await _queryOrDeclare(draft, generation);
        if (receipt == null) {
          missingBeforeStop = true;
          return;
        }
        await _remember(draft, receipt, generation);
        if (!_current(generation) || _stopRequested) return;
        if (['cancelled', 'completed'].contains(receipt.state)) {
          continue;
        }
        if (receipt.state == 'declared' ||
            (receipt.state == 'failed' && receipt.restartFromZero)) {
          final file = File(draft.path);
          if (await file.length() != draft.byteLength ||
              (await sha256.bind(file.openRead()).first).toString() !=
                  draft.sha256) {
            throw const AppFailure('素材文件已经变化，原请求没有重发，请重新选择新文件。');
          }
          if (!_current(generation) || _stopRequested) return;
          final abort = Completer<void>();
          _abort = abort;
          final uploaded = await store.withSession((session) async {
            if (!_current(generation) || _stopRequested) return null;
            return store.api.transferContent(
              session,
              draft,
              abortTrigger: abort.future,
              onBytes: (bytes) {
                if (_current(generation) && !_stopRequested) {
                  sentBytes = bytes;
                  notifyListeners();
                }
              },
            );
          });
          if (identical(_abort, abort)) _abort = null;
          if (uploaded == null) return;
          receipt = uploaded;
          await _remember(draft, receipt, generation);
        }
        if (!_current(generation) || _stopRequested) return;
        if (receipt.state == 'received') {
          final completed = await store.withSession((session) async {
            if (!_current(generation) || _stopRequested) return null;
            return store.api.transfer(
              session,
              draft,
              method: 'POST',
              suffix: '/complete',
            );
          });
          if (completed != null) await _remember(draft, completed, generation);
        }
      }
    } on AppFailure catch (failure) {
      if (_current(generation)) error = failure.message;
    } on AuthenticationFailure catch (failure) {
      if (_current(generation)) error = failure.message;
    } on Exception {
      if (_current(generation)) error = '发送尚未确认，请查询原发送结果。';
    } finally {
      if (_current(generation)) {
        final stopping = _cancelAfterStop;
        if (stopping != null) {
          final draft = await stopping;
          if (_current(generation) && draft != null) {
            error = null;
            await _reconcileCancellation(
              draft,
              generation,
              requestCancel: true,
              alreadyMissing: missingBeforeStop,
            );
          }
        }
        if (_current(generation)) {
          _cancelAfterStop = null;
          busy = false;
          activeId = null;
          _abort = null;
          notifyListeners();
        }
      }
    }
  }

  Future<TransferDraft?> _recordCancellation(
    TransferDraft draft,
    int generation,
  ) async {
    try {
      return await _updateDraft(draft, generation, (current) {
        if (current.receipt?.state == 'completed' ||
            current.isCancelled ||
            current.cancellationPending) {
          return current;
        }
        return current.withCancellationPending();
      });
    } on Exception {
      if (_current(generation)) error = '无法保存取消记录，请再次取消发送。';
      return null;
    }
  }

  Future<void> cancel(TransferDraft draft) async {
    if (restoring) return;
    final generation = _generation;
    if (busy) {
      if (activeId != draft.requestId || _cancelAfterStop != null) return;
      _stopRequested = true;
      _cancelAfterStop = _recordCancellation(draft, generation);
      if (_abort?.isCompleted == false) _abort!.complete();
      notifyListeners();
      return;
    }
    await _cancellationAction(draft, requestCancel: true);
  }

  Future<void> checkCancellation(TransferDraft draft) =>
      _cancellationAction(draft, requestCancel: false);

  Future<void> _cancellationAction(
    TransferDraft draft, {
    required bool requestCancel,
  }) async {
    if (busy || restoring || (!requestCancel && !draft.cancellationPending)) {
      return;
    }
    final generation = _generation;
    busy = true;
    error = null;
    notifyListeners();
    try {
      final current = requestCancel
          ? await _recordCancellation(draft, generation)
          : draft;
      if (current != null && _current(generation)) {
        await _reconcileCancellation(
          current,
          generation,
          requestCancel: requestCancel,
        );
      }
    } finally {
      if (_current(generation)) {
        busy = false;
        notifyListeners();
      }
    }
  }

  Future<void> _reconcileCancellation(
    TransferDraft draft,
    int generation, {
    required bool requestCancel,
    bool alreadyMissing = false,
  }) async {
    if (!draft.cancellationPending) return;
    try {
      final receipt = alreadyMissing ? null : await _readReceipt(draft);
      if (receipt == null) {
        if (draft.declarationState == TransferDeclarationState.notSent) {
          await _updateDraft(
            draft,
            generation,
            (current) => current.withLocalCancellation(),
          );
        } else if (_current(generation)) {
          error = '暂时无法核对取消结果，请稍后再查询。';
        }
        return;
      }
      await _remember(draft, receipt, generation);
      if (requestCancel &&
          _current(generation) &&
          receipt.state != 'completed' &&
          receipt.state != 'cancelled') {
        final cancelled = await store.withSession((session) async {
          if (!_current(generation)) return null;
          return store.api.transfer(
            session,
            draft,
            method: 'POST',
            suffix: '/cancel',
          );
        });
        if (cancelled != null) await _remember(draft, cancelled, generation);
      }
    } on Exception {
      // The saved stop intent still prevents transfer writes. A later check
      // reads the same request even if the host did not receive the cancel.
      if (_current(generation)) error = '暂时无法核对取消结果，请稍后再查询。';
    }
  }

  @override
  void dispose() {
    _disposed = true;
    if (_abort?.isCompleted == false) _abort!.complete();
    _abort = null;
    store.removeListener(_connectionChanged);
    super.dispose();
  }
}
