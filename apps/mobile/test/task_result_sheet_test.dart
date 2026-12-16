import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:video_player/video_player.dart';
import 'package:yaohe_mobile/data/host_api.dart';
import 'package:yaohe_mobile/data/mobile_store.dart';
import 'package:yaohe_mobile/ui/task_result_sheet.dart';

import 'fixtures.dart';

class _Player extends VideoPlayerController {
  _Player(this.file) : super.file(file);
  final File file;
  bool released = false;

  @override
  Future<void> initialize() async {
    value = value.copyWith(isInitialized: true, size: const Size(320, 180));
  }

  @override
  Future<void> play() async => value = value.copyWith(isPlaying: true);

  @override
  Future<void> pause() async => value = value.copyWith(isPlaying: false);

  @override
  Future<void> dispose() async {
    released = true;
    await super.dispose();
  }
}

void main() {
  testWidgets('refresh distinguishes queued, running and unknown at 0%', (
    tester,
  ) async {
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    String? status = 'queued';
    var waiting = false;
    http.Response json(Object body) =>
        http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
    final api = HostApi(
      client: MockClient((request) async {
        expectSync(request.method, 'GET');
        switch (request.url.path) {
          case '/api/companion/session':
            return json(identityFixture());
          case '/api/creation-tasks/task-a':
            return json({
              'task': {
                'id': 'task-a',
                'name': '河畔日记',
                'workspace_id': 'workspace-a',
                'status': waiting ? 'waiting_for_user' : 'created',
                'stage': 'topic',
                'current_timeline_version_id': 'v1',
                'timeline_sequence': 1,
                'output_ready': false,
              },
            });
          case '/api/creation-tasks/task-a/execution':
            return json({
              'task_id': 'task-a',
              'job': waiting
                  ? null
                  : {
                      'id': 'job-a',
                      'status': status,
                      'progress': 0,
                      'failure_reason': 'internal_job_detail',
                    },
            });
          default:
            fail('unexpected route ${request.url.path}');
        }
      }),
    );
    final store = MobileStore(api: api)
      ..session = sessionFixture()
      ..ready = true
      ..connected = true;
    addTearDown(store.dispose);
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: TaskResultSheet(store: store, taskId: 'task-a'),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('排队中'), findsOneWidget);
    expect(find.text('进度：0%'), findsOneWidget);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    status = 'running';
    await tester.pump();
    expect(find.text('排队中'), findsOneWidget);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pumpAndSettle();
    expect(find.text('正在处理'), findsOneWidget);
    expect(find.text('进度：0%'), findsOneWidget);

    status = null;
    await tester.tap(find.text('刷新作品状态'));
    await tester.pumpAndSettle();
    expect(find.text('进度暂时无法确认'), findsOneWidget);
    expect(find.text('请刷新查看最新制作状态。'), findsOneWidget);

    status = 'failed';
    await tester.tap(find.text('刷新作品状态'));
    await tester.pumpAndSettle();
    expect(find.text('处理失败'), findsOneWidget);
    expect(find.textContaining('请在电脑打开作品'), findsOneWidget);
    expect(find.textContaining('job-a'), findsNothing);
    expect(find.textContaining('internal_job_detail'), findsNothing);
    expect(find.textContaining('任务 task-a'), findsNothing);
    expect(find.textContaining('Trace'), findsNothing);

    waiting = true;
    await tester.tap(find.text('刷新作品状态'));
    await tester.pumpAndSettle();
    expect(find.text('请在电脑打开作品，确认下一步。'), findsOneWidget);
    expect(find.text('进度暂时无法确认'), findsNothing);
    expect(find.text('下载并播放'), findsNothing);
  });

  testWidgets('slow problem details leave progress and refresh usable', (
    tester,
  ) async {
    const turn = '98dafadf-1c88-4009-a4c9-c09ed2bf57d3';
    final pending = Completer<http.Response>();
    var details = pending.future;
    var diagnosticReads = 0;
    var status = 'queued';
    var member = 'member-a';
    http.Response json(Object value) =>
        http.Response.bytes(utf8.encode(jsonEncode(value)), 200);
    final api = HostApi(
      client: MockClient((request) async {
        expectSync(request.method, 'GET');
        switch (request.url.path) {
          case '/api/companion/session':
            return json(identityFixture(member: member));
          case '/api/creation-tasks/task-a':
            return json({
              'task': {
                'id': 'task-a',
                'workspace_id': 'workspace-a',
                'name': '河畔日记',
                'status': 'created',
                'stage': 'render',
                'timeline_sequence': 1,
                'current_timeline_version_id': 'v1',
                'output_ready': false,
              },
            });
          case '/api/creation-tasks/task-a/execution':
            return json({
              'task_id': 'task-a',
              'job': {
                'id': 'job-a',
                'status': status,
                'assistant_turn_id': turn,
              },
            });
          case '/api/assistant/turns/$turn/trace':
            diagnosticReads++;
            return details;
          default:
            fail('unexpected route ${request.url.path}');
        }
      }),
    );
    final store = MobileStore(api: api)
      ..session = sessionFixture()
      ..ready = true
      ..connected = true;
    addTearDown(store.dispose);
    final page = MaterialApp(
      home: Scaffold(
        body: TaskResultSheet(store: store, taskId: 'task-a'),
      ),
    );
    await tester.pumpWidget(page);
    await tester.pump();
    expect(find.text('排队中'), findsOneWidget);
    expect(diagnosticReads, 0);

    await tester.tap(find.text('问题详情'));
    await tester.pumpAndSettle();
    expect(diagnosticReads, 1);
    expect(find.text('正在读取处理详情。'), findsOneWidget);
    final refresh = find.widgetWithText(FilledButton, '刷新作品状态');
    expect(tester.widget<FilledButton>(refresh).onPressed, isNotNull);

    await tester.tap(find.text('问题详情'));
    status = 'running';
    await tester.tap(refresh);
    await tester.pumpAndSettle();
    pending.complete(http.Response('', 403));
    await tester.pumpAndSettle();
    expect(find.text('正在处理'), findsOneWidget);
    expect(diagnosticReads, 1);
    expect(find.textContaining('处理详情暂时无法查看'), findsNothing);

    await tester.pumpWidget(const SizedBox());
    await tester.pumpWidget(page);
    await tester.pumpAndSettle();
    expect(find.text('正在处理'), findsOneWidget);
    expect(diagnosticReads, 1);

    Future<void> toggle() async {
      await tester.tap(find.text('问题详情'));
      await tester.pumpAndSettle();
    }

    details = Future.value(json({'turn_id': 'mismatched', 'event_count': 99}));
    await toggle();
    expect(find.text('处理详情暂时无法查看。'), findsOneWidget);
    expect(find.textContaining('记录 99 条'), findsNothing);
    await toggle();

    details = Future.value(http.Response('private_denial_reason', 403));
    await toggle();
    expect(find.text('处理详情暂时无法查看。'), findsOneWidget);
    expect(find.text('正在处理'), findsOneWidget);
    expect(find.textContaining('private_denial_reason'), findsNothing);
    await toggle();

    details = Future.value(
      json({
        'turn_id': turn,
        'status': 'completed',
        'event_count': 3,
        'usage_status': 'estimated',
        'failure_class': 'private_payload',
      }),
    );
    await toggle();
    expect(find.textContaining('处理记录已结束 · 记录 3 条 · 用量为估算'), findsOneWidget);
    for (final internal in [
      turn,
      'job-a',
      'completed',
      'estimated',
      'private_payload',
      'Trace',
    ]) {
      expect(find.textContaining(internal), findsNothing);
    }
    await toggle();

    member = 'member-b';
    await toggle();
    expect(diagnosticReads, 4);
    expect(find.textContaining('无法访问这部作品'), findsOneWidget);
    expect(find.textContaining('记录 3 条'), findsNothing);
    expect(find.text('正在处理'), findsNothing);
  });

  testWidgets('a late details denial cannot undo a newer download', (
    tester,
  ) async {
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    const turn = '98dafadf-1c88-4009-a4c9-c09ed2bf57d3';
    final directory = Directory.systemTemp.createTempSync(
      'result-details-test-',
    );
    addTearDown(() => directory.deleteSync(recursive: true));
    final players = <_Player>[];
    Completer<http.Response>? nextSession, nextOutput;
    var sessionReads = 0, traceReads = 0, outputReads = 0;
    var denySession = false;
    http.Response json(Object value) =>
        http.Response.bytes(utf8.encode(jsonEncode(value)), 200);
    http.Response versionOutput() => http.Response.bytes(
      utf8.encode('v1'),
      200,
      headers: {
        'content-type': 'video/mp4',
        'x-timeline-version-id': 'v1',
        'x-timeline-sequence': '1',
      },
    );
    final api = HostApi(
      client: MockClient((request) async {
        expectSync(request.method, 'GET');
        switch (request.url.path) {
          case '/api/companion/session':
            sessionReads++;
            final held = nextSession;
            nextSession = null;
            if (held != null) return held.future;
            return denySession
                ? http.Response('', 403)
                : json(identityFixture());
          case '/api/creation-tasks/task-a':
            return json({
              'task': {
                'id': 'task-a',
                'workspace_id': 'workspace-a',
                'name': '河畔日记',
                'status': 'completed',
                'stage': 'review',
                'timeline_sequence': 1,
                'current_timeline_version_id': 'v1',
                'output_ready': true,
              },
            });
          case '/api/creation-tasks/task-a/execution':
            return json({
              'task_id': 'task-a',
              'job': {
                'id': 'job-a',
                'status': 'succeeded',
                'assistant_turn_id': turn,
              },
            });
          case '/api/creation-tasks/task-a/output':
            expectSync(
              request.url.queryParameters['expected_version_id'],
              'v1',
            );
            outputReads++;
            final held = nextOutput;
            nextOutput = null;
            if (held != null) return held.future;
            return versionOutput();
          case '/api/assistant/turns/$turn/trace':
            traceReads++;
            return json({
              'turn_id': turn,
              'status': 'completed',
              'event_count': traceReads,
            });
          default:
            fail('unexpected request ${request.url.path}');
        }
      }),
    );
    final store = MobileStore(api: api)
      ..session = sessionFixture()
      ..ready = true
      ..connected = true;
    addTearDown(store.dispose);
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: TaskResultSheet(
            store: store,
            taskId: 'task-a',
            playbackDirectory: () async => directory,
            createPlayer: (file) {
              final player = _Player(file);
              players.add(player);
              return player;
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    Future<void> waitForPlayback(int count) async {
      for (var attempt = 0; attempt < 200; attempt++) {
        if (players.length == count && players.last.value.isPlaying) break;
        await tester.runAsync(
          () => Future<void>.delayed(const Duration(milliseconds: 5)),
        );
        await tester.pump(const Duration(milliseconds: 16));
      }
      await tester.pumpAndSettle();
      expect(players, hasLength(count));
      expect(players.last.value.isPlaying, isTrue);
    }

    final old = nextSession = Completer<http.Response>();
    await tester.tap(find.text('问题详情'));
    await tester.pumpAndSettle();
    expect(sessionReads, 2);
    expect(traceReads, 0);
    await tester.tap(find.text('下载并播放'));
    await waitForPlayback(1);
    old.complete(http.Response('', 403));
    await tester.pumpAndSettle();
    expect(players.single.released, isFalse);
    expect(find.text('暂停'), findsOneWidget);
    expect(find.text('作品当前第 1 版'), findsOneWidget);
    expect(traceReads, 1);

    await tester.tap(find.text('问题详情'));
    await tester.pumpAndSettle();
    final oldWhileClosing = nextSession = Completer<http.Response>();
    await tester.tap(find.text('问题详情'));
    await tester.pumpAndSettle();
    final output = nextOutput = Completer<http.Response>();
    await tester.tap(find.text('重新读取成片'));
    await tester.pump();
    expect(outputReads, 2);
    await tester.tap(find.text('问题详情'));
    await tester.pump();
    oldWhileClosing.complete(http.Response('', 403));
    output.complete(versionOutput());
    await waitForPlayback(2);
    expect(players.first.released, isTrue);
    expect(players.last.released, isFalse);
    expect(traceReads, 1);

    denySession = true;
    await tester.tap(find.text('问题详情'));
    await tester.pumpAndSettle();
    expect(find.textContaining('当前账号未获授权'), findsOneWidget);
    expect(find.byType(VideoPlayer), findsNothing);
    expect(players.last.released, isTrue);
    expect(traceReads, 1);
  });

  testWidgets(
    'fallback preview and quality progress stay separate from production and output',
    (tester) async {
      tester.view.physicalSize = const Size(320, 568);
      tester.view.devicePixelRatio = 1;
      tester.platformDispatcher.textScaleFactorTestValue = 1.5;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
      var kind = 'creation_task_media';
      var recovered = false;
      var ready = false;
      Future<void> refresh() async {
        await tester.tap(find.text('刷新作品状态'));
        await tester.pumpAndSettle();
      }

      http.Response json(Object value) =>
          http.Response.bytes(utf8.encode(jsonEncode(value)), 200);
      final api = HostApi(
        client: MockClient((request) async {
          expectSync(request.method, 'GET');
          switch (request.url.path) {
            case '/api/companion/session':
              return json(identityFixture());
            case '/api/creation-tasks/task-a':
              return json({
                'task': {
                  'id': 'task-a',
                  'name': '河畔日记 · 很长很长的名称 · 城市风光慢镜头延时摄影作品最终版',
                  'workspace_id': 'workspace-a',
                  'status': ready ? 'completed' : 'created',
                  'stage': 'review',
                  'current_timeline_version_id': ready ? 'v2' : 'v1',
                  'timeline_sequence': ready ? 2 : 1,
                  'output_ready': ready,
                },
              });
            case '/api/creation-tasks/task-a/execution':
              if (!recovered) return http.Response('', 503);
              return json({
                'task_id': 'task-a',
                'current_stage': 'render',
                'job': {
                  'id': 'delivery',
                  'status': 'succeeded',
                  'progress': 100,
                },
              });
            case '/api/creation-tasks/task-a/job-runs':
              expectSync(recovered, isFalse);
              return json({
                'task_id': 'task-a',
                'current': {
                  'id': 'work-$kind',
                  'kind': kind,
                  'status': 'succeeded',
                  'progress': 100,
                  'assistant_turn_id': null,
                },
              });
            default:
              fail('unexpected route ${request.url.path}');
          }
        }),
      );
      final store = MobileStore(api: api)
        ..session = sessionFixture()
        ..ready = true
        ..connected = true;
      addTearDown(store.dispose);
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: TaskResultSheet(store: store, taskId: 'task-a'),
          ),
        ),
      );
      await tester.pumpAndSettle();
      void checkActivity(String name) {
        expect(find.text('$name已完成'), findsOneWidget);
        expect(find.text('进度：100%'), findsOneWidget);
        expect(find.text('制作状态未确认'), findsOneWidget);
        expect(find.textContaining('这一步已完成'), findsNothing);
        expect(find.textContaining('阶段：$kind'), findsNothing);
      }

      checkActivity('媒体预览与处理');
      expect(find.text('当前版本尚无可播放成片'), findsOneWidget);

      ready = true;
      kind = 'quality_check';
      await refresh();
      expect(find.text('当前作品有可播放成片'), findsOneWidget);
      expect(find.textContaining('Trace'), findsNothing);
      expect(find.textContaining('作业 '), findsNothing);
      expect(find.textContaining('进度：100%'), findsNothing);
      expect(find.text('下载并播放').hitTestable(), findsOneWidget);
      await tester.ensureVisible(find.text('问题详情'));
      await tester.tap(find.text('问题详情'));
      await tester.pumpAndSettle();
      checkActivity('质检');
      expect(find.text('没有可核实的相关处理记录。'), findsOneWidget);
      expect(find.textContaining('Trace'), findsNothing);
      expect(
        tester
            .widget<FilledButton>(find.widgetWithText(FilledButton, '下载并播放'))
            .onPressed,
        isNotNull,
      );

      kind = 'creation_task_execution';
      await refresh();
      expect(find.text('这一步已完成'), findsOneWidget);
      expect(find.textContaining('作业 …xecution'), findsNothing);
      expect(find.text('制作状态未确认'), findsNothing);

      recovered = true;
      await refresh();
      expect(find.text('这一步已完成'), findsOneWidget);
      expect(find.text('阶段：render'), findsNothing);
      expect(find.textContaining('作业 delivery'), findsNothing);
      expect(find.text('制作状态未确认'), findsNothing);
      expect(find.textContaining('质检'), findsNothing);
    },
  );

  const v1 = (sequence: 1, ready: true, reread: false, reconnect: false);
  const changes = [
    (sequence: 2, ready: false, reread: false, reconnect: false),
    (sequence: 2, ready: true, reread: false, reconnect: false),
    (sequence: 1, ready: false, reread: false, reconnect: false),
    (sequence: 2, ready: false, reread: true, reconnect: false),
    (sequence: 2, ready: false, reread: false, reconnect: true),
  ];
  const denials = [
    ('/api/companion/session', 401),
    ('/api/companion/session', 200), // Different member.
    ('/api/creation-tasks/task-a', 404),
    ('/api/creation-tasks/task-a/execution', 403),
    ('/api/creation-tasks/task-a/job-runs', 403),
    ('/api/creation-tasks/task-a/output', 403),
  ];
  for (final (scenario, denial, synced) in [
    for (final change in changes) (change, null, false),
    for (final change in changes)
      if (!change.reread && !change.reconnect) (change, null, true),
    for (final denied in denials) (v1, denied, false),
  ]) {
    testWidgets(
      denial == null
          ? 'playing V1 survives same version, ${synced ? 'sync' : 'refresh'} to $scenario retires it'
          : 'access denied at $denial stops V1 and removes playback',
      (tester) async {
        tester.binding.handleAppLifecycleStateChanged(
          AppLifecycleState.resumed,
        );
        FlutterSecureStorage.setMockInitialValues({});
        final support = Directory.systemTemp.createTempSync('result-test-');
        final unrelated = File('${support.path}/result-other.mp4')
          ..writeAsStringSync('unrelated');
        final players = <_Player>[];
        addTearDown(() => support.deleteSync(recursive: true));

        var snapshot = v1;
        var deny = false;
        final deniedReads = <String>[];
        final old = Completer<void>(), fresh = Completer<void>();
        var delayOld = false, online = true, oldStarted = false;
        Completer<void>? delayedList;
        http.Response json(Object body) =>
            http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
        final api = HostApi(
          client: MockClient((request) async {
            expectSync(request.method, 'GET');
            if (!online) throw http.ClientException('offline');
            if (deny && denial != null) {
              deniedReads.add(request.url.path);
              if (denial.$1.endsWith('/job-runs') &&
                  request.url.path.endsWith('/execution')) {
                return http.Response('', 503);
              }
              if (request.url.path == denial.$1) {
                return denial.$2 == 200
                    ? json(identityFixture(member: 'member-b'))
                    : http.Response('', denial.$2);
              }
            }
            final observed = snapshot;
            final version = 'v${observed.sequence}';
            final task = {
              'id': 'task-a',
              'name': '河畔日记',
              'workspace_id': 'workspace-a',
              'status': observed.ready ? 'completed' : 'created',
              'stage': 'review',
              'current_timeline_version_id': version,
              'timeline_sequence': observed.sequence,
              'output_ready': observed.ready,
            };
            switch (request.url.path) {
              case '/api/companion/session':
                return json(identityFixture());
              case '/api/creation-tasks':
                if (delayedList != null) await delayedList.future;
                return json({
                  'items': [task],
                });
              case '/api/creation-tasks/task-a':
                if (observed.reconnect) {
                  await fresh.future;
                } else if (delayOld) {
                  oldStarted = true;
                  await old.future;
                }
                return json({'task': task});
              case '/api/creation-tasks/task-a/execution':
                return json({
                  'task_id': 'task-a',
                  'job': observed.ready
                      ? {'id': 'job-a', 'status': 'succeeded'}
                      : {'id': 'job-b', 'status': 'queued'},
                });
              case '/api/creation-tasks/task-a/output':
                if (snapshot.reread) return http.Response('', 409);
                expect(snapshot.ready, isTrue);
                expect(
                  request.url.queryParameters['expected_version_id'],
                  version,
                );
                return http.Response.bytes(
                  utf8.encode(version),
                  200,
                  headers: {
                    'content-type': 'video/mp4',
                    'x-timeline-version-id': version,
                    'x-timeline-sequence': '${snapshot.sequence}',
                  },
                );
              default:
                fail('unexpected route ${request.url.path}');
            }
          }),
        );
        final store = MobileStore(api: api)
          ..session = sessionFixture()
          ..ready = true
          ..connected = true;
        addTearDown(store.dispose);
        await tester.pumpWidget(
          MaterialApp(
            home: Scaffold(
              body: TaskResultSheet(
                store: store,
                taskId: 'task-a',
                playbackDirectory: () async => support,
                createPlayer: (file) {
                  final player = _Player(file);
                  players.add(player);
                  return player;
                },
              ),
            ),
          ),
        );
        await tester.pumpAndSettle();

        // File operations can outlive a fake-clock frame.
        Future<void> settleIO() async {
          await tester.pump();
          for (var i = 0; i < 200; i++) {
            if (find.byType(LinearProgressIndicator).evaluate().isEmpty) break;
            await tester.runAsync(
              () => Future<void>.delayed(const Duration(milliseconds: 5)),
            );
            await tester.pump(const Duration(milliseconds: 16));
          }
          expect(find.byType(LinearProgressIndicator), findsNothing);
          await tester.pumpAndSettle();
        }

        Future<void> downloadAndPlay() async {
          await tester.tap(find.text('下载并播放'));
          await settleIO();
          expect(players.last.file.readAsStringSync(), 'v${snapshot.sequence}');
          expect(players.last.value.isPlaying, isTrue);
          await tester.tap(find.text('暂停'));
          await tester.pump();
          expect(players.last.value.isPlaying, isFalse);
          await tester.tap(find.text('播放'));
          await tester.pump();
          expect(players.last.value.isPlaying, isTrue);
        }

        Future<void> refresh() async {
          await tester.tap(find.text('刷新作品状态'));
          await settleIO();
        }

        await downloadAndPlay();
        if (synced) {
          await store.refresh();
          await tester.pumpAndSettle();
        } else {
          await refresh();
        }
        expect(players.single.released, isFalse);
        expect(players.single.value.isPlaying, isTrue);
        expect(find.text('暂停'), findsOneWidget);

        if (denial != null) {
          deny = true;
          if (denial.$1.endsWith('/output')) {
            await tester.tap(find.text('重新读取成片'));
            await settleIO();
          } else {
            await refresh();
          }
          expect(deniedReads.last, denial.$1);
          expect(players.single.value.isPlaying, isFalse);
          if (denial.$2 == 403) {
            expect(find.textContaining('未获授权'), findsOneWidget);
          }
          expect(find.textContaining('作品当前第 1 版'), findsNothing);
          expect(find.textContaining('作业 job-a'), findsNothing);
        } else if (scenario.reconnect) {
          delayOld = true;
          await tester.tap(find.text('刷新作品状态'));
          await tester.pump();
          expect(oldStarted, isTrue);
          online = false;
          await store.refresh();
          await tester.pump();
          expect(store.connected, isFalse);
          expect(
            tester.getSize(find.byType(TaskResultSheet)).height,
            lessThan(300),
          );
          expect(find.text('重新连接'), findsOneWidget);
          expect(find.text('下载并播放'), findsNothing);
          expect(players.single.released, isTrue);
          snapshot = scenario;
          online = true;
          await tester.tap(find.text('重新连接'));
          await tester.pump();
          expect(find.textContaining('作品当前第 1 版'), findsNothing);
          expect(find.textContaining('作业 job-a'), findsNothing);
          expect(find.byType(VideoPlayer), findsNothing);
          expect(find.text('正在读取作品'), findsOneWidget);
          fresh.complete();
          await tester.pumpAndSettle();
          expect(find.textContaining('作业 job-b'), findsNothing);
          await tester.tap(find.text('问题详情'));
          await tester.pumpAndSettle();
          expect(find.textContaining('作业 job-b'), findsNothing);
          expect(find.text('没有可核实的相关处理记录。'), findsOneWidget);
          old.complete();
          await tester.pumpAndSettle();
          expect(find.text('作品当前第 2 版'), findsOneWidget);
          expect(find.text('排队中'), findsOneWidget);
        } else if (synced) {
          if (scenario.ready) {
            // An earlier list snapshot must not retire a newer detail read.
            snapshot = scenario;
            delayedList = Completer<void>();
            final pending = store.refresh();
            await tester.pump();
            snapshot = v1;
            await refresh();
            delayedList.complete();
            delayedList = null;
            await pending;
            await tester.pump();
            expect(store.tasks.single['current_timeline_version_id'], 'v2');
            expect(players.single.value.isPlaying, isTrue);
            expect(find.text('暂停'), findsOneWidget);
          }
          // A detail read for V1 can finish after the foreground read of V2.
          delayOld = true;
          await tester.tap(find.text('刷新作品状态'));
          await tester.pump();
          expect(oldStarted, isTrue);
          tester.binding.handleAppLifecycleStateChanged(
            AppLifecycleState.paused,
          );
          await tester.pump();
          expect(players.single.value.isPlaying, isFalse);
          snapshot = scenario;
          delayOld = false;
          tester.binding.handleAppLifecycleStateChanged(
            AppLifecycleState.resumed,
          );
          await tester.pump();
          await tester.pump();
          await settleIO();
          expect(players.single.released, isTrue);
          expect(find.byType(VideoPlayer), findsNothing);
          final currentVersion = find.text('作品当前第 ${scenario.sequence} 版');
          expect(currentVersion, findsOneWidget);
          old.complete();
          await tester.pumpAndSettle();
          expect(currentVersion, findsOneWidget);
          expect(
            find.text('下载并播放'),
            scenario.ready ? findsOneWidget : findsNothing,
          );
        } else {
          snapshot = scenario;
          if (snapshot.reread) {
            await tester.tap(find.text('重新读取成片'));
            await settleIO();
            expect(find.textContaining('作品版本已变化'), findsOneWidget);
            expect(players.single.released, isTrue);
            expect(find.byType(VideoPlayer), findsNothing);
          }
          await refresh();
        }
        expect(players.single.value.isPlaying, isFalse);
        expect(players.single.released, isTrue);
        expect(find.byType(VideoPlayer), findsNothing);
        expect(find.text('播放'), findsNothing);
        expect(find.text('暂停'), findsNothing);
        expect(find.textContaining('正在接收成片'), findsNothing);
        if (snapshot.ready && denial == null) {
          expect(find.text('当前作品有可播放成片'), findsOneWidget);
          await downloadAndPlay();
        } else {
          if (denial == null) {
            expect(find.text('当前版本尚无可播放成片'), findsOneWidget);
          }
          expect(find.text('下载并播放'), findsNothing);
        }
        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pumpAndSettle();
        expect(players.last.released, isTrue);
        // Advance widget futures between the real file operations.
        for (
          var i = 0;
          i < 100 && players.any((p) => p.file.existsSync());
          i++
        ) {
          await tester.runAsync(
            () => Future<void>.delayed(const Duration(milliseconds: 5)),
          );
          await tester.pump();
        }
        expect(players.where((p) => p.file.existsSync()), isEmpty);
        expect(unrelated.readAsStringSync(), 'unrelated');
      },
    );
  }
}
