import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:yaohe_mobile/data/command_controller.dart';
import 'package:yaohe_mobile/data/command_draft.dart';
import 'package:yaohe_mobile/data/host_api.dart';
import 'package:yaohe_mobile/data/mobile_store.dart';
import 'package:yaohe_mobile/data/mobile_transfer.dart';
import 'package:yaohe_mobile/ui/conversation_page.dart';
import 'package:yaohe_mobile/ui/companion_app.dart';
import 'package:yaohe_mobile/ui/task_result_sheet.dart';
import 'fixtures.dart';

const conversation = '77e144fc-37da-4983-8bed-4fac2328bf1a';
const task = {
  'id': 'task-a',
  'workspace_id': 'workspace-a',
  'name': '河畔日记',
  'status': 'created',
  'stage': 'topic',
};
const contextData = {
  'task_id': null,
  'conversation_id': conversation,
  'expected_draft_version': 3,
  'expected_reference_version': 4,
  'expected_timeline_version_id': null,
  'expected_timeline_sequence': null,
};
http.Response json(Object data) =>
    http.Response.bytes(utf8.encode(jsonEncode(data)), 200);
Map<String, dynamic> body(http.Request request) =>
    jsonDecode(utf8.decode(request.bodyBytes)) as Map<String, dynamic>;
const turnId = '98dafadf-1c88-4009-a4c9-c09ed2bf57d3';
Map<String, dynamic> turn(
  String text,
  String? reply, {
  String? request,
  String? taskId,
  String id = turnId,
}) => {
  'turn_id': id,
  'client_request_id': request,
  'message': text,
  'reply': reply,
  'created_at': '2026-12-12T11:00:00+08:00',
  'task_id': taskId,
  'status': reply == null ? 'running' : 'completed',
};

MobileStore host(
  Future<http.Response> Function(http.Request) command, {
  FutureOr<List<Map<String, dynamic>>> Function(String?)? history,
  String Function()? currentConversation,
  FutureOr<Map<String, dynamic>?> Function(String?)? currentJob,
  List<Map<String, dynamic>> Function()? currentTasks,
  bool Function()? online,
  String Function()? member,
  int Function(String?)? historyStatus,
  int Function()? sessionStatus,
}) {
  final api = HostApi(
    client: MockClient((request) async {
      expectSync(request.url.origin, 'https://host');
      expectSync(request.headers['Authorization'], 'Bearer token');
      expectSync(request.headers['X-Workspace-Id'], 'workspace-a');
      expectSync(request.followRedirects, isFalse);
      if (online?.call() == false) throw http.ClientException('offline');
      if (request.url.path == '/api/companion/session') {
        final status = sessionStatus?.call() ?? 200;
        if (status != 200) return http.Response('', status);
        return json(identityFixture(member: member?.call() ?? 'member-a'));
      }
      if (request.url.path == '/api/creation-tasks') {
        return json({
          'items': currentTasks?.call() ?? [task],
        });
      }
      if (request.url.path == '/api/creation-tasks/task-a/job-runs') {
        expectSync(request.method, 'GET');
        return json({
          'task_id': 'task-a',
          'current': await currentJob?.call(
            request.url.queryParameters['job_id'],
          ),
        });
      }
      if (request.url.path == '/api/companion/conversation') {
        expectSync(request.method, 'GET');
        final target = request.url.queryParameters['task_id'];
        final status = historyStatus?.call(target) ?? 200;
        if (status != 200) return http.Response('', status);
        return json({
          'conversation_id': currentConversation?.call() ?? conversation,
          'task_id': target,
          'turns': await history?.call(target) ?? [],
        });
      }
      return command(request);
    }),
  );
  return MobileStore(api: api)
    ..session = sessionFixture()
    ..ready = true
    ..tasks = [task]
    ..connected = true;
}

TransferDraft video(int n, {String state = 'completed', String? member}) {
  final id = '12345678-1234-4321-a123-${n.toString().padLeft(12, '0')}';
  final draft = TransferDraft(
    binding: sessionFixture().samplingBinding,
    requestId: id,
    path: '/private/videos/$n.mp4',
    filename: '片段$n.mp4',
    mimeType: 'video/mp4',
    byteLength: 4,
    sha256: '0' * 64,
    description: '',
  );
  return draft.withReceipt(
    TransferReceipt.fromJson({
      'request_id': id,
      'workspace_id': 'workspace-a',
      'member_id': member ?? 'member-a',
      'state': state,
      'received_bytes': 4,
      'byte_length': 4,
      'sha256': draft.sha256,
      'filename': draft.filename,
      'mime_type': draft.mimeType,
      'description': '',
      'restart_from_zero': false,
      'asset_id': 'asset-$n',
    }),
  );
}

