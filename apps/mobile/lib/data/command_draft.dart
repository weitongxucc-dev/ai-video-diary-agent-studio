import 'dart:convert';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'host_session.dart';

final _uuid = RegExp(
  r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$',
);

bool isCommandUuid(String value) => _uuid.hasMatch(value);

class CommandDraft {
  const CommandDraft({
    this.message = '',
    this.followUp = '',
    this.taskId,
    this.conversationId,
    this.requestId,
  });
  final String message, followUp;
  final String? taskId, conversationId, requestId;
  int get length => message.trim().runes.length;
  bool get valid => length >= 2 && length <= 1000;

  Map<String, dynamic> toJson() => {
    'message': message,
    'follow_up': followUp,
    'task_id': taskId,
    'conversation_id': conversationId,
    'client_request_id': requestId,
  };

  factory CommandDraft.fromJson(Object? data) {
    if (data
        case {
          'message': String message,
          'follow_up': String followUp,
          'task_id': String? taskId,
          'conversation_id': String? conversation,
          'client_request_id': String? request,
        }
        when (taskId == null || taskId.isNotEmpty) &&
            (conversation == null || isCommandUuid(conversation)) &&
            (request == null ||
                (conversation != null && isCommandUuid(request)))) {
      return CommandDraft(
        message: message,
        followUp: followUp,
        taskId: taskId,
        conversationId: conversation,
        requestId: request,
      );
    }
    throw const FormatException('指令草稿不完整，请保留原记录并核对手机版本。');
  }
}

String commandScope(HostSession session) => [
  session.address,
  session.deviceId,
  session.workspaceId,
  session.memberId,
].map(Uri.encodeComponent).join(':');

class CommandDraftRepository {
  CommandDraftRepository({FlutterSecureStorage? storage})
    : _storage = storage ?? const FlutterSecureStorage();
  final FlutterSecureStorage _storage;
  Future<void> _writes = Future.value();

  Future<CommandDraft> read(String scope) async {
    await _writes;
    final raw = await _storage.read(key: 'command:v1:$scope');
    return raw == null
        ? const CommandDraft()
        : CommandDraft.fromJson(jsonDecode(raw));
  }

  // Finish edits in order so an older keystroke cannot overwrite a pending ID.
  Future<void> save(String scope, CommandDraft draft) {
    final write = _writes.then(
      (_) => _storage.write(
        key: 'command:v1:$scope',
        value: jsonEncode(draft.toJson()),
      ),
    );
    // The caller handles the failure. Keep the next explicit save usable.
    _writes = write.then<void>((_) {}, onError: (Object _) {});
    return write;
  }
}
