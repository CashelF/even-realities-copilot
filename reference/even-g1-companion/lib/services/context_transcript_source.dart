import 'dart:async';
import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:even_companion/ble_manager.dart';
import 'package:even_companion/models/context_transcript_chunk.dart';
import 'package:even_companion/services/app_log.dart';
import 'package:even_companion/services/context_audio_upload_service.dart';
import 'package:even_companion/services/proto.dart';

abstract class TranscriptSource {
  Stream<ContextTranscriptChunk> get chunks;
  Future<void> start();
  Future<void> stop();
}

class ManualDebugTranscriptSource implements TranscriptSource {
  ManualDebugTranscriptSource({required this.deviceId});

  String deviceId;
  final StreamController<ContextTranscriptChunk> _controller =
      StreamController<ContextTranscriptChunk>.broadcast();
  bool _running = false;
  int _seq = 0;

  @override
  Stream<ContextTranscriptChunk> get chunks => _controller.stream;

  @override
  Future<void> start() async {
    _running = true;
  }

  @override
  Future<void> stop() async {
    _running = false;
  }

  void submit(String text, {Map<String, Object?> metadata = const {}}) {
    final normalized = text.replaceAll(RegExp(r'\s+'), ' ').trim();
    if (!_running || normalized.isEmpty) {
      return;
    }
    _seq++;
    _controller.add(
      ContextTranscriptChunk.debugText(
        deviceId: deviceId,
        text: normalized,
        seq: _seq,
        metadata: metadata,
      ),
    );
  }
}

class ExistingPhoneTranscriptSource implements TranscriptSource {
  ExistingPhoneTranscriptSource();

  final StreamController<ContextTranscriptChunk> _controller =
      StreamController<ContextTranscriptChunk>.broadcast();
  bool _running = false;

  @override
  Stream<ContextTranscriptChunk> get chunks => _controller.stream;

  @override
  Future<void> start() async {
    _running = true;
  }

  @override
  Future<void> stop() async {
    _running = false;
  }

  void addChunk(ContextTranscriptChunk chunk) {
    if (_running) {
      _controller.add(chunk);
    }
  }
}

class GlassesMicTranscriptSource implements TranscriptSource {
  GlassesMicTranscriptSource({
    required this.deviceId,
    ContextAudioUploadService? audioUploadService,
    this.captureDuration = const Duration(seconds: 2),
    this.retryDelay = const Duration(seconds: 3),
    this.pausedDelay = const Duration(milliseconds: 750),
    this.shouldPause,
    this.metadataBuilder,
  }) : _audioUploadService = audioUploadService ?? ContextAudioUploadService();

  static const _maxPendingCaptures = 2;
  static const _speechFrameDbThreshold = -45.0;
  static const _speechMinFrameRatio = 0.03;
  static const _speechMinFrames = 6;
  static const _phoneMicAudioSource = 'phone_mic_fallback';
  static const _captureGlassesDebugAudio = false;
  static const _phoneMicEndpointPollDelay = Duration(milliseconds: 100);
  static const _phoneMicMinDurationMs = 500;
  static const _phoneMicNoSpeechTimeoutMs = 900;
  static const _phoneMicSilenceAfterSpeechMs = 350;
  static const _phoneMicSpeechThresholdDbfs = -45.0;
  static const _phoneMicMinSpeechFrames = 4;

  String deviceId;
  final ContextAudioUploadService _audioUploadService;
  final Duration captureDuration;
  final Duration retryDelay;
  final Duration pausedDelay;
  final bool Function()? shouldPause;
  final Map<String, Object?> Function()? metadataBuilder;
  final StreamController<ContextTranscriptChunk> _controller =
      StreamController<ContextTranscriptChunk>.broadcast();
  final List<_CapturedAudio> _pendingCaptures = <_CapturedAudio>[];
  bool _running = false;
  bool _captureLoopActive = false;
  bool _uploadLoopActive = false;
  int _seq = 0;
  int _captureCancelGeneration = 0;
  DateTime? _displayPauseUntil;
  DateTime? _uploadBackoffUntil;

