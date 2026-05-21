# Context Scout Integration

Context Scout is the phone-side half of the local/private smart-glasses context
assistant.

## Added Files

- `lib/models/context_transcript_chunk.dart`
- `lib/models/context_push.dart`
- `lib/services/context_transcript_source.dart`
- `lib/services/context_uploader_service.dart`
- `lib/services/context_push_receiver_service.dart`
- `lib/services/context_push_renderer.dart`
- `lib/services/context_scout_service.dart`

## Existing Paths Reused

- Dual-BLE connection and reconnect health stay in `BleManager`.
- Short pushes use `TextService` / `Proto.sendEvenAIData` (`0x4E`).
- Longer pushes use `Proto.startStreamingText`, `Proto.sendStreamingLine`, and
  `StreamingRenderQueue` (`0x52` plus `0x53` keepalive).
- Active display checks go through `CompanionController.hasActiveDisplay`.
- `F5 00` close gestures close a visible Context Scout push before falling back
  to the current companion mode.

## Transcript Sources

`TranscriptSource` is the stable seam:

```dart
abstract class TranscriptSource {
  Stream<ContextTranscriptChunk> get chunks;
  Future<void> start();
  Future<void> stop();
}
```

`ManualDebugTranscriptSource` is wired to Settings for immediate testing.
`ExistingPhoneTranscriptSource.addChunk(...)` is the adapter entry point for the
real phone transcription component.

## Push Rendering

The desktop remains the decision source. The phone only uploads transcript
chunks, receives push events, checks active display state, renders, and sends
acks.

Non-urgent pushes are suppressed while navigation or the call HUD is active when
the matching settings are enabled. Other busy display states queue one pending
push and retry when idle. Urgency 5 bypasses those local busy checks.

