import 'dart:convert';

import 'package:dio/dio.dart';
import 'package:even_companion/services/app_log.dart';
import 'package:even_companion/services/app_settings_store.dart';

class ContextAudioChunk {
  const ContextAudioChunk({
    required this.deviceId,
    required this.chunkId,
    required this.seq,
    required this.startedAt,
    required this.endedAt,
    required this.filePath,
    required this.fileName,
    required this.mimeType,
    required this.metadata,
    this.debugLc3FilePath,
    this.debugLc3FileName,
    this.sessionId,
  });

  final String deviceId;
  final String? sessionId;
  final String chunkId;
  final int seq;
  final DateTime startedAt;
  final DateTime endedAt;
  final String filePath;
  final String fileName;
  final String mimeType;
  final Map<String, Object?> metadata;
  final String? debugLc3FilePath;
  final String? debugLc3FileName;
}

class ContextAudioUploadService {
  ContextAudioUploadService({Dio? dio}) : _dio = dio ?? Dio();

  final Dio _dio;

  Future<bool> upload(ContextAudioChunk chunk) async {
    final settings = AppSettingsStore.get;
    final baseUrl = settings.contextBackendUrl;
    final token = settings.contextAuthToken;
    if (baseUrl.isEmpty || token.isEmpty) {
      return false;
    }

    try {
      final fields = <String, Object?>{
        'device_id': chunk.deviceId,
        'chunk_id': chunk.chunkId,
        'seq': chunk.seq,
        'started_at': chunk.startedAt.toUtc().toIso8601String(),
        'ended_at': chunk.endedAt.toUtc().toIso8601String(),
        'source': 'glasses_mic_audio',
        'metadata': jsonEncode(chunk.metadata),
      };
      final sessionId = chunk.sessionId;
      if (sessionId != null && sessionId.trim().isNotEmpty) {
        fields['session_id'] = sessionId;
      }
      final formMap = <String, Object?>{
        ...fields,
        'audio': await MultipartFile.fromFile(
          chunk.filePath,
          filename: chunk.fileName,
        ),
      };
      final debugLc3FilePath = chunk.debugLc3FilePath;
      if (debugLc3FilePath != null && debugLc3FilePath.trim().isNotEmpty) {
        formMap['debug_lc3'] = await MultipartFile.fromFile(
          debugLc3FilePath,
          filename: chunk.debugLc3FileName ?? 'context_audio.lc3',
        );
      }
      final formData = FormData.fromMap(formMap);
      await _dio.post<Map<String, dynamic>>(
        '${_trimSlash(baseUrl)}/api/v1/transcript/audio',
        data: formData,
        options: Options(
          headers: {'Authorization': 'Bearer $token'},
          sendTimeout: const Duration(seconds: 20),
          receiveTimeout: const Duration(seconds: 90),
        ),
      );
      return true;
    } catch (e) {
      AppLog.error('${DateTime.now()} audio transcript upload failed -> $e',
          tag: 'ContextScout');
      return false;
    }
  }
}

String _trimSlash(String value) {
  return value.endsWith('/') ? value.substring(0, value.length - 1) : value;
}
