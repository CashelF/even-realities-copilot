import 'dart:async';

import 'package:dio/dio.dart';
import 'package:even_companion/ble_manager.dart';
import 'package:even_companion/models/context_push.dart';
import 'package:even_companion/models/context_transcript_chunk.dart';
import 'package:even_companion/services/app_log.dart';
import 'package:even_companion/services/app_settings_store.dart';
import 'package:even_companion/services/context_push_receiver_service.dart';
import 'package:even_companion/services/context_push_renderer.dart';
import 'package:even_companion/services/context_transcript_source.dart';
import 'package:even_companion/services/context_uploader_service.dart';

class ContextScoutService {
  ContextScoutService._()
      : _renderer = ContextPushRenderer(),
        _manualSource = ManualDebugTranscriptSource(
          deviceId: AppSettingsStore.get.contextDeviceId,
        ),
        _phoneSource = ExistingPhoneTranscriptSource() {
    _glassesSource = GlassesMicTranscriptSource(
      deviceId: AppSettingsStore.get.contextDeviceId,
      shouldPause: () => _displayVisible,
      metadataBuilder: _displayMetadata,
    );
  }

  static ContextScoutService? _instance;
  static ContextScoutService get get => _instance ??= ContextScoutService._();

  final ContextPushRenderer _renderer;
  final ManualDebugTranscriptSource _manualSource;
  final ExistingPhoneTranscriptSource _phoneSource;
  late final GlassesMicTranscriptSource _glassesSource;
  late final TranscriptUploaderService _uploader = TranscriptUploaderService();
  late final ContextPushReceiverService _receiver =
      ContextPushReceiverService(renderer: _renderer);
  final Dio _dio = Dio();
  bool _running = false;
  bool _starting = false;
  bool _displayVisible = false;
  DateTime? _mutedUntil;
  String? _lastStartError;

  bool get isRunning => _running;
  bool get isStarting => _starting;
  String? get lastStartError => _lastStartError;
  bool get isDisplayVisible => _displayVisible;
  bool get isMuted =>
      _mutedUntil != null && DateTime.now().toUtc().isBefore(_mutedUntil!);

  void markDisplayVisible(bool visible) {
    _displayVisible = visible;
  }

  Future<void> restoreFromSettings() async {
    await AppSettingsStore.get.init();
    if (AppSettingsStore.get.contextEnabled) {
      await start();
    }
  }

  Future<void> start() async {
    await AppSettingsStore.get.init();
    if (_running || _starting || !AppSettingsStore.get.contextEnabled) {
      return;
    }
    _starting = true;
    _lastStartError = null;
    try {
      await BleManager.invokeMethod(
        'startCompanionService',
        {'modeLabel': 'Context'},
      );
      unawaited(ensureGlassesTransport(timeout: const Duration(seconds: 12)));
      _manualSource.deviceId = AppSettingsStore.get.contextDeviceId;
      _glassesSource.deviceId = AppSettingsStore.get.contextDeviceId;
      await _uploader.start(_glassesSource);
      await _receiver.start();
      _running = true;
      AppLog.info(
        '${DateTime.now()} Context Scout started',
        tag: 'ContextScout',
      );
    } catch (e) {
      _running = false;
      _lastStartError = e.toString();
      AppLog.error(
        '${DateTime.now()} Context Scout failed to start -> $e',
        tag: 'ContextScout',
      );
      await _receiver.stop();
      await _uploader.stop();
    } finally {
      _starting = false;
    }
  }

  Future<void> stop() async {
    _running = false;
    await _receiver.stop();
    await _uploader.stop();
    await _renderer.close();
    AppLog.info('${DateTime.now()} Context Scout stopped', tag: 'ContextScout');
  }

  void submitManualTranscript(String text) {
    if (isMuted) {
      return;
    }
    _manualSource.submit(text, metadata: _displayMetadata());
  }

  void addPhoneTranscript(ContextTranscriptChunk chunk) {
    if (isMuted) {
      return;
    }
    _phoneSource.addChunk(chunk);
  }

  Future<bool> testConnection() async {
    final settings = AppSettingsStore.get;
    try {
      final response = await _dio.get<Map<String, dynamic>>(
        '${_trimSlash(settings.contextBackendUrl)}/health',
        options: Options(
          headers: {'Authorization': 'Bearer ${settings.contextAuthToken}'},
          receiveTimeout: const Duration(seconds: 8),
        ),
      );
      return response.statusCode == 200 && response.data?['ok'] == true;
    } catch (e) {
      AppLog.error('${DateTime.now()} Context Scout health failed -> $e',
          tag: 'ContextScout');
      return false;
    }
  }

  Future<Map<String, dynamic>?> fetchDeepModelConfig() async {
    final settings = AppSettingsStore.get;
    try {
      final response = await _dio.get<Map<String, dynamic>>(
        '${_trimSlash(settings.contextBackendUrl)}/api/v1/config/deep-model',
        options: Options(
          headers: {'Authorization': 'Bearer ${settings.contextAuthToken}'},
          receiveTimeout: const Duration(seconds: 8),
        ),
      );
      return response.data;
    } catch (e) {
      AppLog.error(
        '${DateTime.now()} Context Scout deep model config fetch failed -> $e',
        tag: 'ContextScout',
      );
      return null;
    }
  }