  @override
  Stream<ContextTranscriptChunk> get chunks => _controller.stream;

  @override
  Future<void> start() async {
    if (_running) {
      return;
    }
    _running = true;
    _uploadBackoffUntil = null;
    if (!_captureLoopActive) {
      unawaited(_captureLoop());
    }
  }

  @override
  Future<void> stop() async {
    _running = false;
    _captureCancelGeneration++;
    await _cancelCapture();
    await _releaseMicStream();
    await _deletePendingCaptures();
  }

  Future<void> pauseForDisplay() async {
    if (!_running) {
      return;
    }
    _captureCancelGeneration++;
    _displayPauseUntil = DateTime.now().toUtc().add(const Duration(seconds: 2));
    await _cancelCapture();
    await _releaseMicStream();
  }

  Future<void> _captureLoop() async {
    _captureLoopActive = true;
    AppLog.info(
      '${DateTime.now()} glasses mic audio loop started',
      tag: 'ContextScout',
    );
    try {
      while (_running) {
        final backoffUntil = _uploadBackoffUntil;
        if (backoffUntil != null &&
            DateTime.now().toUtc().isBefore(backoffUntil)) {
          await _sleep(pausedDelay);
          continue;
        }
        final pauseUntil = _displayPauseUntil;
        if (pauseUntil != null && DateTime.now().toUtc().isBefore(pauseUntil)) {
          await _sleep(pausedDelay);
          continue;
        }
        if (shouldPause?.call() ?? false) {
          await _sleep(pausedDelay);
          continue;
        }
        try {
          final capture = await _captureOneChunk();
          if (capture != null) {
            _enqueueCapture(capture);
          }
        } catch (e) {
          AppLog.error(
            '${DateTime.now()} glasses mic capture failed -> $e',
            tag: 'ContextScout',
          );
          await _cancelCapture();
          await _releaseMicStream();
          await _sleep(retryDelay);
        }
      }
    } finally {
      _captureLoopActive = false;
      AppLog.info(
        '${DateTime.now()} glasses mic audio loop stopped',
        tag: 'ContextScout',
      );
    }
  }

