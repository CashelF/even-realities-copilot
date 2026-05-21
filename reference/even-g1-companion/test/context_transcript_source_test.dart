import 'dart:async';

import 'package:even_companion/services/context_transcript_source.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('manual debug transcript source emits normalized chunks after start',
      () async {
    final source = ManualDebugTranscriptSource(deviceId: 'phone-g1-main');
    await source.start();

    final nextChunk = source.chunks.first;
    source.submit('  Cashel,\nwhat was the name?  ');
    final chunk = await nextChunk;

    expect(chunk.deviceId, 'phone-g1-main');
    expect(chunk.text, 'Cashel, what was the name?');
    expect(chunk.source, 'manual_debug');
    expect(chunk.isFinal, isTrue);
  });

  test('manual debug transcript source ignores chunks while stopped', () async {
    final source = ManualDebugTranscriptSource(deviceId: 'phone-g1-main');
    source.submit('ignored');

    expect(
      source.chunks.timeout(const Duration(milliseconds: 20)).first,
      throwsA(isA<TimeoutException>()),
    );
  });
}
