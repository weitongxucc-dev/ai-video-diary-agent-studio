import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/testing.dart';
import 'package:yaohe_mobile/data/host_api.dart';
import 'package:yaohe_mobile/data/host_discovery.dart';
import 'package:yaohe_mobile/data/mobile_store.dart';
import 'package:yaohe_mobile/ui/connection_sheet.dart';
import 'fixtures.dart';

class PermissionDeniedDiscovery extends HostDiscovery {
  PermissionDeniedDiscovery() : super(serviceType: '_yaohe._tcp');
  @override
  Future<void> start() async {
    error = '局域网访问未获允许。请在系统设置中开启权限，然后重新查找。';
    notifyListeners();
  }

  @override
  Future<void> stop() async {}
}

class _OfflineDiscovery extends HostDiscovery {
  _OfflineDiscovery() : super(serviceType: '_yaohe._tcp');

  @override
  Future<void> start() async {}
}

void main() {
  testWidgets(
    'permission refusal remains actionable and never becomes a paired device',
    (tester) async {
      FlutterSecureStorage.setMockInitialValues({});
      final store = MobileStore();
      await store.initialize();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: ConnectionSheet(
              store: store,
              discovery: PermissionDeniedDiscovery(),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.textContaining('局域网访问未获允许'), findsOneWidget);
      expect(find.text('扫描邀请二维码'), findsOneWidget);
      expect(find.text('重新查找'), findsOneWidget);
      expect(store.session, isNull);
      expect(store.connected, false);
      expect(find.text('已绑定'), findsNothing);
      expect(find.text('legacy debug input'), findsNothing);
      await tester.pumpWidget(const SizedBox.shrink());
      store.dispose();
    },
  );

  testWidgets(
    'scanning shows only an actionable invitation message and safe address',
    (tester) async {
      final semantics = tester.ensureSemantics();
      final navigator = GlobalKey<NavigatorState>();
      final store = MobileStore(
        api: HostApi(
          client: MockClient((_) async {
            fail('Scanning alone must not contact the computer');
          }),
        ),
      );
      addTearDown(store.dispose);
      await tester.pumpWidget(
        MaterialApp(
          navigatorKey: navigator,
          home: Scaffold(
            body: ConnectionSheet(store: store, discovery: _OfflineDiscovery()),
          ),
        ),
      );

      const privateToken = 'synthetic-token-never-display';
      const device = 'synthetic-id-device';
      const workspace = 'synthetic-id-workspace';
      final invitation = {
        'type': 'yaohe-companion',
        'version': 1,
        'purpose': 'pair',
        'endpoint': 'https://host',
        'device_id': device,
        'workspace_id': workspace,
        'token': privateToken,
        'expires_at': '2100-01-01T00:00:00Z',
        'tls_ca_pem': sessionFixture().caCertificatePem,
        'auth': authConfiguration.toJson(),
      };

      Future<void> scan(String result) async {
        await tester.tap(find.text('扫描邀请二维码'));
        await tester.pumpAndSettle();
        navigator.currentState!.pop(result);
        await tester.pumpAndSettle();
      }

      for (final (content, hint) in [
        ('{"broken":"$privateToken",', '无法读懂这张邀请。请在电脑生成新邀请后再扫描。'),
        (
          '{"type":"other","text":"$privateToken"}',
          '这不是可用的曜核邀请。请扫描电脑上的曜核邀请二维码。',
        ),
        (
          jsonEncode({...invitation, 'expires_at': '2020-01-01T00:00:00Z'}),
          '曜核邀请已过期。请在电脑生成新邀请后再扫描。',
        ),
      ]) {
        await scan(content);
        expect(find.text(hint), findsOneWidget);
        expect(find.bySemanticsLabel(hint), findsOneWidget);
        expect(find.bySemanticsLabel(RegExp(privateToken)), findsNothing);
        expect(find.textContaining(privateToken), findsNothing);
        expect(find.text('登录并连接此电脑'), findsNothing);
      }

      await scan(jsonEncode(invitation));
      expect(find.text('电脑地址：host'), findsOneWidget);
      expect(find.text('登录并连接此电脑'), findsOneWidget);
      for (final secret in [privateToken, device, workspace]) {
        expect(find.textContaining(secret), findsNothing);
        expect(find.bySemanticsLabel(RegExp(secret)), findsNothing);
      }
      semantics.dispose();
    },
  );
}