  Future<_CapturedAudio?> _captureOneChunk() async {
    final startedAt = DateTime.now().toUtc();
    final captureGeneration = _captureCancelGeneration;
    var needsCancel = false;
    var needsPhoneCancel = false;
    var needsExit = false;

    try {
      final phoneStartRaw =
          await BleManager.invokeMethod<Map<dynamic, dynamic>>(
        'startPhoneMicCapture',
        {
          'endpointing': true,
          'minDurationMs': _phoneMicMinDurationMs,
          'maxDurationMs': captureDuration.inMilliseconds,
          'noSpeechTimeoutMs': _phoneMicNoSpeechTimeoutMs,
          'silenceAfterSpeechMs': _phoneMicSilenceAfterSpeechMs,
          'speechThresholdDbfs': _phoneMicSpeechThresholdDbfs,
          'minSpeechFrames': _phoneMicMinSpeechFrames,
        },
      );
      final phoneMicStarted = phoneStartRaw?['success'] == true;
      if (phoneMicStarted) {
        needsPhoneCancel = true;
      } else {
        AppLog.error(
          '${DateTime.now()} phone mic fallback did not start -> $phoneStartRaw',
          tag: 'ContextScout',
        );
      }

      var glassesMicStarted = false;
      if (_captureGlassesDebugAudio && BleManager.get().isConnected) {
        final started = await BleManager.invokeMethod<bool>(
          'startGlassesCapture',
        );
        if (started == true) {
          needsCancel = true;
          final (_, micStarted) = await Proto.micOn(lr: 'R');
          if (micStarted) {
            glassesMicStarted = true;
            needsExit = true;
          } else {
            AppLog.error(
              '${DateTime.now()} glasses mic stream did not start',
              tag: 'ContextScout',
            );
          }
        } else {
          AppLog.error(
            '${DateTime.now()} glasses mic native recorder did not start',
            tag: 'ContextScout',
          );
        }
      }
      if (!phoneMicStarted && !glassesMicStarted) {
        return null;
      }

      if (phoneMicStarted) {
        await _waitForPhoneMicEndpoint(captureDuration, captureGeneration);
      } else {
        await _sleep(captureDuration);
      }
      if (!_running || captureGeneration != _captureCancelGeneration) {
        needsCancel = false;
        needsPhoneCancel = false;
        needsExit = false;
        if (phoneMicStarted) {
          await _cancelPhoneCapture();
        }
        return null;
      }

      Map<dynamic, dynamic>? phoneRaw;
      if (phoneMicStarted) {
        phoneRaw = await BleManager.invokeMethod<Map<dynamic, dynamic>>(
          'stopPhoneMicCaptureToTemp',
        );
        needsPhoneCancel = false;
      }
      Map<dynamic, dynamic>? raw;
      if (glassesMicStarted) {
        raw = await BleManager.invokeMethod<Map<dynamic, dynamic>>(
          'stopGlassesCaptureToTemp',
          {'preserveLc3': true},
        );
        needsCancel = false;
      }
      final endedAt = DateTime.now().toUtc();
      if (needsExit) {
        await _releaseMicStream();
        needsExit = false;
      }

      if (_captureGlassesDebugAudio && raw?['success'] != true) {
        AppLog.error(
          '${DateTime.now()} glasses mic temp capture failed -> $raw',
          tag: 'ContextScout',
        );
      }

      final filePath = (raw?['localPath'] as String?) ?? '';
      final phoneFilePath = (phoneRaw?['localPath'] as String?) ?? '';
      final phoneHadSpeech = phoneRaw?['hasSpeech'] == true;
      final phoneEndpointReason = phoneRaw?['endpointReason'] as String?;
      if (phoneFilePath.isNotEmpty &&
          filePath.isEmpty &&
          !phoneHadSpeech &&
          phoneEndpointReason == 'no_speech') {
        unawaited(_deleteFile(phoneFilePath));
        return null;
      }
      final uploadFilePath =
          phoneFilePath.isNotEmpty ? phoneFilePath : filePath;
      if (uploadFilePath.isEmpty) {
        return null;
      }
      if (phoneFilePath.isNotEmpty && filePath.isNotEmpty) {
        unawaited(_deleteFile(filePath));
      }
      final usingPhoneFallback = phoneFilePath.isNotEmpty;

      return _CapturedAudio(
        filePath: uploadFilePath,
        debugLc3FilePath: raw?['lc3LocalPath'] as String?,
        debugLc3FileName: raw?['lc3FileName'] as String?,
        startedAt: startedAt,
        endedAt: endedAt,
        metadata: {
          ...(metadataBuilder?.call() ??
              const <String, Object?>{
                'active_display_state': 'unknown',
              }),
          'audio_source':
              usingPhoneFallback ? 'phone_mic_fallback' : 'glasses_mic_lc3',
          if (phoneRaw?['pcmBytes'] != null)
            'phone_mic_pcm_bytes': phoneRaw?['pcmBytes'],
          if (phoneRaw?['durationMs'] != null)
            'phone_mic_capture_duration_ms': phoneRaw?['durationMs'],
          if (phoneRaw?['endpointReason'] != null)
            'phone_mic_endpoint_reason': phoneRaw?['endpointReason'],
          if (phoneRaw?['hasSpeech'] != null)
            'phone_mic_has_speech': phoneRaw?['hasSpeech'],
          if (phoneRaw?['speechFrames'] != null)
            'phone_mic_speech_frames': phoneRaw?['speechFrames'],
          if (phoneRaw?['totalFrames'] != null)
            'phone_mic_total_frames': phoneRaw?['totalFrames'],
          if (phoneRaw?['lastRmsDbfs'] != null)
            'phone_mic_last_rms_dbfs': phoneRaw?['lastRmsDbfs'],
          if (phoneRaw?['peakDbfs'] != null)
            'phone_mic_peak_dbfs': phoneRaw?['peakDbfs'],
          if (raw?['lc3Bytes'] != null) 'native_lc3_bytes': raw?['lc3Bytes'],
          if (raw?['pcmBytes'] != null) 'native_pcm_bytes': raw?['pcmBytes'],
          if (raw?['durationMs'] != null)
            'native_capture_duration_ms': raw?['durationMs'],
        },
      );
    } finally {
      if (needsCancel) {
        await _cancelCapture();
      }
      if (needsPhoneCancel) {
        await _cancelPhoneCapture();
      }
      if (needsExit) {
        await _releaseMicStream();
      }
    }
  }

