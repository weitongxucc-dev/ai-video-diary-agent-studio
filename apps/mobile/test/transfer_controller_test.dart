import 'dart:convert';
import 'dart:io';
import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:yaohe_mobile/ui/material_review_sheet.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:yaohe_mobile/data/host_api.dart';
import 'package:yaohe_mobile/data/local_media_draft.dart';
import 'package:yaohe_mobile/data/mobile_store.dart';
import 'package:yaohe_mobile/data/transfer_controller.dart';
import 'fixtures.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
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
      var interrupted = true;
      final api = HostApi(
        client: MockClient((request) async {
          if (request.url.path.endsWith('/companion/session')) {
            return http.Response(jsonEncode(identityFixture()), 200);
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
              'asset_id': state == 'completed' ? 'asset-$id' : null,
            }),
            200,
          );
        }),
      );
      final store = MobileStore(api: api)..session = sessionFixture();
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
      expect(find.text('去对话说剪辑要求'), findsNothing);
      expect(controller.batchFor(selected, ''), hasLength(2));
      expect(controller.batchFor(old, ''), isEmpty);
      interrupted = false;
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
      await tester.tap(find.text('去对话说剪辑要求'));
      expect(opened, 1);
      expect(observed, hasLength(before));
      await finishIO(controller.resumeAll());
      expect(complete, contains(oldId));
      expect(complete, hasLength(3));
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
