import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:dio/dio.dart';
import 'package:even_companion/models/context_transcript_chunk.dart';
import 'package:even_companion/services/app_log.dart';
import 'package:even_companion/services/app_settings_store.dart';
import 'package:even_companion/services/context_transcript_source.dart';

class TranscriptUploaderService {
  TranscriptUploaderService({
    Dio? dio,
  }) : _dio = dio ?? Dio();

  final Dio _dio;
  final List<ContextTranscriptChunk> _buffer = <ContextTranscriptChunk>[];
  final Set<String> _sentChunkIds = <String>{};
  StreamSubscription<ContextTranscriptChunk>? _subscription;
  TranscriptSource? _source;
  Timer? _flushTimer;
  WebSocket? _transcriptSocket;
  bool _started = false;
  bool _flushing = false;

  Future<void> start(TranscriptSource source) async {
    if (_started) {
      await stop();
    }
    _started = true;
    _source = source;
    await source.start();
    _subscription = source.chunks.listen(_onChunk);
    _flushTimer = Timer.periodic(const Duration(seconds: 2), (_) {
      unawaited(_flush());
    });
  }

  Future<bool> uploadOnce(ContextTranscriptChunk chunk) async {
    return _sendViaPost(chunk);
  }

  Future<void> stop() async {
    _started = false;
    _flushTimer?.cancel();
    _flushTimer = null;
    await _subscription?.cancel();
    _subscription = null;
    await _source?.stop();
    _source = null;
    await _closeTranscriptSocket();
  }

  void _onChunk(ContextTranscriptChunk chunk) {
    if (_sentChunkIds.contains(chunk.chunkId)) {
      return;
    }
    _buffer.add(chunk);
    while (_buffer.length > 50) {
      _buffer.removeAt(0);
    }
    unawaited(_flush());
  }

  Future<void> _flush() async {
    if (!_started || _flushing || _buffer.isEmpty) {
      return;
    }
    _flushing = true;
    try {
      while (_buffer.isNotEmpty && _started) {
        final chunk = _buffer.first;
        final age = DateTime.now().toUtc().difference(chunk.endedAt.toUtc());
        if (age > const Duration(seconds: 60)) {
          _buffer.removeAt(0);
          continue;
        }
        final sent = AppSettingsStore.get.contextUseWebSocket
            ? await _sendViaWebSocket(chunk)
            : await _sendViaPost(chunk);
        if (!sent) {
          break;
        }
        _sentChunkIds.add(chunk.chunkId);
        _buffer.removeAt(0);
        while (_sentChunkIds.length > 200) {
          _sentChunkIds.remove(_sentChunkIds.first);
        }
      }
    } finally {
      _flushing = false;
    }
  }

  Future<bool> _sendViaPost(ContextTranscriptChunk chunk) async {
    final settings = AppSettingsStore.get;
    final baseUrl = settings.contextBackendUrl;
    final token = settings.contextAuthToken;
    if (baseUrl.isEmpty || token.isEmpty) {
      return false;
    }
    try {
      await _dio.post<Map<String, dynamic>>(
        '${_trimSlash(baseUrl)}/api/v1/transcript/chunk',
        data: chunk.toJson(),
        options: Options(
          headers: {'Authorization': 'Bearer $token'},
          sendTimeout: const Duration(seconds: 8),
          receiveTimeout: const Duration(seconds: 8),
        ),
      );
      return true;
    } catch (e) {
      AppLog.error('${DateTime.now()} transcript upload failed -> $e',
          tag: 'ContextScout');
      return false;
    }
  }

  Future<bool> _sendViaWebSocket(ContextTranscriptChunk chunk) async {
    try {
      final socket = await _ensureTranscriptSocket();
      if (socket == null) {
        return false;
      }
      socket.add(jsonEncode(chunk.toJson()));
      return true;
    } catch (e) {
      AppLog.error('${DateTime.now()} transcript websocket failed -> $e',
          tag: 'ContextScout');
      await _closeTranscriptSocket();
      return false;
    }
  }

  Future<WebSocket?> _ensureTranscriptSocket() async {
    if (_transcriptSocket != null) {
      return _transcriptSocket;
    }
    final settings = AppSettingsStore.get;
    final baseUrl = settings.contextBackendUrl;
    final token = settings.contextAuthToken;
    if (baseUrl.isEmpty || token.isEmpty) {
      return null;
    }
    final uri = _wsUri(baseUrl, '/api/v1/transcript/stream');
    final socket = await WebSocket.connect(
      uri.toString(),
      headers: {'Authorization': 'Bearer $token'},
    );
    socket.listen(
      (_) {},
      onDone: () {
        _transcriptSocket = null;
      },
      onError: (_) {
        _transcriptSocket = null;
      },
      cancelOnError: true,
    );
    _transcriptSocket = socket;
    return socket;
  }

  Future<void> _closeTranscriptSocket() async {
    final socket = _transcriptSocket;
    _transcriptSocket = null;
    await socket?.close();
  }
}

String _trimSlash(String value) {
  return value.endsWith('/') ? value.substring(0, value.length - 1) : value;
}

Uri _wsUri(String baseUrl, String path) {
  final base = Uri.parse(baseUrl);
  final scheme = base.scheme == 'https' ? 'wss' : 'ws';
  return base.replace(scheme: scheme, path: path, query: '');
}