  void _enqueueCapture(_CapturedAudio capture) {
    _pendingCaptures.add(capture);
    while (_pendingCaptures.length > _maxPendingCaptures) {
      final dropped = _pendingCaptures.removeAt(0);
      unawaited(_deleteFile(dropped.filePath));
      AppLog.error(
        '${DateTime.now()} dropped stale glasses mic capture',
        tag: 'ContextScout',
      );
    }
    if (!_uploadLoopActive) {
      unawaited(_uploadLoop());
    }
  }

  Future<void> _uploadLoop() async {
    _uploadLoopActive = true;
    try {
      while (_pendingCaptures.isNotEmpty) {
        final capture = _pendingCaptures.removeAt(0);
        try {
          final stats = await _analyzeWavForSpeech(capture.filePath);
          final audioSource = capture.metadata['audio_source'] as String?;
          final phoneEndpointVadPassed = audioSource == _phoneMicAudioSource;
          if (!stats.hasSpeech) {
            AppLog.info(
              '${DateTime.now()} dropped silent context audio chunk rms=${stats.rmsDbfs.toStringAsFixed(1)}dB speechFrames=${stats.speechFrames}/${stats.totalFrames}',
              tag: 'ContextScout',
            );
            continue;
          }
          final uploadSeq = ++_seq;
          final upload = _EncodedAudio.wavFallback(capture.filePath);
          final ok = await _audioUploadService.upload(
            ContextAudioChunk(
              deviceId: deviceId,
              chunkId:
                  'glasses-audio-${capture.endedAt.microsecondsSinceEpoch}',
              seq: uploadSeq,
              startedAt: capture.startedAt,
              endedAt: capture.endedAt,
              filePath: upload.filePath,
              fileName: upload.fileName,
              mimeType: upload.mimeType,
              metadata: {
                ...capture.metadata,
                'audio_encoding': upload.encoding,
                'audio_bitrate': upload.bitrate,
                'audio_bytes': upload.sizeBytes,
                'raw_audio_bytes': stats.fileBytes,
                'vad_rms_dbfs': stats.rmsDbfs,
                'vad_peak_dbfs': stats.peakDbfs,
                'vad_speech_frame_ratio': stats.speechFrameRatio,
                'local_vad_bypassed': false,
                'phone_endpoint_vad_passed': phoneEndpointVadPassed,
              },
              debugLc3FilePath: capture.debugLc3FilePath,
              debugLc3FileName: capture.debugLc3FileName,
            ),
          );
          if (!ok) {
            _backoffUpload();
          }
        } catch (e) {
          AppLog.error(
            '${DateTime.now()} glasses mic audio upload failed -> $e',
            tag: 'ContextScout',
          );
          _backoffUpload();
        } finally {
          await _deleteFile(capture.filePath);
          final debugLc3FilePath = capture.debugLc3FilePath;
          if (debugLc3FilePath != null) {
            await _deleteFile(debugLc3FilePath);
          }
        }
      }
    } finally {
      _uploadLoopActive = false;
      if (_running && _pendingCaptures.isNotEmpty) {
        unawaited(_uploadLoop());
      }
    }
  }