void main() {
  setUp(() => FlutterSecureStorage.setMockInitialValues({}));
  testWidgets('a playable version never hides progress for the new request', (
    tester,
  ) async {
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    const questionId = '035556c1-f0f4-4e33-a054-e35b63760608';
    final question = {
      ...turn('这个作品多长？', '六秒。', id: questionId, taskId: 'task-a'),
      'reply_only': true,
    };
    var rows = [question];
    Map<String, dynamic>? job;
    final store = host(
      (request) => fail('unexpected write or read ${request.url.path}'),
      history: (_) => rows,
      currentJob: (_) => job,
    );
    addTearDown(store.dispose);
    void showVersion(int sequence) {
      store.tasks = [
        {
          ...task,
          'current_timeline_version_id': 'v$sequence',
          'timeline_sequence': sequence,
          'output_ready': true,
        },
      ];
    }

    showVersion(1);
    final commands = CommandController(store);
    addTearDown(commands.dispose);
    await tester.pumpWidget(
      MaterialApp(
        home: ConversationPage(commands: commands, onConnect: () {}),
      ),
    );
    await tester.pumpAndSettle();
    final answer = find.text('六秒。');
    final disclosure = find.text('查看文字回复');
    expect(answer, findsNothing);
    expect(find.text('本轮仅回复文字，未启动制作。'), findsOneWidget);
    await tester.tap(disclosure);
    await tester.pumpAndSettle();
    expect(answer, findsOneWidget);
    await tester.tap(disclosure);
    await tester.pumpAndSettle();
    expect(find.text('作品当前第 1 版可播放'), findsOneWidget);
    expect(find.textContaining('作品已更新'), findsNothing);

    for (final (state, label) in [
      ('queued', '这条请求 · 排队中'),
      ('running', '这条请求 · 正在处理 34%'),
      ('failed', '这条请求 · 处理失败'),
      ('succeeded', '这条请求 · 这一步已完成'),
    ]) {
      job = {
        'id': 'job-new',
        'kind': 'creation_task_run',
        'assistant_turn_id': turnId,
        'status': state,
        'progress': 34,
      };
      rows = [
        question,
        {
          ...turn('请调整片头', null, taskId: 'task-a'),
          if (state == 'failed') 'status': 'failed',
          if (state == 'succeeded') 'status': 'completed',
        },
      ];
      if (state == 'succeeded') showVersion(2);
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.text(label), findsOneWidget);
      expect(
        find.text('作品当前第 ${state == "succeeded" ? 2 : 1} 版可播放'),
        findsOneWidget,
      );
    }
  });

  testWidgets(
    'failed follow-up keeps one playable work card without exposing connection IDs or borrowing another task',
    (tester) async {
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      String? failedTask = 'task-a';
      final store = host(
        (request) => fail('unexpected request ${request.url.path}'),
        history: (_) => [
          turn('剪这两段视频', '剪辑已保存', taskId: 'task-a'),
          {
            ...turn('', null, taskId: failedTask, id: conversation),
            'message': null,
            'status': 'failed',
            'failure_reason': 'model_billing_required',
          },
        ],
      );
      store.tasks = [
        {
          ...task,
          'timeline_sequence': 2,
          'current_timeline_version_id': 'v2',
          'output_ready': true,
        },
      ];
      addTearDown(store.dispose);
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.textContaining('workspace-a'), findsNothing);
      expect(find.textContaining('电脑已连接'), findsOneWidget);
      expect(find.text('作品当前第 2 版可播放'), findsOneWidget);
      expect(find.textContaining('第 2 版仍可播放'), findsOneWidget);
      failedTask = null;
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.textContaining('第 2 版仍可播放'), findsNothing);
      expect(find.textContaining('这一步未完成'), findsOneWidget);
      expect(find.textContaining('核对余额'), findsNothing);
      expect(find.text('作品当前第 2 版可播放'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'playable work keeps its original command and folds only verified historical production steps',
    (tester) async {
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      const adopted = 'aa2495fa-c914-5d6f-9fc3-c9871d63fcd5';
      const refused = 'b7c2b8e6-7708-4115-9de3-e85ffdd68019';
      const followUp = '76de0482-688c-4dff-9765-6084adbfa8ea';
      Map<String, dynamic> automatic(String id, String? reply) => {
        ...turn('', reply, taskId: 'task-a', id: id),
        'message': null,
        'source_turn_id': turnId,
        'status': reply == null ? 'failed' : 'completed',
      };
      final rows = [
        turn('拼接两段原片', '剪辑已保存', taskId: 'task-a'),
        automatic(adopted, '任务已采用，等待接续制作。'),
        automatic(refused, null),
        automatic(followUp, '原制作作业未完成。CPU 成片资源预算尚未配置'),
      ];
      final store = host(
        (request) => fail('unexpected request ${request.url.path}'),
        history: (_) => rows,
      );
      addTearDown(store.dispose);
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      final details = find.text('此前有制作步骤未完成');
      final lastReply = find.textContaining('CPU 成片资源预算');
      expect(details, findsNothing);
      expect(lastReply, findsOneWidget);
      store.tasks = [
        {
          ...task,
          'timeline_sequence': 2,
          'current_timeline_version_id': 'v2',
          'output_ready': true,
        },
      ];
      Future<void> refresh() async {
        await tester.pump(const Duration(seconds: 4));
        await tester.pumpAndSettle();
      }

      await refresh();
      expect(find.text('剪辑已保存'), findsOneWidget);
      expect(find.text('作品当前第 2 版可播放'), findsOneWidget);
      expect(find.textContaining('等待接续制作'), findsNothing);
      expect(lastReply, findsOneWidget);
      await tester.tap(details);
      await tester.pumpAndSettle();
      await refresh();
      expect(find.textContaining('等待接续制作'), findsOneWidget);
      expect(lastReply, findsOneWidget);
      expect(find.text('这一步未完成。'), findsOneWidget);
      await tester.tap(details);
      await tester.pumpAndSettle();
      expect(lastReply, findsOneWidget);
      // No text, time or ordering heuristic can stand in for the host binding.
      for (final mismatch in [
        {'source_turn_id': conversation},
        {'task_id': 'another-work'},
        {'status': 'running'},
        {'message': '再改一次'},
      ]) {
        rows[2] = {...automatic(refused, null), ...mismatch};
        await refresh();
        expect(details, findsNothing);
        expect(lastReply, findsOneWidget);
      }
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'one playable work opens from the command and its linked delivery steps stay expandable',
    (tester) async {
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      final delivered = {
        ...task,
        'stage': 'review',
        'status': 'waiting_for_user',
        'timeline_sequence': 2,
        'current_timeline_version_id': 'v2',
        'output_ready': true,
      };
      final replies = ['任务已采用，等待接续制作。', '成片已生成，可以查看或保存。', '成片已生成，可以在作品中播放和导出。'];
      var middle = <String, dynamic>{};
      final store = host(
        (request) async {
          expectSync(request.method, 'GET');
          switch (request.url.path) {
            case '/api/creation-tasks/task-a':
              return json({'task': delivered});
            case '/api/creation-tasks/task-a/execution':
              return json({'task_id': 'task-a', 'job': null});
            default:
              fail('unexpected request ${request.url.path}');
          }
        },
        history: (_) => [
          turn('按顺序剪成八秒', '剪辑已保存', taskId: 'task-a'),
          for (final (i, reply) in replies.indexed)
            {
              ...turn(
                '',
                reply,
                taskId: 'task-a',
                id: '12345678-1234-4321-a123-12345678901$i',
              ),
              'source_turn_id': turnId,
              'message': null,
              if (i == 1) ...middle,
            },
        ],
      )..tasks = [delivered];
      addTearDown(store.dispose);
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      final card = find.text('作品当前第 2 版可播放');
      final details = find.text('制作过程');
      expect(find.text('按顺序剪成八秒'), findsOneWidget);
      expect(find.text('剪辑已保存'), findsOneWidget);
      expect(card, findsOneWidget);
      for (final reply in replies.take(2)) {
        expect(find.text(reply), findsNothing);
      }
      expect(find.text(replies.last), findsOneWidget);
      await tester.tap(card);
      await tester.pumpAndSettle();
      expect(find.text('下载并播放'), findsOneWidget);
      expect(find.textContaining('这版成片不一定对应这条请求'), findsOneWidget);
      await tester.tap(find.byTooltip('关闭作品'));
      await tester.pumpAndSettle();
      await tester.tap(details);
      await tester.pumpAndSettle();
      for (final reply in replies) {
        expect(find.text(reply), findsOneWidget);
      }
      expect(card, findsOneWidget);
      await tester.tap(details);
      await tester.pumpAndSettle();

      // A completed continuation can report an incomplete review.
      replies.last =
          '已抽查当前成片的实际画面。实测 15.633 秒，比16 秒的目标时长短 0.367 秒。本次尚未核验画面语义、语音与听感。';
      await commands.sync();
      await tester.pumpAndSettle();
      expect(find.text(replies.last), findsOneWidget);
      expect(find.text(replies.first), findsNothing);
      expect(card, findsOneWidget);
      await tester.tap(details);
      await tester.pumpAndSettle();
      expect(find.text(replies.last), findsOneWidget);
      expect(find.text(replies.first), findsOneWidget);
      await tester.tap(details);
      await tester.pumpAndSettle();

      // The work still has an older playable version while a new decision is pending.
      store.tasks = [
        {...delivered, 'stage': 'montage'},
      ];
      await commands.sync();
      await tester.pumpAndSettle();
      expect(details, findsNothing);
      expect(find.text(replies.last), findsOneWidget);
      store.tasks = [delivered];
      for (final boundary in <Map<String, dynamic>>[
        {'source_turn_id': null},
        {'waiting_reason': 'await_render_device_preparation'},
        {'reply': null},
        {'reply_only': true},
        {'status': 'recovered'},
        {'message': '再短一点'},
      ]) {
        middle = boundary;
        await commands.sync();
        await tester.pumpAndSettle();
        expect(details, findsNothing);
        expect(find.text(replies.last), findsOneWidget);
      }
      await tester.pumpWidget(const SizedBox());
    },
  );

  for (final pending in [false, true]) {
    testWidgets(
      'billing failure from ${pending ? 'original request lookup' : 'send'} survives stale history and reopening',
      (tester) async {
        const message = '开始拼接素材';
        const raw = 'HTTP 402 SECRET';
        const reason = 'model_billing_required';
        final sends = <String>[];
        var historyStatus = 'running';
        var historyReason = reason;
        String? linkedTask;
        final store = host(
          (request) async {
            if (request.url.path.endsWith('/command-context')) {
              return json(contextData);
            }
            if (request.method == 'POST') {
              sends.add(body(request)['client_request_id'] as String);
            } else {
              expect(pending, isTrue);
              expect(
                request.url.path,
                '/api/companion/commands/$conversation/${sends.single}',
              );
            }
            return json({
              'task_id': null,
              'turn_id': turnId,
              'conversation_id': conversation,
              'client_request_id': sends.single,
              'status': pending && request.method == 'POST'
                  ? 'running'
                  : 'failed',
              'reply': pending && request.method == 'POST' ? null : raw,
              'failure_reason': reason,
            });
          },
          history: (_) => sends.isEmpty
              ? []
              : [
                  {
                    ...turn(
                      message,
                      historyStatus == 'failed' ? raw : null,
                      request: sends.single,
                      taskId: linkedTask,
                    ),
                    'status': historyStatus,
                    'failure_reason': historyReason,
                  },
                ],
        );
        addTearDown(store.dispose);
        Future<CommandController> open() async {
          final commands = CommandController(store);
          addTearDown(commands.dispose);
          await tester.pumpWidget(
            MaterialApp(
              home: ConversationPage(commands: commands, onConnect: () {}),
            ),
          );
          await tester.pumpAndSettle();
          return commands;
        }

        final commands = await open();
        await tester.enterText(find.byType(TextField), message);
        await tester.pumpAndSettle();
        await tester.tap(find.byTooltip('发送'));
        await tester.pumpAndSettle();
        final hint = find.textContaining('核对余额');
        if (pending) {
          expect(hint, findsNothing);
          await tester.pump(const Duration(seconds: 4));
          await tester.pumpAndSettle();
        }
        expect(commands.turns.single.requestId, sends.single);
        expect(hint, findsOneWidget);
        expect(find.textContaining('SECRET'), findsNothing);
        expect(find.textContaining(reason), findsNothing);
        await tester.pumpWidget(const SizedBox());
        historyStatus = 'failed';
        final reopened = await open();
        expect(reopened.turns.single.requestId, sends.single);
        expect(hint, findsOneWidget);
        expect(find.textContaining('SECRET'), findsNothing);
        historyReason = raw;
        await reopened.sync();
        await tester.pumpAndSettle();
        expect(hint, findsNothing);
        expect(find.textContaining('SECRET'), findsNothing);
        expect(find.textContaining('这条请求未完成'), findsOneWidget);
        historyReason = reason;
        linkedTask = 'task-a';
        store.tasks = [
          {
            ...task,
            'timeline_sequence': 2,
            'current_timeline_version_id': 'v2',
            'output_ready': true,
          },
        ];
        await reopened.sync();
        await tester.pumpAndSettle();
        expect(hint, findsNothing);
        expect(find.textContaining('第 2 版仍可播放'), findsOneWidget);
        expect(sends, hasLength(1));
        await tester.pumpWidget(const SizedBox());
      },
    );
  }

  testWidgets(
    'device preparation is only shown on an authorized completed home turn and clears after the host resumes',
    (tester) async {
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      var waiting = true;
      var status = 'running';
      final store = host(
        (request) => fail('unexpected request ${request.url.path}'),
        history: (_) => [
          {
            ...turn('剪这两段视频', '已保存', taskId: 'task-a'),
            'status': status,
            if (waiting) 'waiting_reason': 'await_render_device_preparation',
          },
        ],
      );
      addTearDown(store.dispose);
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      final guidance = find.textContaining('请在电脑完成设备准备');
      expect(guidance, findsNothing);
      status = 'completed';
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(guidance, findsOneWidget);
      expect(find.textContaining('await_render'), findsNothing);
      waiting = false;
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(guidance, findsNothing);
      expect(find.text('已保存'), findsOneWidget);
      store.tasks = [
        {...task, 'timeline_sequence': 2, 'output_ready': true},
      ];
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.text('作品当前第 2 版可播放'), findsNothing);
      store.tasks.single['current_timeline_version_id'] = 'v2';
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.text('作品当前第 2 版可播放'), findsOneWidget);
      expect(find.textContaining('本轮已完成'), findsNothing);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'home opens composer, requires an explicit work and sends once with verified versions',
    (tester) async {
      tester.platformDispatcher.accessibilityFeaturesTestValue =
          FakeAccessibilityFeatures(disableAnimations: true);
      addTearDown(
        tester.platformDispatcher.clearAccessibilityFeaturesTestValue,
      );
      tester.view.physicalSize = const Size(375, 812);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.reset);
      final waiting = Completer<void>();
      final sends = <String>[];
      final context = {
        ...contextData,
        'task_id': 'task-a',
        'expected_timeline_version_id': 'version-a',
        'expected_timeline_sequence': 7,
      };
      final history = <Map<String, dynamic>>[];
      final store = host((request) async {
        expect(request.method, 'POST');
        if (request.url.path == '/api/companion/command-context') {
          expect(body(request), {'task_id': 'task-a'});
          return json(context);
        }
        expect(request.url.path, '/api/companion/commands');
        final id = body(request)['client_request_id'] as String;
        expect(isCommandUuid(id), isTrue);
        expect(body(request), {
          ...context,
          'message': sends.isEmpty ? '开始剪辑视频' : '加上中文字幕',
          'client_request_id': id,
        });
        sends.add(id);
        await waiting.future;
        final reply = sends.length == 1 ? '要保留哪些片段？' : '请确认字幕语言。';
        history.add(
          turn(
            body(request)['message'] as String,
            reply,
            request: id,
            taskId: 'task-a',
            id: id,
          ),
        );
        return json({
          'conversation_id': conversation,
          'client_request_id': id,
          'task_id': 'task-a',
          'turn_id': null,
          'status': 'completed',
          'reply': reply,
        });
      }, history: (target) => target == null ? [] : history);
      addTearDown(store.dispose);
      await tester.pumpWidget(CompanionApp(store: store));
      await tester.pumpAndSettle();
      await tester.tap(find.text('告诉曜核，你想怎么剪…'));
      await tester.pumpAndSettle();
      expect(find.textContaining('device-a'), findsNothing);
      await tester.tap(find.text('新创作'));
      await tester.pumpAndSettle();
      await tester.tap(find.byType(ExpansionTile));
      await tester.pumpAndSettle();
      expect(find.textContaining('device-a'), findsNothing);
      expect(find.textContaining('workspace-a'), findsNothing);
      expect(find.text('账号：A'), findsOneWidget);
      await tester.tap(find.text('河畔日记'));
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextField), ' 开始剪辑视频 ');
      await tester.pump();
      expect(sends, isEmpty);
      await tester.tap(find.byTooltip('发送'));
      await tester.pump();
      expect(find.text('开始剪辑视频'), findsOneWidget);
      await tester.tap(find.byTooltip('发送'));
      await tester.pump();
      expect(sends, hasLength(1));
      waiting.complete();
      await tester.pumpAndSettle();
      expect(find.text('要保留哪些片段？'), findsOneWidget);
      expect(find.text('制作已完成'), findsNothing);
      expect(
        tester.widget<TextField>(find.byType(TextField)).controller!.text,
        isEmpty,
      );
      expect(find.textContaining('查看进度和结果'), findsOneWidget);
      history.add(
        turn('保留傍晚的光线', '还需要加字幕吗？', id: conversation, taskId: 'task-a'),
      );
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
      await tester.pump(const Duration(seconds: 5));
      expect(find.text('还需要加字幕吗？'), findsNothing);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();
      expect(find.text('还需要加字幕吗？'), findsOneWidget);
      expect(find.text('开始剪辑视频'), findsOneWidget);
      await tester.enterText(find.byType(TextField), '加上中文字幕');
      await tester.pump();
      await tester.pageBack();
      await tester.pumpAndSettle();
      await tester.tap(find.text('加上中文字幕'));
      await tester.pumpAndSettle();
      expect(find.text('保留傍晚的光线'), findsOneWidget);
      expect(sends, hasLength(1));
      await tester.tap(find.byTooltip('发送'));
      await tester.pumpAndSettle();
      expect(sends.toSet(), hasLength(2));
      expect(find.text('请确认字幕语言。'), findsOneWidget);
      expect(find.textContaining('查看进度和结果'), findsOneWidget);
      history.add(turn('电脑端的新消息', '继续剪辑吗？', id: turnId, taskId: 'task-a'));
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.text('电脑端的新消息'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'reply-only belongs to the confirmed turn, independent of the current job',
    (tester) async {
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      const message = '当前作品多长？';
      const reply = '我已开始剪辑。';
      const output = {
        ...task,
        'current_timeline_version_id': 'v2',
        'timeline_sequence': 2,
        'output_ready': true,
      };
      final history = <Map<String, dynamic>>[];
      late String requestId;
      Map<String, dynamic> currentJob = {
        'id': 'job-media',
        'kind': 'creation_task_media',
        'status': 'succeeded',
        'assistant_turn_id': null,
      };
      final store = host(
        (request) async {
          if (request.url.path == '/api/creation-tasks/task-a') {
            expectSync(request.method, 'GET');
            return json({'task': output});
          }
          if (request.url.path == '/api/creation-tasks/task-a/execution') {
            expectSync(request.method, 'GET');
            return json({
              'task_id': 'task-a',
              'job': {'id': currentJob['id'], 'status': currentJob['status']},
            });
          }
          if (request.url.path.endsWith('/command-context')) {
            return json({...contextData, 'task_id': 'task-a'});
          }
          expectSync(request.method, 'POST');
          requestId = body(request)['client_request_id'] as String;
          return json({
            'conversation_id': conversation,
            'client_request_id': requestId,
            'turn_id': turnId,
            'task_id': 'task-a',
            'status': 'completed',
            'reply': reply,
            'reply_only': true,
          });
        },
        history: (_) => history,
        currentTasks: () => [output],
        currentJob: (jobId) {
          expectSync(jobId, isNull, reason: 'discussion has no job origin');
          return currentJob;
        },
      )..tasks = [output];
      addTearDown(store.dispose);
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      commands.select('task-a');
      await tester.pumpAndSettle();
      commands.edit(message);
      await commands.send();
      await tester.pumpAndSettle();
      final original = find.text(reply);
      final notStarted = find.text('本轮仅回复文字，未启动制作。');
      final disclosure = find.text('查看文字回复');
      expect(notStarted, findsOneWidget);
      expect(disclosure, findsOneWidget);
      expect(original, findsNothing);
      expect(
        tester.getTopLeft(notStarted).dy,
        lessThan(tester.getTopLeft(disclosure).dy),
      );
      await tester.tap(disclosure);
      await tester.pumpAndSettle();
      expect(find.text('曜核原回复'), findsOneWidget);
      expect(original, findsOneWidget);
      expect(notStarted, findsOneWidget);
      await tester.tap(disclosure);
      await tester.pumpAndSettle();
      expect(original, findsNothing);
      expect(find.textContaining('媒体预览与处理已完成'), findsOneWidget);

      currentJob = {
        'id': 'job-earlier',
        'kind': 'creation_task_run',
        'status': 'succeeded',
        'assistant_turn_id': conversation,
      };
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.text('作品进度 · 这一步已完成'), findsOneWidget);
      expect(find.textContaining('这条请求 ·'), findsNothing);
      expect(find.textContaining('另一条请求 ·'), findsNothing);
      await tester.tap(find.text('作品当前第 2 版可播放'));
      await tester.pumpAndSettle();
      expect(
        tester.widget<TaskResultSheet>(find.byType(TaskResultSheet)).origin,
        isNull,
      );
      expect(find.text('作品当前第 2 版'), findsOneWidget);
      expect(find.text('下载并播放'), findsOneWidget);
      await tester.tap(find.byTooltip('关闭作品'));
      await tester.pumpAndSettle();

      final row = turn(message, reply, request: requestId, taskId: 'task-a');
      for (final fields in <Map<String, Object?>>[
        {},
        {'reply_only': false},
        {'reply_only': 'true'},
        {'reply_only': true, 'status': 'failed'},
        {'reply_only': true, 'status': 'recovered'},
        {'reply_only': true, 'status': 'running'},
        {
          'reply_only': true,
          'waiting_reason': 'await_render_device_preparation',
        },
      ]) {
        history
          ..clear()
          ..add({...row, ...fields});
        await commands.sync();
        await tester.pumpAndSettle();
        expect(original, findsOneWidget);
        expect(notStarted, findsNothing);
        expect(disclosure, findsNothing);
      }

      history
        ..clear()
        ..add({...row, 'reply_only': true});
      await commands.sync();
      await tester.pumpAndSettle();
      expect(original, findsNothing);
      expect(notStarted, findsOneWidget);
      expect(disclosure, findsOneWidget);

      history
        ..clear()
        ..add(row);
      currentJob = {
        'id': 'job-render',
        'kind': 'creation_task_run',
        'status': 'queued',
        'assistant_turn_id': turnId,
      };
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.text('这条请求 · 排队中'), findsOneWidget);
      expect(notStarted, findsNothing);
      expect(disclosure, findsNothing);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'only visible associated work polls one job and distinguishes queued, unlinked and older runs',
    (tester) async {
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      var calls = 0;
      Map<String, dynamic> job = {'id': 'job-a', 'status': 'queued'};
      final store = host(
        (_) async => throw StateError('read-only'),
        history: (_) => [
          turn('准备第一版', '还需要素材吗？', id: conversation, taskId: 'task-a'),
          turn('开始剪辑视频', '已提交作业。', taskId: 'task-a'),
        ],
        currentJob: (_) {
          calls++;
          return job;
        },
      );
      addTearDown(store.dispose);
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.textContaining('作品进度 · 排队中'), findsOneWidget);
      expect(calls, 1);
      job = {
        'id': 'job-a',
        'status': 'running',
        'progress': 31,
        'assistant_turn_id': turnId,
      };
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.textContaining('这条请求 · 正在处理 31%'), findsOneWidget);
      expect(calls, 2);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      await tester.pump(const Duration(seconds: 5));
      expect(calls, 2);
      job = {
        'id': 'job-b',
        'status': 'succeeded',
        'assistant_turn_id': conversation,
      };
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();
      expect(find.textContaining('另一条请求 · 这一步已完成'), findsOneWidget);
      expect(find.textContaining('这条请求 · 这一步已完成'), findsNothing);
      // Opening the desktop can finish thumbnail work without starting a cut.
      job = {
        'id': 'job-media',
        'kind': 'creation_task_media',
        'status': 'succeeded',
        'assistant_turn_id': null,
      };
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.textContaining('媒体预览与处理已完成'), findsOneWidget);
      expect(find.textContaining('这条请求 · 这一步已完成'), findsNothing);
      expect(find.textContaining('作品进度 · '), findsOneWidget);
      job = {...job, 'assistant_turn_id': turnId};
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.textContaining('这条请求 · 媒体预览与处理已完成'), findsOneWidget);
      expect(find.textContaining('未确认与本轮有关'), findsNothing);
      // The latest post-delivery check has no initiating conversation turn.
      job = {
        'id': 'job-quality',
        'kind': 'quality_check',
        'status': 'succeeded',
        'progress': 100,
        'assistant_turn_id': null,
      };
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.textContaining('质检已完成'), findsOneWidget);
      expect(find.textContaining('作品进度 · '), findsOneWidget);
      expect(find.textContaining('另一条请求 · 质检'), findsNothing);
      expect(find.textContaining('这条请求 · 质检'), findsNothing);
      expect(find.textContaining('未确认与本轮有关'), findsNothing);
      expect(find.textContaining('job-quality'), findsNothing);
      job = {'id': 'job-c', 'status': 'failed', 'assistant_turn_id': turnId};
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.textContaining('这条请求 · 处理失败'), findsOneWidget);
      expect(find.textContaining('job-c'), findsNothing);
      await tester.tap(find.text('创作对话'));
      await tester.pumpAndSettle();
      final previous = calls;
      await tester.pump(const Duration(seconds: 5));
      expect(calls, previous);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets('an open work ignores progress read before a new version', (
    tester,
  ) async {
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    final old = Completer<void>(), oldStarted = Completer<void>();
    var holdOld = false, version = 1, writes = 0;
    List<Map<String, dynamic>> tasks() => [
      {
        ...task,
        'current_timeline_version_id': 'v$version',
        'timeline_sequence': version,
        'output_ready': true,
      },
    ];
    final store = host(
      (request) async {
        if (request.method == 'POST') writes++;
        return http.Response('', 500);
      },
      history: (target) => [
        if (target == 'task-a') turn('调整这部作品', '电脑已收到要求。', taskId: target),
      ],
      currentTasks: tasks,
      currentJob: (_) async {
        final observed = version;
        if (observed == 1 && holdOld) {
          oldStarted.complete();
          await old.future;
        }
        return {
          'id': 'job-$observed',
          'assistant_turn_id': turnId,
          'status': observed == 1 ? 'running' : 'succeeded',
          if (observed == 1) 'progress': 24,
        };
      },
    )..tasks = tasks();
    addTearDown(store.dispose);
    final commands = CommandController(store);
    addTearDown(commands.dispose);
    await tester.pumpWidget(
      MaterialApp(
        home: ConversationPage(commands: commands, onConnect: () {}),
      ),
    );
    await tester.pumpAndSettle();
    commands.select('task-a');
    await tester.pumpAndSettle();
    final previous = find.text('这条请求 · 正在处理 24%');
    final completed = find.text('这条请求 · 这一步已完成');
    expect(previous, findsOneWidget);
    await tester.enterText(find.byType(TextField), '尚未发送的追问');

    holdOld = true;
    await tester.pump(const Duration(seconds: 4));
    expect(oldStarted.isCompleted, isTrue);
    version = 2;
    await store.refresh();
    await tester.pumpAndSettle();
    expect(find.text('作品当前第 2 版可播放'), findsOneWidget);
    final settledBeforeOldRead = completed.evaluate().isNotEmpty;

    old.complete();
    await tester.pumpAndSettle();
    expect(previous, findsNothing);
    expect(settledBeforeOldRead, isTrue);
    expect(completed, findsOneWidget);
    expect(find.text('尚未发送的追问'), findsOneWidget);
    expect(writes, 0);
  });

  testWidgets(
    'foreground progress ignores the previous version read still in flight',
    (tester) async {
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      final old = Completer<void>();
      var polls = 0, version = 1;
      final store = host(
        (request) =>
            fail('unexpected request ${request.method} ${request.url.path}'),
        history: (_) => [turn('开始剪辑视频', null, taskId: 'task-a')],
        currentJob: (_) async {
          final observed = version;
          if (++polls == 2) await old.future;
          return {
            'id': 'job-$observed',
            'status': 'running',
            'assistant_turn_id': turnId,
            'progress': observed == 1 ? 24 : 73,
          };
        },
      );
      addTearDown(store.dispose);
      void showVersion() {
        store.tasks = [
          {
            ...task,
            'current_timeline_version_id': 'v$version',
            'timeline_sequence': version,
            'output_ready': true,
          },
        ];
      }

      showVersion();
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.text('这条请求 · 正在处理 24%'), findsOneWidget);
      await tester.pump(const Duration(seconds: 4));
      expect(polls, 2);

      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
      version = 2;
      showVersion();
      await tester.pump();
      expect(polls, 2);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();
      expect(polls, 3);
      expect(find.text('作品当前第 2 版可播放'), findsOneWidget);
      expect(find.text('这条请求 · 正在处理 73%'), findsOneWidget);

      old.complete();
      await tester.pumpAndSettle();
      expect(find.text('这条请求 · 正在处理 73%'), findsOneWidget);
      expect(find.text('这条请求 · 正在处理 24%'), findsNothing);
    },
  );

  testWidgets(
    'reconnect ignores pre-outage job progress and only queries the pending UUID',
    (tester) async {
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      const requestId = '7de99f89-e7ae-42d4-aa5a-caf67c997493';
      final repository = CommandDraftRepository();
      final scope = commandScope(sessionFixture());
      await repository.save(
        scope,
        const CommandDraft(
          taskId: 'task-a',
          message: '开始剪辑视频',
          followUp: '保留原声',
          conversationId: conversation,
          requestId: requestId,
        ),
      );
      var online = true;
      final old = Completer<void>(), fresh = Completer<void>();
      var delayOld = false, reconnected = false;
      var lookupStatus = 200, historyStatus = 200;
      var oldStarted = false;
      final queries = <String>[];
      final store = host(
        (request) async {
          expectSync(request.method, 'GET');
          queries.add('${request.method} ${request.url.path}');
          if (lookupStatus != 200) return http.Response('', lookupStatus);
          return json({
            'task_id': 'task-a',
            'conversation_id': conversation,
            'client_request_id': requestId,
            'turn_id': turnId,
            'status': 'running',
            'reply': null,
          });
        },
        online: () => online,
        historyStatus: (target) {
          expectSync(target, 'task-a');
          return historyStatus;
        },
        currentJob: (_) async {
          if (reconnected) {
            await fresh.future;
            return {
              'id': 'job-b',
              'status': 'queued',
              'assistant_turn_id': conversation,
            };
          }
          if (delayOld) {
            oldStarted = true;
            await old.future;
          }
          return {
            'id': 'job-a',
            'status': 'succeeded',
            'assistant_turn_id': turnId,
          };
        },
        history: (_) => [
          turn('开始剪辑视频', null, taskId: 'task-a', request: requestId),
        ],
      );
      addTearDown(store.dispose);
      final commands = CommandController(store, repository: repository);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.textContaining('这条请求 · 这一步已完成'), findsOneWidget);
      delayOld = true;
      await tester.pump(const Duration(seconds: 4));
      expect(oldStarted, isTrue);
      final before = queries.length;
      online = false;
      await store.refresh();
      await tester.pumpAndSettle();
      expect(find.text('已离线'), findsOneWidget);
      expect(find.text('查看连接状态'), findsOneWidget);
      online = reconnected = true;
      await tester.tap(find.byTooltip('重新连接'));
      await tester.pumpAndSettle();
      expect(find.textContaining('正在查看进度'), findsOneWidget);
      old.complete();
      await tester.pumpAndSettle();
      expect(find.textContaining('这一步已完成'), findsNothing);
      fresh.complete();
      await tester.pumpAndSettle();
      expect(find.textContaining('另一条请求 · 排队中'), findsOneWidget);
      expect(queries.length, greaterThan(before));
      lookupStatus = 404;
      await commands.sync();
      await tester.pumpAndSettle();
      expect(find.textContaining('查看进度和结果'), findsOneWidget);
      historyStatus = 404;
      await commands.sync();
      await tester.pumpAndSettle();
      expect(find.textContaining('查看进度和结果'), findsNothing);
      expect(find.textContaining('不可访问'), findsOneWidget);
      expect(commands.turns, isEmpty);
      expect(commands.pending, isTrue);
      historyStatus = 200;
      await commands.sync();
      await tester.pumpAndSettle();
      expect(find.textContaining('查看进度和结果'), findsOneWidget);
      expect(commands.canSend, isFalse);
      lookupStatus = 403;
      await commands.sync();
      await tester.pumpAndSettle();
      expect(find.textContaining('查看进度和结果'), findsNothing);
      expect(
        queries,
        everyElement('GET /api/companion/commands/$conversation/$requestId'),
      );
      expect(commands.canSend, isFalse);
      final saved = await repository.read(scope);
      expect(saved.requestId, requestId);
      expect(saved.followUp, '保留原声');
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'result sheet keeps the opening turn distinct from current jobs and output',
    (tester) async {
      const questionTurn = '035556c1-f0f4-4e33-a054-e35b63760608';
      var version = 2;
      var executionJob = 'job-a';
      var progressJob = executionJob;
      String? owner = turnId;
      var unavailable = false;
      var fallback = false, wrongJobScope = false;
      final store = host(
        (request) async {
          switch (request.url.path) {
            case '/api/creation-tasks/task-a':
              return json({
                'task': {
                  ...task,
                  'output_ready': version != 5,
                  'current_timeline_version_id': 'v$version',
                  'timeline_sequence': version,
                },
              });
            case '/api/creation-tasks/task-a/execution':
              if (fallback) return http.Response('', 503);
              final remade = version == 4 && executionJob == 'job-a';
              return json({
                'task_id': 'task-a',
                'current_stage': 'render',
                if (remade) ...{
                  'video_ready': true,
                  'output_version': {
                    'job_id': executionJob,
                    'base_version': {
                      'timeline_version_id': 'v3',
                      'timeline_sequence': 3,
                    },
                    'result_version': {
                      'timeline_version_id': 'v4',
                      'timeline_sequence': 4,
                    },
                  },
                },
                'status_updated_at': '2026-12-12T11:05:00+08:00',
                'job': {
                  'id': executionJob,
                  'workspace_id': 'workspace-a',
                  'task_id': 'task-a',
                  'status': remade ? 'succeeded' : 'running',
                  'progress': remade ? 100 : 42,
                  'attempt': 1,
                },
              });
            case '/api/assistant/turns/$turnId/trace':
            case '/api/assistant/turns/$conversation/trace':
              return http.Response('', 404);
            default:
              fail('unexpected route ${request.url.path}');
          }
        },
        history: (_) => [
          turn(
            '开始剪辑视频',
            '已提交作业。',
            taskId: 'task-a',
            request: '7de99f89-e7ae-42d4-aa5a-caf67c997493',
          ),
          {
            ...turn('', '已自动检查成片。', taskId: 'task-a', id: conversation),
            'message': null,
          },
          {
            ...turn('现在有多长？', '六秒。', taskId: 'task-a', id: questionTurn),
            'reply_only': true,
          },
        ],
        currentJob: (jobId) {
          if (fallback) {
            expectSync(jobId, isNull);
            if (unavailable) throw http.ClientException('offline');
            return {
              'id': progressJob,
              'task_id': wrongJobScope ? 'task-b' : 'task-a',
              'kind': 'creation_task_execution',
              'status': 'running',
              'progress': 42,
              'assistant_turn_id': owner,
            };
          }
          if (jobId == null) {
            return {
              'id': 'qc',
              'kind': 'quality_check',
              'status': 'succeeded',
              'progress': 100,
              'attempt': 1,
            };
          }
          expectSync(jobId, executionJob);
          if (unavailable) throw http.ClientException('offline');
          return {
            'id': progressJob,
            'kind': 'creation_task_execution',
            'status': 'succeeded',
            'progress': 100,
            'attempt': 1,
            'assistant_turn_id': owner,
          };
        },
      );
      addTearDown(store.dispose);
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.text('已自动检查成片。'), findsOneWidget);
      expect(find.text('本轮仅回复文字，未启动制作。'), findsOneWidget);
      expect(find.textContaining('查看进度和结果'), findsOneWidget);
      await tester.tap(find.textContaining('查看进度和结果'));
      await tester.pumpAndSettle();
      expect(
        tester
            .widget<TaskResultSheet>(find.byType(TaskResultSheet))
            .origin
            ?.turnId,
        turnId,
      );
      void checkExecution(String label) {
        expect(find.textContaining('$label · 执行中'), findsOneWidget);
        expect(find.textContaining('作业 $executionJob'), findsOneWidget);
        expect(find.text('进度：42%'), findsOneWidget);
        expect(find.text('阶段：render'), findsOneWidget);
        expect(find.textContaining('这版成片不一定对应这条请求'), findsOneWidget);
      }

      Future<void> refresh() async {
        await tester.tap(find.text('刷新作品状态'));
        await tester.pumpAndSettle();
      }

      for (final detail in ['作业', '回合', 'job-a', turnId, 'Trace']) {
        expect(
          find.descendant(
            of: find.byType(TaskResultSheet),
            matching: find.textContaining(detail),
          ),
          findsNothing,
        );
      }
      await tester.tap(find.text('问题详情'));
      await tester.pumpAndSettle();
      checkExecution('本轮发起的作业');
      expect(find.textContaining('第 2 版'), findsOneWidget);

      // A desktop edit (v3) was rendered as v4 using the original job.
      version = 4;
      await refresh();
      expect(find.textContaining('本轮发起的作业 · 执行已完成'), findsOneWidget);
      expect(find.textContaining('作业 job-a'), findsOneWidget);
      expect(find.textContaining('作品当前第 4 版'), findsOneWidget);
      expect(find.textContaining('这版成片不一定对应这条请求'), findsOneWidget);

      executionJob = 'job-b';
      await refresh();
      checkExecution('作业发起回合未确认');
      expect(find.textContaining('回合 $turnId'), findsNothing);

      progressJob = executionJob;
      owner = conversation;
      await refresh();
      checkExecution('其他回合发起的作业');

      owner = null;
      await refresh();
      checkExecution('作业发起回合未确认');

      unavailable = true;
      await refresh();
      checkExecution('作业发起回合未确认');

      // The next edit has no output. Keep request ownership visible without
      // exposing the identifiers or offering playback of the previous cut.
      await tester.tap(find.text('问题详情'));
      await tester.pumpAndSettle();
      version = 5;
      await refresh();
      expect(find.text('作品进度 · 正在处理'), findsOneWidget);
      expect(find.text('下载并播放'), findsNothing);
      expect(find.textContaining('job-b'), findsNothing);
      unavailable = false;
      owner = conversation;
      await refresh();
      expect(find.text('另一条请求 · 正在处理'), findsOneWidget);
      owner = turnId;
      await refresh();
      expect(find.text('这条请求 · 正在处理'), findsOneWidget);
      expect(find.textContaining(turnId), findsNothing);

      fallback = true;
      await refresh();
      expect(find.text('这条请求 · 正在处理'), findsOneWidget);
      owner = conversation;
      await refresh();
      expect(find.text('另一条请求 · 正在处理'), findsOneWidget);
      owner = null;
      await refresh();
      expect(find.text('作品进度 · 正在处理'), findsOneWidget);

      owner = turnId;
      wrongJobScope = true;
      await refresh();
      expect(find.text('作品进度 · 进度暂时无法确认'), findsOneWidget);
      expect(find.text('这条请求 · 正在处理'), findsNothing);

      wrongJobScope = false;
      version = 6;
      await refresh();
      expect(find.text('下载并播放'), findsOneWidget);
      expect(find.textContaining('作品当前第 6 版'), findsOneWidget);
      expect(find.textContaining('这版成片不一定对应这条请求'), findsOneWidget);
      await tester.tap(find.text('问题详情'));
      await tester.pumpAndSettle();
      expect(find.text('本轮发起的作业 · 执行中'), findsOneWidget);

      unavailable = true;
      await refresh();
      expect(find.text('作业发起回合未确认 · 执行状态未知'), findsOneWidget);
      expect(find.textContaining('本轮发起的作业'), findsNothing);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'new creation keeps ordered videos through edits, restart and refusal, and sends only the checked IDs',
    (tester) async {
      tester.view.physicalSize = const Size(320, 568);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.reset);
      final sent = <Map<String, dynamic>>[];
      var connected = true;
      final store = host((request) async {
        if (request.url.path.endsWith('/command-context')) {
          return json(contextData);
        }
        expect(request.method, 'POST');
        expect(request.url.path, '/api/companion/commands');
        final input = body(request);
        sent.add(input);
        if (sent.length == 1) {
          return http.Response(
            jsonEncode({
              'detail': {'error': AppFailure.commandConflict},
            }),
            409,
          );
        }
        return json({
          'conversation_id': conversation,
          'client_request_id': input['client_request_id'],
          'task_id': null,
          'turn_id': turnId,
          'status': 'completed',
          'reply': '收到',
        });
      }, online: () => connected);
      addTearDown(store.dispose);
      final initial = CommandController(store);
      await tester.pump();
      initial.select('task-a');
      initial.edit('保留原声');
      expect(initial.attachVideos([video(1)]), isFalse);
      expect(initial.draft.taskId, 'task-a');
      initial.select(null);
      expect(
        initial.attachVideos([video(1), video(2, state: 'received')]),
        isFalse,
      );
      expect(initial.attachVideos([video(1, member: 'other')]), isFalse);
      expect(initial.attachVideos([video(1), video(1)]), isFalse);
      expect(initial.attachVideos(List.generate(13, video)), isFalse);
      expect(initial.attachVideos([video(3), video(1), video(2)]), isTrue);
      expect(initial.attachVideos([video(4)]), isFalse);
      expect(initial.draft.message, '保留原声');
      initial.select('task-a');
      expect(initial.draft.taskId, isNull);
      initial.edit('按顺序拼接，保留原声');
      await tester.pumpAndSettle();
      initial.dispose();

      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.text('1 · 片段3.mp4'), findsOneWidget);
      expect(find.text('按顺序拼接，保留原声'), findsOneWidget);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      connected = false;
      await store.refresh();
      await tester.pumpAndSettle();
      connected = true;
      await store.refresh();
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();
      expect(find.text('按顺序拼接，保留原声'), findsOneWidget);
      expect(commands.draft.videos.map((item) => item.requestId), [
        video(3).requestId,
        video(1).requestId,
        video(2).requestId,
      ]);
      expect(sent, isEmpty);
      await tester.tap(find.byTooltip('移除第 1 段视频'));
      await tester.pumpAndSettle();
      expect(find.text('1 · 片段1.mp4'), findsOneWidget);
      await tester.tap(find.byTooltip('发送'));
      await tester.pumpAndSettle();
      expect(commands.pending, isFalse);
      expect(sent, hasLength(1));
      expect(sent.single, {
        ...contextData,
        'client_request_id': isA<String>(),
        'message': '按顺序拼接，保留原声',
        'transfer_request_ids': [video(1).requestId, video(2).requestId],
      });
      expect(find.text('1 · 片段1.mp4'), findsOneWidget);
      for (var i = 0; i < 2; i++) {
        await tester.tap(find.byTooltip('移除第 1 段视频'));
        await tester.pumpAndSettle();
      }
      await tester.tap(find.byTooltip('发送'));
      await tester.pumpAndSettle();
      expect(sent, hasLength(2));
      expect(sent.last.containsKey('transfer_request_ids'), isFalse);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'offline draft survives reopening, lost response is query-only through restart, 404 and mismatched receipt',
    (tester) async {
      final sent = <String>[];
      var queries = 0;
      final store = host((request) async {
        if (request.url.path == '/api/companion/command-context') {
          expect(body(request), {'task_id': null});
          return json(contextData);
        }
        if (request.method == 'POST') {
          final id = body(request)['client_request_id'] as String;
          sent.add(id);
          final saved = await CommandDraftRepository().read(
            commandScope(sessionFixture()),
          );
          expect(saved.message, '剪一段雨景');
          expect(saved.videos.single.requestId, video(1).requestId);
          expect(body(request)['transfer_request_ids'], [video(1).requestId]);
          expect(saved.conversationId, conversation);
          expect(saved.requestId, id);
          throw http.ClientException('offline');
        }
        expect(
          request.url.path,
          '/api/companion/commands/$conversation/${sent.single}',
        );
        if (++queries == 1) return http.Response('', 404);
        return json({
          'conversation_id': conversation,
          'client_request_id': queries == 2 ? conversation : sent.single,
          'task_id': null,
          'turn_id': null,
          'status': queries == 3 ? 'running' : 'completed',
          'reply': queries == 2
              ? '错误的回复'
              : queries == 3
              ? null
              : '请选择素材。',
        });
      })..connected = false;
      addTearDown(store.dispose);
      Future<CommandController> open() async {
        final commands = CommandController(store);
        addTearDown(commands.dispose);
        await tester.pumpWidget(
          MaterialApp(
            home: ConversationPage(commands: commands, onConnect: () {}),
          ),
        );
        await tester.pumpAndSettle();
        return commands;
      }

      final first = await open();
      await tester.enterText(find.byType(TextField), '剪一段雨景');
      await tester.pumpAndSettle();
      await tester.tap(find.byTooltip('发送'));
      expect(sent, isEmpty);
      await tester.pumpWidget(const SizedBox());
      await store.refresh();
      expect(first.draft.message, '剪一段雨景');
      final online = await open();
      expect(online.attachVideos([video(1)]), isTrue);
      await tester.pumpAndSettle();
      expect(find.text('剪一段雨景'), findsOneWidget);
      await tester.tap(find.byTooltip('发送'));
      await tester.pumpAndSettle();
      await tester.pumpWidget(const SizedBox());
      final resumed = await open();
      expect(resumed.attachVideos([video(2)]), isFalse);
      expect(resumed.draft.videos.single.requestId, video(1).requestId);
      expect(queries, 1);
      expect(find.text('剪一段雨景'), findsOneWidget);
      await tester.enterText(find.byType(TextField), '保留原声');
      await tester.pumpAndSettle();
      for (var i = 0; i < 3; i++) {
        expect(resumed.canSend, isFalse);
        await tester.pump(const Duration(seconds: 4));
        await tester.pumpAndSettle();
        expect(find.text('错误的回复'), findsNothing);
      }
      expect(sent, hasLength(1));
      expect(find.text('请选择素材。'), findsOneWidget);
      expect(find.text('保留原声'), findsOneWidget);
      expect(resumed.canSend, isTrue);
      expect(resumed.draft.videos, isEmpty);
      expect(find.byTooltip('发送'), findsOneWidget);
    },
  );

  testWidgets(
    'terminal receipt survives lost and stale history without unlocking another running turn',
    (tester) async {
      const requestId = '7de99f89-e7ae-42d4-aa5a-caf67c997493';
      const message = '开始剪辑视频';
      const reply = '剪辑要求已收到。';
      final repository = CommandDraftRepository();
      final scope = commandScope(sessionFixture());
      await repository.save(
        scope,
        const CommandDraft(
          taskId: 'task-a',
          message: message,
          followUp: '保留原声',
          conversationId: conversation,
          requestId: requestId,
        ),
      );
      var completed = false, offline = false, desktopRunning = false;
      final store = host(
        (request) async {
          expectSync(request.method, 'GET');
          expectSync(
            request.url.path,
            '/api/companion/commands/$conversation/$requestId',
          );
          return json({
            'task_id': 'task-a',
            'conversation_id': conversation,
            'client_request_id': requestId,
            'turn_id': turnId,
            'status': completed ? 'completed' : 'running',
            'reply': completed ? reply : null,
            'reply_only': completed,
          });
        },
        history: (_) {
          if (offline) throw http.ClientException('history connection lost');
          return [
            turn(message, null, request: requestId, taskId: 'task-a'),
            if (desktopRunning)
              turn('电脑上的新要求', null, id: conversation, taskId: 'task-a'),
          ];
        },
      );
      addTearDown(store.dispose);
      final commands = CommandController(store, repository: repository);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      expect(commands.pending, isTrue);
      final disclosure = find.text('查看文字回复');
      expect(disclosure, findsNothing);
      await tester.showKeyboard(find.byType(TextField));
      const composing = TextEditingValue(
        text: '保留yuan',
        selection: TextSelection.collapsed(offset: 6),
        composing: TextRange(start: 2, end: 6),
      );
      tester.testTextInput.updateEditingValue(composing);
      await tester.pump();
      void expectActiveDraft() {
        final field = tester.widget<EditableText>(
          find.descendant(
            of: find.byType(TextField),
            matching: find.byType(EditableText),
          ),
        );
        expect(field.focusNode.hasFocus, isTrue);
        expect(field.controller.value, composing);
      }

      expectActiveDraft();
      final created = commands.turns.single.createdAt;
      completed = offline = true;
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(commands.historyError, isNotNull);
      expect(find.text(reply), findsNothing);
      expect(find.text('本轮仅回复文字，未启动制作。'), findsOneWidget);
      expect(find.text('曜核正在处理…'), findsNothing);
      expect(commands.turns.single.createdAt, created);
      expect(commands.canSend, isTrue);
      expectActiveDraft();
      final saved = await repository.read(scope);
      expect(saved.requestId, isNull);
      expect(saved.message, composing.text);

      offline = false;
      desktopRunning = true;
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(commands.turns.map((t) => t.status), [
        CommandStatus.completed,
        CommandStatus.running,
      ]);
      expectActiveDraft();
      expect(find.text('电脑上的新要求'), findsOneWidget);
      expect(commands.canSend, isFalse);
      await tester.tap(disclosure);
      await tester.pumpAndSettle();
      expect(find.text(reply), findsOneWidget);
      expect(find.text('本轮仅回复文字，未启动制作。'), findsOneWidget);
      expect(find.text(composing.text), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'an interrupted history read keeps the focused composer and IME composition',
    (tester) async {
      final delayed = Completer<void>();
      var online = true, waitForHistory = false;
      final store = host(
        (_) async => fail('draft must not be submitted'),
        online: () => online,
        history: (_) async {
          if (waitForHistory) await delayed.future;
          return [];
        },
      );
      addTearDown(store.dispose);
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      await tester.showKeyboard(find.byType(TextField));
      const composing = TextEditingValue(
        text: '保留yuan',
        selection: TextSelection.collapsed(offset: 6),
        composing: TextRange(start: 2, end: 6),
      );
      tester.testTextInput.updateEditingValue(composing);
      await tester.pump();

      void checkComposition() {
        final field = tester.widget<EditableText>(find.byType(EditableText));
        expect(field.focusNode.hasFocus, isTrue);
        expect(field.controller.value, composing);
      }

      checkComposition();
      waitForHistory = true;
      final read = commands.sync();
      await tester.pump();
      online = false;
      await store.refresh();
      await tester.pump();
      checkComposition();

      waitForHistory = false;
      online = true;
      await store.refresh();
      await tester.pump();
      delayed.complete();
      await read;
      await tester.pump();
      checkComposition();
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'resuming an existing work reads new replies before the old GET returns',
    (tester) async {
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      final oldRead = Completer<void>(), oldStarted = Completer<void>();
      final nextWork = {...task, 'id': 'task-b', 'name': '雨后小城'};
      var holdOld = false, newReply = false;
      var workReads = 0;
      final store = host(
        (_) async => fail('foreground recovery must not submit'),
        history: (target) async {
          if (target == null) return [];
          if (target == 'task-b') {
            return [turn('第二部作品', '第二部作品的回复', taskId: target)];
          }
          workReads++;
          final reply = newReply ? '电脑新增的回复' : '电脑旧回复';
          if (holdOld) {
            oldStarted.complete();
            await oldRead.future;
          }
          return [turn('核对作品', reply, taskId: target)];
        },
      )..tasks = [task, nextWork];
      addTearDown(store.dispose);
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('新创作'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('河畔日记'));
      await tester.pumpAndSettle();
      expect(find.text('电脑旧回复'), findsOneWidget);
      await tester.enterText(find.byType(TextField), '尚未发出的追问');
      await tester.pump();

      holdOld = true;
      final read = commands.sync();
      await oldStarted.future;
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
      final beforeResume = workReads;
      newReply = true;
      holdOld = false;
      await tester.pump(const Duration(seconds: 5));
      expect(workReads, beforeResume);
      expect(find.text('电脑新增的回复'), findsNothing);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();
      expect(find.text('电脑新增的回复'), findsOneWidget);
      expect(find.text('尚未发出的追问'), findsOneWidget);

      await tester.tap(
        find.descendant(of: find.byType(AppBar), matching: find.text('河畔日记')),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('雨后小城'));
      await tester.pumpAndSettle();
      oldRead.complete();
      await read;
      await tester.pumpAndSettle();
      expect(find.text('第二部作品的回复'), findsOneWidget);
      expect(find.text('电脑旧回复'), findsNothing);
      expect(find.text('电脑新增的回复'), findsNothing);
      expect(find.text('尚未发出的追问'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
    },
  );

  for (final change in ['none', 'new draft', 'other work', 'disconnected']) {
    testWidgets(
      'late draft save failure respects its target after backgrounding ($change)',
      (tester) async {
        tester.binding.handleAppLifecycleStateChanged(
          AppLifecycleState.resumed,
        );
        final historyStarted = Completer<void>(),
            historyReturns = Completer<void>();
        var holdHistory = false;
        final store =
            host(
                (_) async => fail('saving a draft must not submit'),
                history: (_) async {
                  if (holdHistory) {
                    historyStarted.complete();
                    await historyReturns.future;
                  }
                  return [];
                },
              )
              ..tasks = [
                task,
                {...task, 'id': 'task-b', 'name': '雨后小城'},
              ];
        addTearDown(store.dispose);
        final repository = _DelayedEditSave();
        final commands = CommandController(store, repository: repository);
        addTearDown(commands.dispose);
        await tester.pumpWidget(
          MaterialApp(
            home: ConversationPage(commands: commands, onConnect: () {}),
          ),
        );
        await tester.pumpAndSettle();
        commands.select('task-a');
        await tester.pumpAndSettle();
        holdHistory = true;
        final read = commands.sync();
        await historyStarted.future;
        await tester.enterText(
          find.byType(TextField),
          _DelayedEditSave.message,
        );
        await repository.started.future;
        tester.binding.handleAppLifecycleStateChanged(
          AppLifecycleState.inactive,
        );
        holdHistory = false;
        tester.binding.handleAppLifecycleStateChanged(
          AppLifecycleState.resumed,
        );
        await tester.pumpAndSettle();
        if (change == 'new draft') {
          await tester.enterText(find.byType(TextField), '这是后来输入的新草稿');
        } else if (change == 'other work') {
          commands.select('task-b');
        } else if (change == 'disconnected') {
          await store.disconnect();
        }
        repository.result.completeError(Exception('storage unavailable'));
        historyReturns.complete();
        await read;
        await tester.pumpAndSettle();
        final warning = find.text('草稿尚未保存，请检查手机存储。');
        expect(warning, change == 'none' ? findsOneWidget : findsNothing);
        if (change == 'none' || change == 'other work') {
          expect(find.text(_DelayedEditSave.message), findsOneWidget);
        }
        await tester.pumpWidget(const SizedBox());
      },
    );
  }

  testWidgets(
    'an unsaved follow-up stays visible while the original request is still running',
    (tester) async {
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      const requestId = '7de99f89-e7ae-42d4-aa5a-caf67c997493';
      const lookup = 'GET /api/companion/commands/$conversation/$requestId';
      final scope = commandScope(sessionFixture());
      final repository = _DelayedEditSave();
      await repository.save(
        scope,
        const CommandDraft(
          message: '开始剪辑视频',
          taskId: 'task-a',
          conversationId: conversation,
          requestId: requestId,
        ),
      );
      final requests = <String>[];
      var completed = false, desktopReplied = false;
      final store = host(
        (request) async {
          final route = '${request.method} ${request.url.path}';
          expectSync(route, lookup);
          requests.add(route);
          return json({
            'task_id': 'task-a',
            'conversation_id': conversation,
            'client_request_id': requestId,
            'turn_id': turnId,
            'status': completed ? 'completed' : 'running',
            'reply': completed ? '电脑已经完成处理。' : null,
          });
        },
        history: (_) => [
          turn('开始剪辑视频', null, request: requestId, taskId: 'task-a'),
          if (desktopReplied)
            turn('电脑上的补充', '已保留环境声。', id: conversation, taskId: 'task-a'),
        ],
      );
      addTearDown(store.dispose);
      final commands = CommandController(store, repository: repository);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextField), _DelayedEditSave.message);
      await repository.started.future;
      repository.result.completeError(Exception('storage unavailable'));
      await tester.pumpAndSettle();
      final warning = find.text('草稿尚未保存，请检查手机存储。');
      expect(warning, findsOneWidget);
      expect((await repository.read(scope)).followUp, isEmpty);

      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      desktopReplied = true;
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();
      expect(warning, findsOneWidget);
      expect(find.text('已保留环境声。'), findsOneWidget);
      expect(find.text(_DelayedEditSave.message), findsOneWidget);
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(requests, [lookup, lookup, lookup]);
      expect(warning, findsOneWidget);
      expect((await repository.read(scope)).followUp, isEmpty);

      completed = true;
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(requests, [lookup, lookup, lookup, lookup]);
      expect(warning, findsNothing);
      expect((await repository.read(scope)).message, _DelayedEditSave.message);
      expect(find.text(_DelayedEditSave.message), findsOneWidget);
      expect(find.text('电脑已经完成处理。'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'a completed receipt save failure remains visible across backgrounding',
    (tester) async {
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      const requestId = '7de99f89-e7ae-42d4-aa5a-caf67c997493';
      final repository = _DelayedReceiptSave();
      final scope = commandScope(sessionFixture());
      await repository.save(
        scope,
        const CommandDraft(
          message: '开始剪辑视频',
          followUp: '保留原声',
          taskId: 'task-a',
          conversationId: conversation,
          requestId: requestId,
        ),
      );
      final requests = <String>[];
      final store = host((request) async {
        requests.add('${request.method} ${request.url.path}');
        return json({
          'task_id': 'task-a',
          'conversation_id': conversation,
          'client_request_id': requestId,
          'turn_id': turnId,
          'status': 'completed',
          'reply': '电脑已经收到。',
        });
      });
      addTearDown(store.dispose);
      final commands = CommandController(store, repository: repository);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await repository.started.future;
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();
      const lookup = 'GET /api/companion/commands/$conversation/$requestId';
      repository.result.completeError(Exception('storage unavailable'));
      await tester.pumpAndSettle();
      expect(find.text('无法保存指令状态，请检查手机存储。'), findsOneWidget);
      expect(requests, [lookup]);
      expect(commands.pending, isTrue);
      expect((await repository.read(scope)).requestId, requestId);
      expect(find.text('电脑已经收到。'), findsOneWidget);
      expect(find.text('保留原声'), findsOneWidget);

      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(commands.pending, isFalse);
      expect((await repository.read(scope)).requestId, isNull);
      expect((await repository.read(scope)).message, '保留原声');
      expect(requests, [lookup, lookup]);
      expect(find.text('无法保存指令状态，请检查手机存储。'), findsNothing);
      await tester.pumpWidget(const SizedBox());
    },
  );

  for (final delayed in ['receipt', 'history']) {
    test(
      'reconnect reconciles the pending UUID before late $delayed returns',
      () async {
        const id = '7de99f89-e7ae-42d4-aa5a-caf67c997493';
        final repository = CommandDraftRepository();
        final scope = commandScope(sessionFixture());
        await repository.save(
          scope,
          const CommandDraft(
            taskId: 'task-a',
            message: '开始剪辑视频',
            followUp: '保留原声',
            conversationId: conversation,
            requestId: id,
          ),
        );
        final started = Completer<void>(), release = Completer<void>();
        var online = true, completed = false;
        Future<void> delayOldRead(String path) async {
          if (path == delayed && !completed) {
            started.complete();
            await release.future;
          }
        }

        final store = host(
          (request) async {
            expectSync(request.method, 'GET');
            expectSync(
              request.url.path,
              '/api/companion/commands/$conversation/$id',
            );
            final done = completed;
            await delayOldRead('receipt');
            return json({
              'task_id': 'task-a',
              'conversation_id': conversation,
              'client_request_id': id,
              'turn_id': turnId,
              'status': done ? 'completed' : 'running',
              'reply': done ? '请确认要保留的片段。' : null,
              'reply_only': done,
            });
          },
          online: () => online,
          history: (_) async {
            await delayOldRead('history');
            // Even the new history can still lag behind the original receipt.
            return [turn('开始剪辑视频', null, request: id, taskId: 'task-a')];
          },
        );
        addTearDown(store.dispose);
        final commands = CommandController(store, repository: repository)
          ..watch(true);
        addTearDown(commands.dispose);
        await started.future;
        online = false;
        await store.refresh();
        expect(commands.pending, isTrue);
        expect((await repository.read(scope)).requestId, id);
        expect(commands.canSend, isFalse);
        online = completed = true;
        await store.refresh();
        await pumpEventQueue();
        expect(commands.pending, isFalse);
        expect(commands.turns.single.replyOnly, isTrue);
        release.complete();
        await pumpEventQueue();
        expect(commands.turns.single.reply, '请确认要保留的片段。');
        expect(commands.canSend, isTrue);
        final saved = await repository.read(scope);
        expect(saved.requestId, isNull);
        expect(saved.message, '保留原声');
      },
    );
  }

  test(
    'background denial invalidates late history but keeps pending UUID and draft',
    () async {
      const id = '7de99f89-e7ae-42d4-aa5a-caf67c997493';
      final repository = CommandDraftRepository();
      final scope = commandScope(sessionFixture());
      await repository.save(
        scope,
        const CommandDraft(
          taskId: 'task-a',
          message: '开始剪辑视频',
          followUp: '保留原声',
          conversationId: conversation,
          requestId: id,
        ),
      );
      var sessionStatus = 200;
      final lateHistory = Completer<void>(), started = Completer<void>();
      var text = '旧消息';
      final store = host(
        (request) async {
          expectSync(request.method, 'GET');
          expectSync(
            request.url.path,
            '/api/companion/commands/$conversation/$id',
          );
          return json({
            'task_id': 'task-a',
            'conversation_id': conversation,
            'client_request_id': id,
            'turn_id': turnId,
            'status': 'running',
            'reply': null,
          });
        },
        sessionStatus: () => sessionStatus,
        history: (_) async {
          final message = text;
          if (message == '迟到消息') {
            started.complete();
            await lateHistory.future;
          }
          return [turn(message, null, request: id, taskId: 'task-a')];
        },
      );
      addTearDown(store.dispose);
      await store.refresh();
      final commands = CommandController(store, repository: repository)
        ..watch(true);
      addTearDown(commands.dispose);
      await pumpEventQueue();
      expect(commands.turns.single.message, '旧消息');
      text = '迟到消息';
      final lateRead = commands.sync();
      await started.future;
      sessionStatus = 503;
      await store.refresh();
      expect(commands.turns.single.message, '旧消息');
      expect(store.tasks, isNotEmpty);
      sessionStatus = 403;
      await store.refresh();
      expect(commands.turns, isEmpty);
      expect(store.tasks, isEmpty);
      expect(commands.pending, isTrue);
      expect(commands.draft.followUp, '保留原声');
      sessionStatus = 200;
      text = '授权恢复后的消息';
      await store.refresh();
      await pumpEventQueue();
      expect(commands.turns.single.message, text);
      lateHistory.complete();
      await lateRead;
      expect(commands.turns.single.message, text);
      expect(commands.canSend, isFalse);
      final saved = await repository.read(scope);
      expect(saved.requestId, id);
      expect(saved.followUp, '保留原声');
    },
  );

  test(
    'identity change hides old replies without discarding the draft',
    () async {
      var member = 'member-a';
      final store = host(
        (_) async => fail('read-only'),
        member: () => member,
        history: (_) => [turn('开始剪辑视频', '已生成第一版。')],
      );
      addTearDown(store.dispose);
      final commands = CommandController(store)..watch(true);
      addTearDown(commands.dispose);
      await pumpEventQueue();
      commands.edit('保留原声');
      expect(commands.turns.single.reply, '已生成第一版。');
      expect(commands.canSend, isTrue);
      member = 'member-b';
      await commands.sync();
      expect(commands.turns, isEmpty);
      expect(commands.canSend, isFalse);
      expect(commands.draft.message, '保留原声');
      member = 'member-a';
      await commands.sync();
      expect(commands.turns.single.reply, '已生成第一版。');
      expect(commands.canSend, isTrue);
    },
  );

  test(
    'confirmed reply survives a failed follow-up before history catches up',
    () async {
      const id = '7de99f89-e7ae-42d4-aa5a-caf67c997493';
      final scope = commandScope(sessionFixture());
      final repository = CommandDraftRepository();
      await repository.save(
        scope,
        const CommandDraft(
          message: '开始剪辑视频',
          followUp: '保留原声',
          conversationId: conversation,
          requestId: id,
        ),
      );
      var reads = 0, contextAttempts = 0;
      var historyOnline = false;
      final store = host(
        (request) async {
          if (request.url.path.endsWith('/command-context')) {
            contextAttempts++;
            throw http.ClientException('lost connection before submit');
          }
          expectSync(request.method, 'GET');
          expectSync(
            request.url.path,
            '/api/companion/commands/$conversation/$id',
          );
          reads++;
          return json({
            'task_id': null,
            'conversation_id': conversation,
            'client_request_id': id,
            'turn_id': turnId,
            'status': reads == 1 ? 'running' : 'completed',
            'reply': reads == 1 ? null : '原轮已经完成',
          });
        },
        history: (_) {
          if (historyOnline) return [turn('开始剪辑视频', '电脑回读结果', request: id)];
          if (reads > 1) throw http.ClientException('lost history connection');
          return [];
        },
      );
      addTearDown(store.dispose);
      final commands = CommandController(store, repository: repository)
        ..watch(true);
      addTearDown(commands.dispose);
      await pumpEventQueue();
      expect(commands.turns.single.status, CommandStatus.running);
      await commands.sync();
      expect(commands.historyError, isNotNull);
      expect(commands.canSend, isTrue);
      await commands.send();
      expect(contextAttempts, 1);
      expect((await repository.read(scope)).message, '保留原声');
      expect(commands.turns.single.reply, '原轮已经完成');
      historyOnline = true;
      await commands.sync();
      expect(commands.turns.single.reply, '电脑回读结果');
      expect(reads, 2);
    },
  );

  for (final differentRequest in [true, false]) {
    test(
      'receipt cannot replace running history with a different ${differentRequest ? "request" : "turn"}',
      () async {
        String? sent;
        final store = host(
          (request) async {
            if (request.url.path.endsWith('command-context')) {
              return json(contextData);
            }
            sent = body(request)['client_request_id'] as String;
            return json({
              'task_id': null,
              'conversation_id': conversation,
              'client_request_id': sent,
              'turn_id': turnId,
              'status': 'completed',
              'reply': '本轮已结束',
            });
          },
          history: (_) => [
            if (sent != null)
              turn(
                '电脑指令',
                null,
                request: differentRequest ? conversation : sent,
                id: differentRequest ? turnId : conversation,
              ),
          ],
        );
        addTearDown(store.dispose);
        final commands = CommandController(store)..watch(true);
        addTearDown(commands.dispose);
        await pumpEventQueue();
        commands.edit('开始剪辑视频');
        await commands.send();
        await pumpEventQueue();
        expect(commands.turns.single.status, CommandStatus.running);
        expect(commands.turns.single.reply, isNull);
        commands.edit('保留原声');
        expect(commands.canSend, isFalse);
      },
    );
  }

  const emptyHome = {
    'task_id': null,
    'conversation_id': '9d807285-1480-441c-904a-fadaded6bb78',
    'expected_draft_version': 0,
    'expected_reference_version': 0,
    'expected_timeline_version_id': null,
    'expected_timeline_sequence': null,
  };
  const latestTurn = '494fe7c6-f237-4546-ab2c-0b77a2e26ccb';
  final newId = emptyHome['conversation_id'] as String;
  testWidgets(
    'fresh home keeps selections, ignores late history and waits for explicit send',
    (tester) async {
      var active = conversation;
      final old = [turn('之前的要求', '原回复'), turn('', '作品已就绪', id: latestTurn)];
      final delayed = Completer<List<Map<String, dynamic>>>();
      var hold = false;
      final posts = <Map<String, dynamic>>[];
      final store = host(
        (request) async {
          expectSync(request.method, 'POST');
          final payload = body(request);
          posts.add(payload);
          if (request.url.path.endsWith('/command-context')) {
            if (payload.containsKey('new_home_from')) active = newId;
            return json(emptyHome);
          }
          expectSync(request.url.path, '/api/companion/commands');
          return json({
            'task_id': null,
            'conversation_id': active,
            'turn_id': latestTurn,
            'client_request_id': payload['client_request_id'],
            'status': 'completed',
            'reply': '新作品已开始',
          });
        },
        currentConversation: () => active,
        history: (_) {
          if (active == newId) return [];
          return hold ? delayed.future : old;
        },
      );
      addTearDown(store.dispose);
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: ConversationPage(commands: commands, onConnect: () {}),
        ),
      );
      await tester.pumpAndSettle();
      const words = '  按上传顺序拼接  ';
      await tester.enterText(find.byType(TextField), words);
      expect(commands.attachVideos([video(1), video(2)]), isTrue);
      await tester.pumpAndSettle();
      await tester.tap(find.text('创作对话'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('继续当前对话'));
      await tester.pumpAndSettle();
      expect(posts, isEmpty);
      expect(find.text('原回复'), findsOneWidget);
      hold = true;
      final late = commands.sync();
      await tester.pump();
      await tester.tap(find.text('创作对话'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('另开新创作'));
      await tester.pumpAndSettle();
      delayed.complete(old);
      await late;
      await tester.pumpAndSettle();
      expect(posts, [
        {
          'task_id': null,
          'new_home_from': {
            'conversation_id': conversation,
            'last_turn_id': latestTurn,
          },
        },
      ]);
      expect(find.text('原回复'), findsNothing);
      expect(find.text('之前的要求'), findsNothing);
      expect(commands.turns, isEmpty);
      expect(commands.homeOrigin, isNull);
      expect(
        tester.widget<TextField>(find.byType(TextField)).controller!.text,
        words,
      );
      final saved = await CommandDraftRepository().read(
        commandScope(sessionFixture()),
      );
      expect(saved.conversationId, newId);
      expect(saved.message, words);
      expect(saved.videos.map((v) => v.requestId), [
        video(1).requestId,
        video(2).requestId,
      ]);
      await tester.tap(find.byTooltip('发送'));
      await tester.pumpAndSettle();
      expect(posts, hasLength(3));
      expect(posts[1], {'task_id': null});
      expect(posts.last['conversation_id'], newId);
      expect(posts.last['message'], words.trim());
      expect(posts.last['transfer_request_ids'], [
        video(1).requestId,
        video(2).requestId,
      ]);
      await tester.pumpWidget(const SizedBox());
    },
  );

  for (final reason in [
    'conflict',
    'lost',
    'old',
    'nonempty',
    'version',
    'readback',
    'denied',
    'revoked',
    'disconnect',
  ]) {
    test(
      'fresh home stays unconfirmed after $reason and never sends or retries',
      () async {
        var active = conversation;
        var online = true;
        var attempts = 0;
        var authorized = true;
        final held = Completer<void>();
        final store = host(
          (request) async {
            expectSync(request.url.path, '/api/companion/command-context');
            expectSync(body(request)['new_home_from'], isNotNull);
            attempts++;
            await held.future;
            if (reason == 'conflict') {
              return http.Response(
                jsonEncode({
                  'detail': {'error': AppFailure.commandConflict},
                }),
                409,
              );
            }
            if (reason == 'denied') return http.Response('', 403);
            if (reason == 'old') {
              return json({...emptyHome, 'conversation_id': conversation});
            }
            if (reason != 'readback') active = newId;
            if (reason == 'lost') throw http.ClientException('lost');
            if (reason == 'version') {
              return json({...emptyHome, 'expected_reference_version': 1});
            }
            return json(emptyHome);
          },
          currentConversation: () => active,
          online: () => online,
          sessionStatus: () => authorized ? 200 : 403,
          history: (_) => active == conversation || reason == 'nonempty'
              ? [turn('原要求', '原回复')]
              : [],
        );
        addTearDown(store.dispose);
        final commands = CommandController(store)..watch(true);
        addTearDown(commands.dispose);
        await pumpEventQueue();
        commands.edit('继续剪辑');
        expect(commands.attachVideos([video(1)]), isTrue);
        final origin = commands.homeOrigin!;
        final pending = commands.openHome(origin);
        await pumpEventQueue();
        expect(commands.canOpenHome(origin), isFalse);
        await commands.openHome(origin);
        await commands.send();
        if (reason == 'disconnect' || reason == 'revoked') {
          online = reason != 'disconnect';
          authorized = reason != 'revoked';
          await store.refresh();
          online = authorized = true;
          await store.refresh();
        }
        held.complete();
        await pending;
        expect(commands.targetChanged, isTrue);
        expect(commands.canOpenHome(origin), isFalse);
        expect(commands.canSend, isFalse);
        expect(commands.draft.message, '继续剪辑');
        expect(commands.draft.videos.single.requestId, video(1).requestId);
        expect(commands.draft.conversationId, conversation);
        if (reason == 'denied' || reason == 'revoked') {
          expect(commands.turns, isEmpty);
        }
        if (reason == 'conflict') {
          expect(commands.targetNotice, contains('先在电脑处理'));
        }
        await commands.sync();
        await commands.send();
        await commands.openHome(origin);
        expect(attempts, 1);
        commands.select(null);
        await pumpEventQueue();
        expect(commands.targetChanged, isFalse);
        expect(commands.canSend, isTrue);
        expect(commands.draft.message, '继续剪辑');
        expect(attempts, 1);
      },
    );
  }

  test(
    'fresh home refuses running or advanced histories and work targets',
    () async {
      final history = [turn('剪辑原片', '已收到')];
      final store = host(
        (_) => fail('read only'),
        history: (id) => id == null ? history : [],
      );
      addTearDown(store.dispose);
      final commands = CommandController(store)..watch(true);
      addTearDown(commands.dispose);
      await pumpEventQueue();
      final origin = commands.homeOrigin!;
      history.add(turn('追加', null, id: latestTurn));
      await commands.sync();
      expect(commands.canOpenHome(commands.homeOrigin!), isFalse);
      history.last = turn('追加', '收到', id: latestTurn);
      await commands.sync();
      expect(commands.canOpenHome(origin), isFalse);
      expect(commands.canOpenHome(commands.homeOrigin!), isTrue);
      await commands.openHome(origin);
      commands.select('task-a');
      await pumpEventQueue();
      expect(commands.canOpenHome(origin), isFalse);
      expect(commands.homeOrigin, isNull);
    },
  );

  test(
    'explicit send after a fresh home cannot fall back to the old conversation',
    () async {
      var active = conversation;
      final posts = <String>[];
      final store = host(
        (request) async {
          posts.add(request.url.path);
          if (body(request).containsKey('new_home_from')) {
            active = newId;
            return json(emptyHome);
          }
          return json(contextData);
        },
        currentConversation: () => active,
        history: (_) => active == conversation ? [turn('旧指令', '旧回复')] : [],
      );
      addTearDown(store.dispose);
      final commands = CommandController(store)..watch(true);
      addTearDown(commands.dispose);
      await pumpEventQueue();
      commands.edit('剪个新片');
      await commands.openHome(commands.homeOrigin!);
      expect(commands.canSend, isTrue);
      active = conversation;
      await commands.send();
      expect(posts, List.filled(2, '/api/companion/command-context'));
      expect(commands.targetChanged, isTrue);
      expect(commands.draft.conversationId, newId);
      expect(commands.draft.message, '剪个新片');
      expect(commands.turns, isEmpty);
    },
  );

  test('desktop changed conversation between history and submission', () async {
    final store = host((request) async {
      expect(request.url.path, '/api/companion/command-context');
      return json({...contextData, 'conversation_id': turnId});
    });
    addTearDown(store.dispose);
    final commands = CommandController(store)..watch(true);
    addTearDown(commands.dispose);
    await pumpEventQueue();
    commands.edit('开始剪辑视频');
    await commands.send();
    expect(commands.targetChanged, isTrue);
    expect(commands.canSend, isFalse);
    expect(commands.draft.message, '开始剪辑视频');
  });

  for (final phase in ['command-context', 'commands']) {
    testWidgets(
      'desktop conflict at $phase keeps the work and unsent input without automatic retries',
      (tester) async {
        const words = '  把第一个镜头切成两段  ';
        final posts = <String>[];
        final store = host((request) async {
          expectSync(request.method, 'POST');
          expectSync(body(request)['task_id'], 'task-a');
          posts.add(request.url.path);
          if (request.url.path == '/api/companion/$phase') {
            return http.Response.bytes(
              utf8.encode(
                jsonEncode({
                  'detail': {
                    'error': 'companion_command_conflict',
                    'message': '电脑上的草稿、选中引用、对话或作品状态已变化。请先在电脑处理，再在手机重新确认。',
                  },
                }),
              ),
              409,
            );
          }
          return json({...contextData, 'task_id': 'task-a'});
        });
        addTearDown(store.dispose);
        final commands = CommandController(store);
        addTearDown(commands.dispose);
        await tester.pumpWidget(
          MaterialApp(
            home: ConversationPage(commands: commands, onConnect: () {}),
          ),
        );
        await tester.pumpAndSettle();
        await tester.tap(find.text('新创作'));
        await tester.pumpAndSettle();
        await tester.tap(find.text('河畔日记'));
        await tester.pumpAndSettle();
        await tester.enterText(find.byType(TextField), words);
        await tester.pump();
        await tester.tap(find.byTooltip('发送'));
        await tester.pumpAndSettle();
        await tester.pump(const Duration(seconds: 5));
        await tester.pumpAndSettle();
        expect(find.textContaining('先在电脑处理'), findsOneWidget);
        expect(
          tester.widget<TextField>(find.byType(TextField)).controller!.text,
          words,
        );
        expect(commands.canSend, isTrue);
        final saved = await CommandDraftRepository().read(
          commandScope(sessionFixture()),
        );
        expect(saved.message, words);
        expect(saved.taskId, 'task-a');
        expect(saved.requestId, isNull);
        expect(posts, [
          '/api/companion/command-context',
          if (phase == 'commands') '/api/companion/commands',
        ]);
        await tester.pumpWidget(const SizedBox());
      },
    );
  }

  test(
    'unidentified 409 after submission keeps the original ID and only permits reconciliation',
    () async {
      final writes = <String>[];
      final reads = <String>[];
      final store = host((request) async {
        if (request.url.path.endsWith('command-context')) {
          return json(contextData);
        }
        if (request.method == 'POST') {
          writes.add(body(request)['client_request_id'] as String);
          return http.Response('', 409);
        }
        reads.add(request.url.path);
        return http.Response('', 404);
      });
      addTearDown(store.dispose);
      final commands = CommandController(store)..watch(true);
      addTearDown(commands.dispose);
      await pumpEventQueue();
      commands.edit('修改开头');
      await commands.send();
      await commands.sync();
      await commands.send();
      expect(writes, hasLength(1));
      expect(reads, ['/api/companion/commands/$conversation/${writes.single}']);
      final saved = await CommandDraftRepository().read(
        commandScope(sessionFixture()),
      );
      expect(saved.requestId, writes.single);
      expect(commands.canSend, isFalse);
    },
  );

  test(
    'disconnected during context preparation cannot send or expose the previous draft',
    () async {
      final start = Completer<void>();
      final response = Completer<http.Response>();
      final store = host((request) async {
        expect(request.url.path, '/api/companion/command-context');
        start.complete();
        return response.future;
      });
      addTearDown(store.dispose);
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      commands.watch(true);
      await pumpEventQueue();
      commands.edit('使用河边的素材');
      final sending = commands.send();
      await start.future;
      await store.disconnect();
      response.complete(json(contextData));
      await sending;
      expect(commands.draft.message, isEmpty);
      expect(commands.ready, isFalse);
      final repository = CommandDraftRepository();
      final scope = commandScope(sessionFixture());
      expect((await repository.read(scope)).message, '使用河边的素材');
      expect(
        (await repository.read(
          scope.replaceFirst('workspace-a', 'workspace-b'),
        )).message,
        isEmpty,
      );
    },
  );

  test(
    'wrong work context and failed pre-send storage both prevent submission',
    () async {
      var contextCalls = 0;
      final store = host((request) async {
        expect(request.url.path, '/api/companion/command-context');
        return json({
          ...contextData,
          'task_id': ++contextCalls == 1 ? 'other' : 'task-a',
        });
      });
      addTearDown(store.dispose);
      final commands = CommandController(store, repository: _FailPendingSave());
      addTearDown(commands.dispose);
      commands.watch(true);
      await pumpEventQueue();
      commands.select('task-a');
      await pumpEventQueue();
      commands.edit('改成竖版');
      await commands.send();
      expect(commands.error, contains('核对目标'));
      await commands.send();
      expect(commands.error, contains('存储'));
      expect(commands.draft.requestId, isNull);
      expect(commands.draft.message, '改成竖版');
    },
  );
}

class _FailPendingSave extends CommandDraftRepository {
  @override
  Future<void> save(String scope, CommandDraft draft) async {
    if (draft.requestId != null) throw Exception('storage unavailable');
    return super.save(scope, draft);
  }
}

class _DelayedEditSave extends CommandDraftRepository {
  static const message = '保留这条未发送的草稿';
  final started = Completer<void>(), result = Completer<void>();

  @override
  Future<void> save(String scope, CommandDraft draft) {
    if (draft.taskId == 'task-a' &&
        !started.isCompleted &&
        (draft.message == message || draft.followUp == message)) {
      started.complete();
      return result.future;
    }
    return super.save(scope, draft);
  }
}

class _DelayedReceiptSave extends CommandDraftRepository {
  final started = Completer<void>(), result = Completer<void>();

  @override
  Future<void> save(String scope, CommandDraft draft) {
    if (!started.isCompleted && draft.requestId == null) {
      started.complete();
      return result.future;
    }
    return super.save(scope, draft);
  }
}