  Future<Map<String, dynamic>?> setDeepModelProvider(String provider) async {
    final settings = AppSettingsStore.get;
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '${_trimSlash(settings.contextBackendUrl)}/api/v1/config/deep-model',
        data: {'provider': provider},
        options: Options(
          headers: {'Authorization': 'Bearer ${settings.contextAuthToken}'},
          receiveTimeout: const Duration(seconds: 8),
          sendTimeout: const Duration(seconds: 8),
        ),
      );
      return response.data;
    } catch (e) {
      AppLog.error(
        '${DateTime.now()} Context Scout deep model provider update failed -> $e',
        tag: 'ContextScout',
      );
      return null;
    }
  }

  Future<Map<String, dynamic>?> fetchSttConfig() async {
    final settings = AppSettingsStore.get;
    try {
      final response = await _dio.get<Map<String, dynamic>>(
        '${_trimSlash(settings.contextBackendUrl)}/api/v1/config/stt',
        options: Options(
          headers: {'Authorization': 'Bearer ${settings.contextAuthToken}'},
          receiveTimeout: const Duration(seconds: 8),
        ),
      );
      return response.data;
    } catch (e) {
      AppLog.error(
        '${DateTime.now()} Context Scout STT config fetch failed -> $e',
        tag: 'ContextScout',
      );
      return null;
    }
  }

  Future<Map<String, dynamic>?> setSttConfig({
    required String provider,
    required String model,
    required String device,
    required String computeType,
  }) async {
    final settings = AppSettingsStore.get;
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '${_trimSlash(settings.contextBackendUrl)}/api/v1/config/stt',
        data: {
          'provider': provider,
          'model': model,
          'device': device,
          'compute_type': computeType,
        },
        options: Options(
          headers: {'Authorization': 'Bearer ${settings.contextAuthToken}'},
          receiveTimeout: const Duration(seconds: 8),
          sendTimeout: const Duration(seconds: 8),
        ),
      );
      return response.data;
    } catch (e) {
      AppLog.error(
        '${DateTime.now()} Context Scout STT config update failed -> $e',
        tag: 'ContextScout',
      );
      return null;
    }
  }

  Future<void> sendTestTranscript(String text) async {
    await AppSettingsStore.get.init();
    final settings = AppSettingsStore.get;
    if (!settings.contextEnabled) {
      await settings.saveContextScoutSettings(
        enabled: true,
        backendUrl: settings.contextBackendUrl,
        authToken: settings.contextAuthToken,
        deviceId: settings.contextDeviceId,
        useWebSocket: settings.contextUseWebSocket,
        allowLongPollFallback: settings.contextAllowLongPollFallback,
        pushDisplayMode: settings.contextPushDisplayMode,
        minimumUrgency: settings.contextMinimumUrgency,
        muteNavigationActive: settings.contextMuteNavigationActive,
        muteCallHudActive: settings.contextMuteCallHudActive,
        debugTranscriptInput: settings.contextDebugTranscriptInput,
      );
    }
    if (!_running) {
      await start();
    }
    final chunk = ContextTranscriptChunk.debugText(
      deviceId: AppSettingsStore.get.contextDeviceId,
      text: text,
      source: 'manual_debug',
      metadata: _displayMetadata(),
    );
    final ok = await _uploader.uploadOnce(chunk);
    if (!ok) {
      AppLog.error(
        '${DateTime.now()} manual test transcript upload failed',
        tag: 'ContextScout',
      );
    }
  }

  Future<ContextPushAck> sendTestGlassesPush() async {
    return _renderer.render(
      ContextPush(
        pushId: 'local-test-${DateTime.now().microsecondsSinceEpoch}',
        createdAt: DateTime.now().toUtc(),
        urgency: 5,
        category: 'other',
        title: 'Heads up',
        body: 'Local Context Scout test push.',
        displayMode: 'short_text',
        ttlSeconds: 30,
        requiresAck: false,
      ),
    );
  }

  void muteFor(Duration duration) {
    _mutedUntil = DateTime.now().toUtc().add(duration);
  }

  Future<void> closeVisibleDisplay() => _renderer.close();

  Future<void> pauseLiveCaptureForDisplay() => _glassesSource.pauseForDisplay();

  Future<bool> ensureGlassesTransport({
    Duration timeout = const Duration(seconds: 8),
  }) async {
    if (_hasUsableGlassesTransport()) {
      return true;
    }
    AppLog.info(
      '${DateTime.now()} Context Scout requesting glasses reconnect',
      tag: 'ContextScout',
    );
    await BleManager.get().forceReconnect();
    final deadline = DateTime.now().add(timeout);
    while (DateTime.now().isBefore(deadline)) {
      if (_hasUsableGlassesTransport()) {
        AppLog.info(
          '${DateTime.now()} Context Scout glasses transport available',
          tag: 'ContextScout',
        );
        return true;
      }
      await Future<void>.delayed(const Duration(milliseconds: 500));
    }
    AppLog.error(
      '${DateTime.now()} Context Scout glasses transport unavailable',
      tag: 'ContextScout',
    );
    return false;
  }

  bool _hasUsableGlassesTransport() {
    final ble = BleManager.get();
    return ble.isConnected ||
        ble.legState('L').isAvailable ||
        ble.legState('R').isAvailable;
  }

  Map<String, Object?> _displayMetadata() {
    return {
      'active_display_state': _displayVisible
          ? 'busy'
          : (BleManager.get().isConnected ? 'idle' : 'unknown'),
    };
  }
}

String _trimSlash(String value) {
  return value.endsWith('/') ? value.substring(0, value.length - 1) : value;
}
