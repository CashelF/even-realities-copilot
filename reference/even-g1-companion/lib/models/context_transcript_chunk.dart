class ContextTranscriptChunk {
  const ContextTranscriptChunk({
    required this.deviceId,
    required this.chunkId,
    required this.seq,
    required this.startedAt,
    required this.endedAt,
    required this.text,
    this.sessionId,
    this.isFinal = true,
    this.confidence,
    this.source = 'phone_stt',
    this.speakerLabel,
    this.metadata = const {},
  });

  final String deviceId;
  final String? sessionId;
  final String chunkId;
  final int? seq;
  final DateTime startedAt;
  final DateTime endedAt;
  final String text;
  final bool isFinal;
  final double? confidence;
  final String source;
  final String? speakerLabel;
  final Map<String, Object?> metadata;

  Map<String, Object?> toJson() {
    return {
      'device_id': deviceId,
      'session_id': sessionId,
      'chunk_id': chunkId,
      'seq': seq,
      'started_at': startedAt.toUtc().toIso8601String(),
      'ended_at': endedAt.toUtc().toIso8601String(),
      'text': text,
      'is_final': isFinal,
      'confidence': confidence,
      'source': source,
      'speaker_label': speakerLabel,
      'metadata': metadata,
    };
  }

  static ContextTranscriptChunk debugText({
    required String deviceId,
    required String text,
    int? seq,
    String source = 'manual_debug',
    Map<String, Object?> metadata = const {},
  }) {
    final now = DateTime.now().toUtc();
    return ContextTranscriptChunk(
      deviceId: deviceId,
      chunkId: 'manual-${now.microsecondsSinceEpoch}',
      seq: seq ?? now.microsecondsSinceEpoch,
      startedAt: now.subtract(const Duration(seconds: 4)),
      endedAt: now,
      text: text,
      isFinal: true,
      confidence: 1,
      source: source,
      metadata: metadata,
    );
  }
}

