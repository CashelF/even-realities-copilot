import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:even_companion/models/context_push.dart';
import 'package:even_companion/services/app_settings_store.dart';
import 'package:even_companion/services/context_push_receiver_service.dart';
import 'package:even_companion/services/context_push_renderer.dart';
import 'package:even_companion/services/context_transcript_source.dart';
import 'package:even_companion/services/context_uploader_service.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({});
    AppSettingsStore.debugResetForTests();
  });

  test('phone uploads transcript, receives push, renders, and acks', () async {
    final backend = _FakeDesktopBackend();
    final dio = Dio()..httpClientAdapter = backend;
    final renderer = _FakeRenderer();
    final uploader = TranscriptUploaderService(dio: dio);
    final receiver = ContextPushReceiverService(renderer: renderer, dio: dio);
    final source = ManualDebugTranscriptSource(deviceId: 'phone-g1-main');

    await AppSettingsStore.get.init();
    await AppSettingsStore.get.saveContextScoutSettings(
      enabled: true,
      backendUrl: backend.baseUrl,
      authToken: _FakeDesktopBackend.token,
      deviceId: 'phone-g1-main',
      useWebSocket: false,
      allowLongPollFallback: true,
      pushDisplayMode: ContextPushDisplayMode.shortText,
      minimumUrgency: 3,
      muteNavigationActive: false,
      muteCallHudActive: false,
      debugTranscriptInput: true,
    );

    try {
      await uploader.start(source);
      await receiver.start();

      source.submit(
        'Sarah just said the restaurant is Nami Nori. '
        'Cashel, what was the name of that restaurant Sarah mentioned?',
      );

      await _waitUntil(() => backend.transcripts.isNotEmpty);
      await _waitUntil(() => renderer.pushes.isNotEmpty);
      await _waitUntil(() => backend.acks.isNotEmpty);

      final transcript = backend.transcripts.single;
      expect(transcript['device_id'], 'phone-g1-main');
      expect(transcript['text'], contains('Nami Nori'));

      final rendered = renderer.pushes.single;
      expect(rendered.pushId, 'push-contract-1');
      expect(rendered.title, 'Context');
      expect(rendered.body, 'The restaurant Sarah mentioned is Nami Nori.');
      expect(rendered.displayMode, 'short_text');

      final ack = backend.acks.single;
      expect(ack['type'], 'push_ack');
      expect(ack['push_id'], 'push-contract-1');
      expect(ack['status'], 'displayed');
    } finally {
      await receiver.stop();
      await uploader.stop();
    }
  });
}

class _FakeRenderer implements ContextPushRendererPort {
  final List<ContextPush> pushes = <ContextPush>[];

  @override
  Future<ContextPushAck> render(ContextPush push) async {
    pushes.add(push);
    return ContextPushAck(
      pushId: push.pushId,
      status: 'displayed',
      displayedAt: DateTime.now().toUtc(),
    );
  }
}

class _FakeDesktopBackend implements HttpClientAdapter {
  static const token = 'contract-token';

  final List<Map<String, dynamic>> transcripts = <Map<String, dynamic>>[];
  final List<Map<String, dynamic>> acks = <Map<String, dynamic>>[];
  final Completer<void> _transcriptReceived = Completer<void>();
  bool _pushDelivered = false;

  String get baseUrl => 'http://desktop.test:8765';

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    if (!_authorized(options)) {
      return _json(401, {'detail': 'missing or invalid bearer token'});
    }
    if (options.method == 'POST' &&
        options.uri.path == '/api/v1/transcript/chunk') {
      final body = await _readBody(requestStream);
      transcripts.add(jsonDecode(body) as Map<String, dynamic>);
      if (!_transcriptReceived.isCompleted) {
        _transcriptReceived.complete();
      }
      return _json(
        200,
        {'accepted': true, 'deduped': false, 'queued_for_gate': true},
      );
    }
    if (options.method == 'GET' && options.uri.path == '/api/v1/pushes/next') {
      if (transcripts.isEmpty) {
        await _transcriptReceived.future.timeout(
          const Duration(seconds: 2),
          onTimeout: () {},
        );
      }
      if (!_pushDelivered && transcripts.isNotEmpty) {
        _pushDelivered = true;
        return _json(200, _pushEvent());
      }
      return _json(200, {'type': 'none'});
    }
    if (options.method == 'POST' && options.uri.path == '/api/v1/pushes/ack') {
      final body = await _readBody(requestStream);
      acks.add(jsonDecode(body) as Map<String, dynamic>);
      return _json(200, {'accepted': true});
    }
    return _json(404, {'detail': 'not found'});
  }

  @override
  void close({bool force = false}) {}

  bool _authorized(RequestOptions options) =>
      options.headers['Authorization'] == 'Bearer $token';

  Future<String> _readBody(Stream<Uint8List>? requestStream) async {
    final builder = BytesBuilder();
    if (requestStream != null) {
      await for (final chunk in requestStream) {
        builder.add(chunk);
      }
    }
    return utf8.decode(builder.takeBytes());
  }

  Map<String, Object?> _pushEvent() => {
        'type': 'push',
        'push': {
          'push_id': 'push-contract-1',
          'created_at': DateTime.now().toUtc().toIso8601String(),
          'urgency': 3,
          'category': 'name_context',
          'title': 'Context',
          'body': 'The restaurant Sarah mentioned is Nami Nori.',
          'display_mode': 'short_text',
          'ttl_seconds': 20,
          'requires_ack': true,
        },
      };

  ResponseBody _json(int statusCode, Map<String, Object?> body) =>
      ResponseBody.fromString(
        jsonEncode(body),
        statusCode,
        headers: {
          Headers.contentTypeHeader: <String>[Headers.jsonContentType],
        },
      );
}

Future<void> _waitUntil(
  bool Function() predicate, {
  Duration timeout = const Duration(seconds: 5),
}) async {
  final end = DateTime.now().add(timeout);
  while (DateTime.now().isBefore(end)) {
    if (predicate()) {
      return;
    }
    await Future<void>.delayed(const Duration(milliseconds: 50));
  }
  fail('condition was not met within $timeout');
}