  Future<_WavSpeechStats> _analyzeWavForSpeech(String filePath) async {
    final bytes = await File(filePath).readAsBytes();
    if (bytes.length < 44) {
      return _WavSpeechStats.unknown(bytes.length);
    }
    final dataOffset = _findAscii(bytes, 'data');
    if (dataOffset < 0 || dataOffset + 8 > bytes.length) {
      return _WavSpeechStats.unknown(bytes.length);
    }
    final byteData = ByteData.sublistView(bytes);
    final dataSize = byteData.getUint32(dataOffset + 4, Endian.little);
    final pcmStart = dataOffset + 8;
    final pcmEnd = math.min(bytes.length, pcmStart + dataSize);
    final sampleCount = ((pcmEnd - pcmStart) / 2).floor();
    if (sampleCount <= 0) {
      return _WavSpeechStats.silent(bytes.length);
    }

    var sumSquares = 0.0;
    var peak = 0.0;
    var speechFrames = 0;
    var totalFrames = 0;
    const frameSamples = 480; // 30 ms at 16 kHz.
    for (var offset = pcmStart;
        offset + 1 < pcmEnd;
        offset += frameSamples * 2) {
      final frameEnd = math.min(pcmEnd, offset + frameSamples * 2);
      var frameSquares = 0.0;
      var frameSamplesRead = 0;
      for (var cursor = offset; cursor + 1 < frameEnd; cursor += 2) {
        final sample = byteData.getInt16(cursor, Endian.little) / 32768.0;
        final absSample = sample.abs();
        peak = math.max(peak, absSample);
        sumSquares += sample * sample;
        frameSquares += sample * sample;
        frameSamplesRead++;
      }
      if (frameSamplesRead == 0) {
        continue;
      }
      totalFrames++;
      final frameRms = math.sqrt(frameSquares / frameSamplesRead);
      if (_dbfs(frameRms) > _speechFrameDbThreshold) {
        speechFrames++;
      }
    }
    final rms = math.sqrt(sumSquares / sampleCount);
    final speechRatio = totalFrames == 0 ? 0.0 : speechFrames / totalFrames;
    final hasSpeech =
        speechFrames >= _speechMinFrames && speechRatio >= _speechMinFrameRatio;
    return _WavSpeechStats(
      hasSpeech: hasSpeech,
      fileBytes: bytes.length,
      rmsDbfs: _dbfs(rms),
      peakDbfs: _dbfs(peak),
      speechFrames: speechFrames,
      totalFrames: totalFrames,
      speechFrameRatio: speechRatio,
    );
  }

  int _findAscii(Uint8List bytes, String value) {
    final pattern = value.codeUnits;
    for (var i = 0; i <= bytes.length - pattern.length; i++) {
      var matched = true;
      for (var j = 0; j < pattern.length; j++) {
        if (bytes[i + j] != pattern[j]) {
          matched = false;
          break;
        }
      }
      if (matched) {
        return i;
      }
    }
    return -1;
  }

  double _dbfs(double amplitude) {
    if (amplitude <= 0) {
      return -120;
    }
    return 20 * math.log(amplitude) / math.ln10;
  }

  void _backoffUpload() {
    _uploadBackoffUntil = DateTime.now().toUtc().add(retryDelay);
  }

  Future<void> _sleep(Duration duration) async {
    if (duration <= Duration.zero) {
      return;
    }
    await Future<void>.delayed(duration);
  }

  Future<void> _waitForPhoneMicEndpoint(
    Duration maxDuration,
    int captureGeneration,
  ) async {
    final deadline = DateTime.now().toUtc().add(maxDuration);
    while (_running &&
        captureGeneration == _captureCancelGeneration &&
        DateTime.now().toUtc().isBefore(deadline)) {
      try {
        final state = await BleManager.invokeMethod<Map<dynamic, dynamic>>(
          'getPhoneMicCaptureState',
        );
        if (state?['endpointReached'] == true) {
          return;
        }
      } catch (e) {
        AppLog.error(
          '${DateTime.now()} phone mic endpoint poll failed -> $e',
          tag: 'ContextScout',
        );
        await _sleep(maxDuration);
        return;
      }
      await _sleep(_phoneMicEndpointPollDelay);
    }
  }

