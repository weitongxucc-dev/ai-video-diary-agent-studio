import 'dart:convert';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'host_session.dart';

final _uuid = RegExp(
  r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$',
);

bool isCommandUuid(String value) => _uuid.hasMatch(value);

typedef CommandVideo = ({String requestId, String filename});

class CommandDraft {
  static const maxVideos = 12;

  const CommandDraft({
    this.message = '',
    this.followUp = '',
    this.taskId,
    this.conversationId,
    this.requestId,
    this.videos = const [],
  });
  final String message, followUp;
  final List<CommandVideo> videos;
  final String? taskId, conversationId, requestId;
  int get length => message.trim().runes.length;
  bool get valid => length >= 2 && length <= 1000;

  Map<String, dynamic> toJson() => {
    'message': message,
    'follow_up': followUp,
    'task_id': taskId,
    'conversation_id': conversationId,
    'client_request_id': requestId,
    if (videos.isNotEmpty)
      'videos': [
        for (final video in videos)
          {'request_id': video.requestId, 'filename': video.filename},
      ],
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
      final videos = <CommandVideo>[];
      if (data.containsKey('videos')) {
        final raw = data['videos'];
        const invalid = FormatException('无法核对指令里的视频，请保留原草稿。');
        if (taskId != null ||
            raw is! List ||
            raw.isEmpty ||
            raw.length > maxVideos) {
          throw invalid;
        }
        final ids = <String>{};
        for (final item in raw) {
          if (item case {'request_id': String id, 'filename': String name}
              when isCommandUuid(id) &&
                  name.isNotEmpty &&
                  ids.add(id.toLowerCase())) {
            videos.add((requestId: id, filename: name));
          } else {
            throw invalid;
          }
        }
      }
      return CommandDraft(
        videos: List.unmodifiable(videos),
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
