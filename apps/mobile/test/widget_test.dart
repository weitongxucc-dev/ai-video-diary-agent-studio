import 'package:flutter/material.dart';
import 'package:yaohe_mobile/ui/companion_progress_page.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:yaohe_mobile/data/mobile_store.dart';
import 'package:yaohe_mobile/ui/companion_app.dart';

void main() {
  testWidgets(
    'connected progress opens on works and respects a manual transfer tab',
    (tester) async {
      Future<void> build(bool ready) => tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: CompanionProgressPage(
              files: const [],
              hasConnection: true,
              connected: true,
              loading: false,
              error: null,
              lastUpdated: null,
              tasks: [
                {
                  'name': '河畔日记',
                  'status': 'created',
                  'stage': 'review',
                  'output_ready': ready,
                },
              ],
              onRefresh: () async {},
              onConnect: () {},
              onPrepare: () {},
              onReview: () {},
            ),
          ),
        ),
      );
      await build(false);
      expect(find.text('河畔日记'), findsOneWidget);
      expect(find.text('查看成片'), findsNothing);
      await build(true);
      expect(find.text('查看成片'), findsOneWidget);
      await tester.tap(find.text('素材传输'));
      await tester.pumpAndSettle();
      await build(false);
      expect(find.text('手机里的素材'), findsOneWidget);
      expect(find.text('河畔日记'), findsNothing);
    },
  );

  testWidgets(
    'unpaired user can navigate, gets no invented tasks or successful uploads',
    (tester) async {
      tester.platformDispatcher.accessibilityFeaturesTestValue =
          FakeAccessibilityFeatures(disableAnimations: true);
      addTearDown(
        tester.platformDispatcher.clearAccessibilityFeaturesTestValue,
      );
      final semantics = tester.ensureSemantics();
      FlutterSecureStorage.setMockInitialValues({});
      final store = MobileStore();
      await store.initialize();
      await tester.pumpWidget(CompanionApp(store: store));
      await tester.pumpAndSettle();
      expect(find.text('选择视频'), findsOneWidget);
      expect(find.text('还没有选择视频'), findsOneWidget);
      await tester.tap(find.bySemanticsLabel('进度'));
      await tester.pumpAndSettle();
      expect(find.text('手机里的素材'), findsOneWidget);
      expect(find.text('主机已收到'), findsNothing);
      await tester.tap(find.text('制作进度'));
      await tester.pumpAndSettle();
      expect(find.text('连接曜核后查看制作进度'), findsOneWidget);
      await tester.tap(find.bySemanticsLabel('我的'));
      await tester.pumpAndSettle();
      expect(find.text('我的声音样本'), findsOneWidget);
      await tester.tap(find.text('账号与个人资料'));
      await tester.pumpAndSettle();
      expect(find.text('账号与资料说明'), findsOneWidget);
      expect(find.text('登录'), findsNothing);
      await tester.tap(find.text('知道了'));
      await tester.pumpAndSettle();
      await tester.tap(find.bySemanticsLabel('进度'));
      await tester.pumpAndSettle();
      expect(find.text('连接曜核后查看制作进度'), findsOneWidget);
      expect(find.text('手机里的素材'), findsNothing);
      expect(find.text('已发送'), findsNothing);
      expect(find.text('演示用户'), findsNothing);
      expect(find.text('产品演示片'), findsNothing);
      semantics.dispose();
      store.dispose();
    },
  );
}