  Future<void> _cancelCapture() async {
    try {
      await BleManager.invokeMethod('cancelGlassesCapture');
    } catch (e) {
      AppLog.error(
        '${DateTime.now()} cancel glasses mic capture failed -> $e',
        tag: 'ContextScout',
      );
    }
  }

  Future<void> _cancelPhoneCapture() async {
    try {
      await BleManager.invokeMethod('cancelPhoneMicCapture');
    } catch (e) {
      AppLog.error(
        '${DateTime.now()} cancel phone mic capture failed -> $e',
        tag: 'ContextScout',
      );
    }
  }

  Future<void> _releaseMicStream() async {
    try {
      await Proto.exit();
    } catch (e) {
      AppLog.error(
        '${DateTime.now()} release glasses mic stream failed -> $e',
        tag: 'ContextScout',
      );
    }
  }

  Future<void> _deletePendingCaptures() async {
    while (_pendingCaptures.isNotEmpty) {
      final capture = _pendingCaptures.removeAt(0);
      await _deleteFile(capture.filePath);
      final debugLc3FilePath = capture.debugLc3FilePath;
      if (debugLc3FilePath != null) {
        await _deleteFile(debugLc3FilePath);
      }
    }
  }

  Future<void> _deleteFile(String filePath) async {
    try {
      final file = File(filePath);
      if (await file.exists()) {
        await file.delete();
      }
    } catch (e) {
      AppLog.error(
        '${DateTime.now()} delete glasses mic temp file failed -> $e',
        tag: 'ContextScout',
      );
    }
  }
}

class _CapturedAudio {
  const _CapturedAudio({
    required this.filePath,
    this.debugLc3FilePath,
    this.debugLc3FileName,
    required this.startedAt,
    required this.endedAt,
    required this.metadata,
  });

  final String filePath;
  final String? debugLc3FilePath;
  final String? debugLc3FileName;
  final DateTime startedAt;
  final DateTime endedAt;
  final Map<String, Object?> metadata;
}

class _EncodedAudio {
  const _EncodedAudio({
    required this.filePath,
    required this.fileName,
    required this.mimeType,
    required this.encoding,
    required this.bitrate,
    required this.sizeBytes,
  });

  factory _EncodedAudio.wavFallback(String filePath) {
    return _EncodedAudio(
      filePath: filePath,
      fileName: 'context_audio.wav',
      mimeType: 'audio/wav',
      encoding: 'wav_pcm',
      bitrate: null,
      sizeBytes: null,
    );
  }

  final String filePath;
  final String fileName;
  final String mimeType;
  final String encoding;
  final int? bitrate;
  final int? sizeBytes;
}

class _WavSpeechStats {
  const _WavSpeechStats({
    required this.hasSpeech,
    required this.fileBytes,
    required this.rmsDbfs,
    required this.peakDbfs,
    required this.speechFrames,
    required this.totalFrames,
    required this.speechFrameRatio,
  });

  factory _WavSpeechStats.unknown(int fileBytes) {
    return _WavSpeechStats(
      hasSpeech: true,
      fileBytes: fileBytes,
      rmsDbfs: -120,
      peakDbfs: -120,
      speechFrames: 1,
      totalFrames: 1,
      speechFrameRatio: 1,
    );
  }

  factory _WavSpeechStats.silent(int fileBytes) {
    return _WavSpeechStats(
      hasSpeech: false,
      fileBytes: fileBytes,
      rmsDbfs: -120,
      peakDbfs: -120,
      speechFrames: 0,
      totalFrames: 0,
      speechFrameRatio: 0,
    );
  }

  final bool hasSpeech;
  final int fileBytes;
  final double rmsDbfs;
  final double peakDbfs;
  final int speechFrames;
  final int totalFrames;
  final double speechFrameRatio;
}
