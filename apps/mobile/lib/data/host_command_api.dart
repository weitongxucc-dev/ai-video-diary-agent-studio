part of 'host_api.dart';

enum CommandStatus { running, completed, failed, stopped, recovered }

// Structured failures are rendered from known codes, never provider text.
({String? reply, bool billing}) _projectReply(
  CommandStatus status,
  String? reply,
  Object? reason,
) {
  if (status == CommandStatus.failed && reason != null) {
    return (reply: null, billing: reason == 'model_billing_required');
  }
  return (reply: reply, billing: false);
}

class CommandReceipt {
  const CommandReceipt(
    this.status,
    this.reply,
    this.taskId,
    this.turnId, {
    this.replyOnly = false,
    this.modelBillingRequired = false,
  });
  final bool replyOnly, modelBillingRequired;
  final CommandStatus status;
  final String? reply, taskId, turnId;

  factory CommandReceipt.parse(Map<String, dynamic> data, CommandDraft draft) {
    if (data
        case {
          'conversation_id': String conversation,
          'client_request_id': String request,
          'task_id': String? taskId,
          'turn_id': String? turn,
          'status': String status,
          'reply': String? reply,
        }
        when conversation == draft.conversationId &&
            request == draft.requestId &&
            taskId == draft.taskId &&
            (taskId == null || taskId.isNotEmpty) &&
            (turn == null || isCommandUuid(turn))) {
      final state = CommandStatus.values.asNameMap()[status];
      if (state != null) {
        final result = _projectReply(state, reply, data['failure_reason']);
        return CommandReceipt(
          state,
          result.reply,
          taskId,
          turn,
          replyOnly: data['reply_only'] == true,
          modelBillingRequired: result.billing,
        );
      }
    }
    throw const AppFailure('主机回执与原指令不匹配，请查询原请求。');
  }
}

typedef HomeOrigin = ({String conversationId, String lastTurnId});

extension HostCommandApi on HostApi {
  Future<ConversationHistory> conversation(
    HostSession session,
    String? taskId,
  ) async {
    final path = Uri(
      path: '/api/companion/conversation',
      queryParameters: taskId == null ? null : {'task_id': taskId},
    );
    final data = await _json(session, path.toString());
    if (data
        case {
          'conversation_id': String? id,
          'task_id': String? target,
          'turns': List items,
        }
        when target == taskId &&
            (id == null ? items.isEmpty : isCommandUuid(id))) {
      final turns = items.map(ConversationTurn.parse).toList();
      if (taskId == null || turns.every((t) => t.taskId == taskId)) {
        return ConversationHistory(id, turns);
      }
    }
    throw const AppFailure('无法核对这段对话的归属，请重新选择目标。');
  }

  Future<Map<String, dynamic>> commandContext(
    HostSession session,
    String? taskId, {
    HomeOrigin? newHomeFrom,
  }) async {
    if (newHomeFrom != null && taskId != null) {
      throw const AppFailure('请先回到首页对话。');
    }
    final data = await _json(
      session,
      '/api/companion/command-context',
      body: {
        'task_id': taskId,
        if (newHomeFrom != null)
          'new_home_from': {
            'conversation_id': newHomeFrom.conversationId,
            'last_turn_id': newHomeFrom.lastTurnId,
          },
      },
    );
    if (data
        case {
          'task_id': String? target,
          'conversation_id': String conversation,
          'expected_draft_version': int draft,
          'expected_reference_version': int references,
          'expected_timeline_version_id': String? timeline,
          'expected_timeline_sequence': int? sequence,
        }
        when target == taskId &&
            isCommandUuid(conversation) &&
            draft >= 0 &&
            references >= 0 &&
            (sequence == null || sequence >= 0) &&
            (newHomeFrom == null ||
                (conversation.toLowerCase() !=
                        newHomeFrom.conversationId.toLowerCase() &&
                    draft == 0 &&
                    references == 0 &&
                    timeline == null &&
                    sequence == null))) {
      return {
        'task_id': target,
        'conversation_id': conversation,
        'expected_draft_version': draft,
        'expected_reference_version': references,
        'expected_timeline_version_id': timeline,
        'expected_timeline_sequence': sequence,
      };
    }
    throw const AppFailure('无法核对目标作品和对话，指令未发送。');
  }

  Future<CommandReceipt> sendCommand(
    HostSession session,
    CommandDraft draft,
    Map<String, dynamic> context,
  ) async {
    final result = await _json(
      session,
      '/api/companion/commands',
      body: {
        ...context,
        'client_request_id': draft.requestId,
        'message': draft.message.trim(),
        if (draft.videos.isNotEmpty)
          'transfer_request_ids': [
            for (final video in draft.videos) video.requestId,
          ],
      },
    );
    return CommandReceipt.parse(result, draft);
  }

  Future<CommandReceipt?> readCommand(
    HostSession session,
    CommandDraft draft,
  ) async {
    try {
      final result = await _json(
        session,
        '/api/companion/commands/${draft.conversationId}/${draft.requestId}',
      );
      return CommandReceipt.parse(result, draft);
    } on AppFailure catch (failure) {
      // Only a receipt lookup can be ambiguous. Session failures still fail.
      if (failure.statusCode == 404) return null;
      rethrow;
    }
  }
}

class ConversationHistory {
  const ConversationHistory(this.id, this.turns);
  final String? id;
  final List<ConversationTurn> turns;
}

class ConversationTurn {
  const ConversationTurn({
    required this.message,
    required this.reply,
    required this.status,
    required this.taskId,
    this.requestId,
    this.createdAt,
    this.turnId,
    this.replyOnly = false,
    this.modelBillingRequired = false,
    this.awaitingRenderDevice = false,
    this.sourceTurnId,
  });
  final bool replyOnly, modelBillingRequired, awaitingRenderDevice;
  final String? turnId, requestId, message, reply, taskId, sourceTurnId;
  final CommandStatus? status;
  final DateTime? createdAt;

  bool get hasUserInput =>
      requestId != null || message?.trim().isNotEmpty == true;

  bool matches(ConversationTurn other) =>
      (turnId != null && turnId == other.turnId) ||
      (requestId != null && requestId == other.requestId);

  factory ConversationTurn.parse(Object? data) {
    if (data
        case {
          'turn_id': String id,
          'client_request_id': String? request,
          'message': String? message,
          'reply': String? reply,
          'task_id': String? taskId,
          'status': String status,
          'created_at': String created,
        }
        when isCommandUuid(id) &&
            (request == null || isCommandUuid(request)) &&
            (taskId == null || taskId.isNotEmpty)) {
      final state = CommandStatus.values.asNameMap()[status];
      final time = DateTime.tryParse(created);
      if (time != null && state != null) {
        final result = _projectReply(state, reply, data['failure_reason']);
        final source = data['source_turn_id'];
        return ConversationTurn(
          turnId: id,
          sourceTurnId: source is String && isCommandUuid(source)
              ? source
              : null,
          requestId: request,
          message: message,
          reply: result.reply,
          replyOnly: data['reply_only'] == true,
          modelBillingRequired: result.billing,
          awaitingRenderDevice:
              data['waiting_reason'] == 'await_render_device_preparation',
          status: state,
          createdAt: time,
          taskId: taskId,
        );
      }
    }
    throw const AppFailure('主机返回的对话记录不完整，请核对软件版本。');
  }
}
