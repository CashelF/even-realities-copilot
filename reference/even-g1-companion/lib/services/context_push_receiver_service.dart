import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:dio/dio.dart';
import 'package:even_companion/models/context_push.dart';
import 'package:even_companion/services/app_log.dart';
import 'package:even_companion/services/app_settings_store.dart';
import 'package:even_companion/services/context_push_renderer.dart';

class ContextPushReceiverService {
  ContextPushReceiverService({
    required ContextPushRendererPort renderer,
    Dio? dio,
  })  : _renderer = renderer,
        _dio = dio ?? Dio();

  final ContextPushRendererPort _renderer;
  final Dio _dio;
  WebSocket? _socket;
  bool _running = false;
  bool _longPollRunning = false;

  Future<void> start() async {
    if (_running) {
      return;
    }
    _running = true;
    if (AppSettingsStore.get.contextUseWebSocket) {
      unawaited(_webSocketLoop());
    } else if (AppSettingsStore.get.contextAllowLongPollFallback) {
      unawaited(_longPollLoop());
    }
  }

  Future<void> stop() async {
    _running = false;
    await _socket?.close();
    _socket = null;
  }

  Future<void> _webSocketLoop() async {
    var retryDelay = const Duration(seconds: 1);
    while (_running && AppSettingsStore.get.contextUseWebSocket) {
      try {
        final settings = AppSettingsStore.get;
        final uri = _phoneEventsUri(
          settings.contextBackendUrl,
          settings.contextDeviceId,
        );
        final socket = await WebSocket.connect(
          uri.toString(),
          headers: {'Authorization': 'Bearer ${settings.contextAuthToken}'},
        );
        _socket = socket;
        retryDelay = const Duration(seconds: 1);
        await for (final raw in socket) {
          await _handleRawEvent(raw, socket: socket);
        }
      } catch (e) {
        AppLog.error('${DateTime.now()} context push websocket lost -> $e',
            tag: 'ContextScout');
      } finally {
        _socket = null;
      }
      if (!_running) {
        return;
      }
      if (AppSettingsStore.get.contextAllowLongPollFallback &&
          !_longPollRunning) {
        unawaited(_longPollLoop());
      }
      await Future<void>.delayed(retryDelay);
      retryDelay *= 2;
      if (retryDelay > const Duration(seconds: 30)) {
        retryDelay = const Duration(seconds: 30);
      }
    }
  }

  Future<void> _longPollLoop() async {
    if (_longPollRunning) {
      return;
    }
    _longPollRunning = true;
    try {
      while (_running && AppSettingsStore.get.contextAllowLongPollFallback) {
        try {
          final settings = AppSettingsStore.get;
          final response = await _dio.get<Map<String, dynamic>>(
            '${_trimSlash(settings.contextBackendUrl)}/api/v1/pushes/next',
            queryParameters: {
              'device_id': settings.contextDeviceId,
              'timeout_seconds': 25,
            },
            options: Options(
              headers: {'Authorization': 'Bearer ${settings.contextAuthToken}'},
              receiveTimeout: const Duration(seconds: 35),
            ),
          );
          final data = response.data;
          if (data != null) {
            await _handleEventMap(data);
          }
        } catch (e) {
          AppLog.error('${DateTime.now()} context long-poll failed -> $e',
              tag: 'ContextScout');
          await Future<void>.delayed(const Duration(seconds: 5));
        }
      }
    } finally {
      _longPollRunning = false;
    }
  }

  Future<void> _handleRawEvent(Object raw, {WebSocket? socket}) async {
    if (raw is String) {
      final decoded = jsonDecode(raw);
      if (decoded is Map<String, dynamic>) {
        await _handleEventMap(decoded, socket: socket);
      }
    }
  }

  Future<void> _handleEventMap(
    Map<String, dynamic> event, {
    WebSocket? socket,
  }) async {
    if (event['type'] != 'push') {
      return;
    }
    final rawPush = event['push'];
    if (rawPush is! Map<String, dynamic>) {
      return;
    }
    final push = ContextPush.fromJson(rawPush);
    final ack = await _renderer.render(push);
    await _sendAck(ack, socket: socket);
  }

  Future<void> _sendAck(ContextPushAck ack, {WebSocket? socket}) async {
    final payload = ack.toJson();
    if (socket != null && socket.readyState == WebSocket.open) {
      socket.add(jsonEncode(payload));
      return;
    }
    final settings = AppSettingsStore.get;
    try {
      await _dio.post<Map<String, dynamic>>(
        '${_trimSlash(settings.contextBackendUrl)}/api/v1/pushes/ack',
        data: payload,
        options: Options(
          headers: {'Authorization': 'Bearer ${settings.contextAuthToken}'},
          sendTimeout: const Duration(seconds: 8),
          receiveTimeout: const Duration(seconds: 8),
        ),
      );
    } catch (_) {}
  }
}

String _trimSlash(String value) {
  return value.endsWith('/') ? value.substring(0, value.length - 1) : value;
}

Uri _phoneEventsUri(String baseUrl, String deviceId) {
  final base = Uri.parse(baseUrl);
  final scheme = base.scheme == 'https' ? 'wss' : 'ws';
  return base.replace(
    scheme: scheme,
    path: '/api/v1/phone/events',
    queryParameters: {'device_id': deviceId},
  );
}
