import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:yaohe_mobile/ui/material_review_sheet.dart';
import 'package:yaohe_mobile/ui/transfer_status_list.dart';
import 'package:yaohe_mobile/ui/companion_app.dart';
import 'package:yaohe_mobile/data/command_draft.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:yaohe_mobile/data/command_controller.dart';
import 'package:yaohe_mobile/data/host_api.dart';
import 'package:yaohe_mobile/data/local_media_draft.dart';
import 'package:yaohe_mobile/data/mobile_store.dart';
import 'package:yaohe_mobile/data/mobile_transfer.dart';
import 'package:yaohe_mobile/data/transfer_controller.dart';
import 'fixtures.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  for (final hostState in ['cancelled', 'declared', 'received']) {
    testWidgets(
      'a cold-open check never sends after cancellation with $hostState on the computer',
      (tester) async {
        FlutterSecureStorage.setMockInitialValues({});
        final session = sessionFixture();
        final draft = TransferDraft(
          binding: session.samplingBinding,
          requestId: '9f7bad7c-2800-4c66-8362-729dbfa0afa1',
          path: '/unused-test-video.mp4',
          filename: '测试视频.mp4',
          mimeType: 'video/mp4',
          byteLength: 1,
          sha256: sha256.convert([1]).toString(),
          description: '',
        );
        await TransferDraftRepository().save(draft.binding, [draft]);
        var state = hostState == 'cancelled' ? 'declared' : hostState;
        final requests = <(String, String)>[];
        final api = HostApi(
          client: MockClient((request) async {
            final path = request.url.path;
            if (path == '/api/companion/session') {
              return http.Response(jsonEncode(identityFixture()), 200);
            }
            expect(
              path,
              startsWith('/api/mobile-transfers/${draft.requestId}'),
            );
            requests.add((request.method, path.split('/').last));
            if (request.method == 'POST' && path.endsWith('/cancel')) {
              state = hostState;
              throw http.ClientException(
                'synthetic cancellation response lost',
              );
            }
            return http.Response(
              jsonEncode({
                ...draft.declaration,
                'request_id': draft.requestId,
                'member_id': draft.binding.memberId,
                'workspace_id': draft.binding.workspaceId,
                'state': state,
                'received_bytes': state == 'received' ? 1 : 0,
                'restart_from_zero': state == 'declared',
              }),
              200,
              headers: {'content-type': 'application/json; charset=utf-8'},
            );
          }),
        );
        final store = MobileStore(api: api)
          ..session = session
          ..connected = true;
        addTearDown(store.dispose);
        Future<void> show(TransferController controller) async {
          await tester.pumpWidget(
            MaterialApp(
              home: Scaffold(
                body: ListenableBuilder(
                  listenable: controller,
                  builder: (_, _) => TransferStatusList(controller: controller),
                ),
              ),
            ),
          );
          await tester.pumpAndSettle();
        }

        final first = TransferController(store);
        await show(first);
        await tester.tap(find.text('取消发送'));
        await tester.pumpAndSettle();
        expect(requests, [('GET', draft.requestId), ('POST', 'cancel')]);
        expect(find.text('取消结果待确认'), findsOneWidget);
        await tester.pumpWidget(const SizedBox());
        first.dispose();

        final reopened = TransferController(store);
        addTearDown(reopened.dispose);
        requests.clear();
        await show(reopened);
        expect(find.text('取消结果待确认'), findsOneWidget);
        expect(find.text('查询结果并继续发送'), findsNothing);
        expect(requests, isEmpty);
        await tester.tap(find.text('查询取消结果'));
        await tester.pumpAndSettle();

        expect(
          find.text(hostState == 'cancelled' ? '已取消接收' : '取消结果待确认'),
          findsOneWidget,
        );
        expect(find.text('查询结果并继续发送'), findsNothing);
        await reopened.resumeAll();
        expect(requests, [('GET', draft.requestId)]);
      },
    );
  }

  for (final declarationDispatched in [false, true]) {
    testWidgets(
      'stopping around the first declaration preserves only genuine uncertainty ($declarationDispatched)',
      (tester) async {
        FlutterSecureStorage.setMockInitialValues({});
        final directory = Directory.systemTemp.createTempSync('stop-first-');
        addTearDown(() => directory.deleteSync(recursive: true));
        final file = File('${directory.path}/sample.mp4')
          ..writeAsBytesSync([1]);
        final video = DraftVideo(name: 'sample.mp4', path: file.path, size: 1);
        final releaseFirst = Completer<void>();
        var initialLookup = true, allowNewSend = false;
        final requests = <(String, String, String)>[];
        final declared = <String, Map<String, dynamic>>{};
        final session = sessionFixture();
        final store =
            MobileStore(
                api: HostApi(
                  client: MockClient((request) async {
                    if (request.url.path == '/api/companion/session') {
                      return http.Response(jsonEncode(identityFixture()), 200);
                    }
                    final path = request.url.pathSegments;
                    final id = path[2],
                        action = path.length == 3 ? '' : path.last;
                    requests.add((request.method, id, action));
                    if (!allowNewSend) {
                      if (!declarationDispatched && initialLookup ||
                          request.method == 'PUT') {
                        initialLookup = false;
                        await releaseFirst.future;
                      }
                      return http.Response(
                        '',
                        request.method == 'PUT' ? 503 : 404,
                      );
                    }
                    if (request.method == 'GET' && !declared.containsKey(id)) {
                      return http.Response('', 404);
                    }
                    if (request.method == 'PUT' && action.isEmpty) {
                      declared[id] =
                          jsonDecode(request.body) as Map<String, dynamic>;
                    }
                    return http.Response(
                      jsonEncode({
                        ...declared[id]!,
                        'request_id': id,
                        'member_id': session.memberId,
                        'workspace_id': session.workspaceId,
                        'state': action == 'complete'
                            ? 'completed'
                            : action == 'content'
                            ? 'received'
                            : 'declared',
                        'received_bytes': action.isEmpty ? 0 : 1,
                        'restart_from_zero': action.isEmpty,
                        'asset_id': action == 'complete' ? 'ready-asset' : null,
                      }),
                      200,
                    );
                  }),
                ),
              )
              ..session = session
              ..connected = true;
        addTearDown(store.dispose);

        Future<void> show(TransferController controller) async {
          await tester.pumpWidget(
            MaterialApp(
              home: Scaffold(
                body: ListenableBuilder(
                  listenable: controller,
                  builder: (_, _) => TransferStatusList(controller: controller),
                ),
              ),
            ),
          );
          await tester.pumpAndSettle();
        }

        Future<void> waitFor(bool Function() condition) async {
          for (var i = 0; i < 100 && !condition(); i++) {
            await tester.runAsync(
              () => Future<void>.delayed(const Duration(milliseconds: 4)),
            );
            await tester.pump();
          }
          expect(condition(), isTrue);
        }

        final controller = TransferController(store);
        await show(controller);
        final send = controller.prepareAndSend([video], '');
        final waitingMethod = declarationDispatched ? 'PUT' : 'GET';
        await waitFor(() => requests.any((entry) => entry.$1 == waitingMethod));
        final original = controller.drafts.single.requestId;
        await tester.tap(find.text('停止传输'));
        await tester.pump();
        releaseFirst.complete();
        await send;
        await tester.pumpAndSettle();
        expect(
          requests.where((entry) => entry.$1 != 'GET'),
          declarationDispatched ? [('PUT', original, '')] : isEmpty,
        );

        await tester.pumpWidget(const SizedBox());
        controller.dispose();
        final reopened = TransferController(store);
        addTearDown(reopened.dispose);
        requests.clear();
        await show(reopened);
        if (declarationDispatched) {
          await tester.tap(find.text('查询取消结果'));
          await tester.pumpAndSettle();
          expect(find.text('取消结果待确认'), findsOneWidget);
          expect(requests, [('GET', original, '')]);
          final selectSame = reopened.prepareAndSend([video], '');
          await waitFor(() => !reopened.busy);
          await selectSame;
          expect(reopened.drafts.single.requestId, original);
          expect(requests, [('GET', original, '')]);
        } else {
          expect(find.text('已取消发送'), findsOneWidget);
          expect(find.text('查询取消结果'), findsNothing);
          await reopened.resumeAll();
          expect(requests, isEmpty);
          allowNewSend = true;
          final sendAgain = reopened.prepareAndSend([video], '');
          await waitFor(() => !reopened.busy);
          await sendAgain;
          final replacement = reopened.drafts.last;
          expect(replacement.requestId, isNot(original));
          expect(replacement.receipt?.state, 'completed');
          expect(requests.map((entry) => entry.$2).toSet(), {
            replacement.requestId,
          });
        }
      },
    );
  }

  testWidgets(
    'new batch skips interrupted history; chat opens only after both files are confirmed',
    (tester) async {
      FlutterSecureStorage.setMockInitialValues({});
      final directory = Directory.systemTemp.createTempSync('batch-');
      addTearDown(() => directory.deleteSync(recursive: true));
      DraftVideo video(String name, int byte) {
        final file = File('${directory.path}/$byte.mp4')
          ..writeAsBytesSync([byte]);
        return DraftVideo(name: name, path: file.path, size: 1);
      }

      final old = [video('video.mp4', 1)];
      final selected = [video('video.mp4', 2), video('video.mp4', 3)];
      final observed = <String>[];
      final declared = <String, Map<String, dynamic>>{};
      final complete = <String>{};
      var interrupted = true, duplicateAsset = false;
      final api = HostApi(
        client: MockClient((request) async {
          if (request.url.path.endsWith('/companion/session')) {
            return http.Response(jsonEncode(identityFixture()), 200);
          }
          if (request.url.path == '/api/creation-tasks') {
            return http.Response('{"items":[]}', 200);
          }
          if (request.url.path == '/api/companion/conversation') {
            return http.Response(
              '{"conversation_id":null,"task_id":null,"turns":[]}',
              200,
            );
          }
          final parts = request.url.pathSegments;
          final id = parts[2];
          observed.add(id);
          if (request.method == 'GET' && !declared.containsKey(id)) {
            return http.Response('', 404);
          }
          if (request.method == 'PUT' && parts.length == 3) {
            declared[id] = jsonDecode(request.body) as Map<String, dynamic>;
          }
          if (parts.last == 'content' && interrupted && declared.length != 2) {
            return http.Response(
              jsonEncode({
                'detail': {
                  'code': 'unavailable',
                  'message': 'HTTP 503 /private/path token=SECRET',
                  'retryable': true,
                },
              }),
              503,
            );
          }
          if (parts.last == 'complete') complete.add(id);
          final state = complete.contains(id)
              ? 'completed'
              : parts.last == 'content'
              ? 'received'
              : 'declared';
          return http.Response(
            jsonEncode({
              ...declared[id]!,
              'request_id': id,
              'workspace_id': 'workspace-a',
              'member_id': 'member-a',
              'state': state,
              'received_bytes': state == 'declared' ? 0 : 1,
              'restart_from_zero': state == 'declared',
              'asset_id': state == 'completed'
                  ? (duplicateAsset ? 'same-asset' : 'asset-$id')
                  : null,
            }),
            200,
          );
        }),
      );
      final store = MobileStore(api: api)
        ..session = sessionFixture()
        ..connected = true;
      final commands = CommandController(store);
      addTearDown(commands.dispose);
      final controller = TransferController(store);
      addTearDown(store.dispose);
      addTearDown(controller.dispose);
      final notes = TextEditingController();
      addTearDown(notes.dispose);
      await tester.pump();
      Future<void> finishIO(Future<void> operation) async {
        for (var i = 0; i < 300 && controller.busy; i++) {
          await tester.runAsync(
            () => Future<void>.delayed(const Duration(milliseconds: 3)),
          );
          await tester.pump();
        }
        expect(controller.busy, isFalse);
        await operation;
        await tester.pumpAndSettle();
      }

      Future<void> send(List<DraftVideo> files) =>
          finishIO(controller.prepareAndSend(files, ''));

      await send(old);
      expect(controller.error, isNotNull);
      final oldId = controller.drafts.single.requestId;
      observed.clear();
      var opened = 0;
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: ListenableBuilder(
              listenable: controller,
              builder: (_, _) => MaterialReviewSheet(
                commands: commands,
                files: selected,
                notes: notes,
                transfers: controller,
                onNotesChanged: (_) {},
                hasConnection: true,
                onCommand: () => opened++,
              ),
            ),
          ),
        ),
      );
      await send(selected);
      expect(find.text('已入库 1 / 2 段'), findsOneWidget);
      expect(find.textContaining('SECRET'), findsNothing);
      expect(find.text('用这 2 段开始剪辑'), findsNothing);
      expect(controller.batchFor(selected, ''), hasLength(2));
      expect(controller.batchFor(old, ''), isEmpty);
      interrupted = false;
      duplicateAsset = true;
      await finishIO(controller.resumeBatch());
      expect(find.textContaining('同一份素材'), findsOneWidget);
      expect(find.text('用这 2 段开始剪辑'), findsNothing);
      duplicateAsset = false;
      await finishIO(controller.resumeBatch());
      await tester.pumpAndSettle();
      expect(find.text('2 段视频已传到电脑'), findsOneWidget);
      expect(find.text('发送给电脑'), findsNothing);
      expect(find.text('查询结果并继续发送'), findsNothing);
      expect(observed, isNot(contains(oldId)));
      expect(complete, hasLength(2));
      expect(controller.drafts.first.requestId, oldId);
      expect(controller.drafts.first.receipt?.state, 'declared');
      final before = observed.length;
      await tester.tap(find.text('用这 2 段开始剪辑'));
      expect(opened, 1);
      expect(commands.draft.message, isEmpty);
      expect(commands.draft.videos.map((v) => v.requestId), complete.toList());
      expect(observed, hasLength(before));
      await finishIO(controller.resumeAll());
      expect(complete, contains(oldId));
      expect(complete, hasLength(3));
      await tester.pumpWidget(const SizedBox());
      final reversed = selected.reversed.toList();
      for (final video in commands.draft.videos) {
        commands.removeVideo(video);
      }
      await LocalMediaDraftRepository().write(LocalMediaDraft(files: reversed));
      await tester.pumpAndSettle();
      final calls = observed.length;
      tester.platformDispatcher.accessibilityFeaturesTestValue =
          FakeAccessibilityFeatures(disableAnimations: true);
      addTearDown(
        tester.platformDispatcher.clearAccessibilityFeaturesTestValue,
      );
      // App startup creates the native recorder even when only reviewing video.
      const recorder = MethodChannel('com.llfbandit.record/messages');
      tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(recorder, (
        call,
      ) async {
        expect(call.method, isIn(['create', 'dispose']));
        return null;
      });
      store.ready = true;
      await tester.pumpWidget(CompanionApp(store: store));
      Future<void> waitFor(Finder finder) async {
        for (var i = 0; i < 300 && finder.evaluate().isEmpty; i++) {
          await tester.runAsync(
            () => Future<void>.delayed(const Duration(milliseconds: 3)),
          );
          await tester.pump(const Duration(milliseconds: 16));
        }
        await tester.pumpAndSettle();
        expect(finder, findsOneWidget);
      }

      final review = find.text('确认 2 段素材与说明');
      await waitFor(review);
      await tester.tap(review);
      final use = find.text('用这 2 段开始剪辑');
      await waitFor(use);
      await tester.tap(use);
      await tester.pumpAndSettle();
      expect(find.text('新创作'), findsOneWidget);
      expect(find.text('1 · video.mp4'), findsOneWidget);
      expect(find.text('2 · video.mp4'), findsOneWidget);
      await tester.tap(find.byTooltip('发送'));
      await tester.pumpAndSettle();
      final saved = await CommandDraftRepository().read(
        commandScope(sessionFixture()),
      );
      expect(
        saved.videos.map((v) => v.requestId),
        complete.take(2).toList().reversed,
      );
      expect(observed, hasLength(calls));
      await tester.pumpWidget(const SizedBox());
    },
  );

  for (final lostAt in ['content', 'complete']) {
    test(
      'lost $lostAt reply queries the same request after restart and never repeats committed bytes',
      () async {
        FlutterSecureStorage.setMockInitialValues({});
        final directory = await Directory.systemTemp.createTemp(
          'yaohe-transfer-test-',
        );
        addTearDown(() => directory.delete(recursive: true));
        final file = await File(
          '${directory.path}/sample.mp4',
        ).writeAsBytes(List.generate(1024, (i) => i % 256));
        Map<String, dynamic>? declared;
        String? requestId;
        var state = 'declared', contentPuts = 0, completions = 0;
        final seenIds = <String>[];
        http.Client client() => MockClient((request) async {
          if (request.url.path.endsWith('/companion/session')) {
            return http.Response(jsonEncode(identityFixture()), 200);
          }
          final parts = request.url.pathSegments;
          final id = parts[2];
          seenIds.add(id);
          expect(request.headers['Authorization'], 'Bearer token');
          expect(request.headers['X-Workspace-Id'], 'workspace-a');
          if (request.method == 'GET' && declared == null) {
            return http.Response('', 404);
          }
          if (request.method == 'PUT' && parts.length == 3) {
            declared = jsonDecode(request.body) as Map<String, dynamic>;
            requestId = id;
          }
          if (parts.last == 'content') {
            contentPuts++;
            expect(
              sha256.convert(request.bodyBytes).toString(),
              declared!['sha256'],
            );
            state = 'received';
            if (lostAt == 'content' && contentPuts == 1) {
              return http.Response('', 503);
            }
          }
          if (parts.last == 'complete') {
            completions++;
            state = 'completed';
            if (lostAt == 'complete' && completions == 1) {
              return http.Response('', 503);
            }
          }
          return http.Response(
            jsonEncode({
              ...declared!,
              'request_id': requestId,
              'workspace_id': 'workspace-a',
              'member_id': 'member-a',
              'state': state,
              'received_bytes': ['received', 'completed'].contains(state)
                  ? 1024
                  : 0,
              'restart_from_zero': !['received', 'completed'].contains(state),
              'asset_id': state == 'completed' ? 'asset-1' : null,
              'asset_ref': null,
              'error': null,
            }),
            200,
            headers: {'content-type': 'application/json; charset=utf-8'},
          );
        });
        final firstStore = MobileStore(api: HostApi(client: client()))
          ..session = sessionFixture();
        final first = TransferController(firstStore);
        await Future<void>.delayed(Duration.zero);
        await first.prepareAndSend([
          DraftVideo(name: 'sample.mp4', size: 1024, path: file.path),
        ], '真实说明');
        expect(first.error, isNotNull);
        expect(contentPuts, 1);
        expect(requestId, isNotNull);
        first.dispose();
        firstStore.dispose();
        final nextStore = MobileStore(api: HostApi(client: client()))
          ..session = sessionFixture();
        final reopened = TransferController(nextStore);
        await Future<void>.delayed(Duration.zero);
        expect(reopened.drafts.single.requestId, requestId);
        await reopened.resumeAll();
        expect(reopened.error, isNull);
        expect(reopened.drafts.single.receipt!.state, 'completed');
        expect(contentPuts, 1);
        expect(completions, 1);
        expect(seenIds.toSet(), {requestId});
        expect(await file.exists(), true);
        reopened.dispose();
        final cold = TransferController(nextStore);
        await Future<void>.delayed(Duration.zero);
        final calls = seenIds.length;
        final files = [
          DraftVideo(name: 'sample.mp4', size: 1024, path: file.path),
        ];
        expect(cold.batchFor(files, '真实说明'), isEmpty);
        await cold.verifyCompletedSelection(files, '真实说明');
        expect(cold.batchFor(files, '真实说明'), isEmpty, reason: 'offline');
        nextStore.connected = true;
        await cold.verifyCompletedSelection(files, '修改说明');
        expect(cold.batchFor(files, '修改说明'), isEmpty);
        await cold.verifyCompletedSelection(files, '真实说明');
        expect(cold.batchFor(files, '真实说明').single.requestId, requestId);
        await file.writeAsBytes(List.filled(1024, 42));
        await cold.verifyCompletedSelection(files, '真实说明');
        expect(
          cold.batchFor(files, '真实说明'),
          isEmpty,
          reason: 'same size but different contents',
        );
        expect(cold.drafts.single.receipt!.state, 'completed');
        expect(seenIds, hasLength(calls));
        cold.dispose();
        nextStore.dispose();
      },
    );
  }
}
