import 'dart:async';

import 'package:even_companion/models/context_push.dart';
import 'package:even_companion/services/app_log.dart';
import 'package:even_companion/services/app_settings_store.dart';
import 'package:even_companion/services/companion_controller.dart';
import 'package:even_companion/services/context_scout_service.dart';
import 'package:even_companion/services/glance_service.dart';
import 'package:even_companion/services/proto.dart';
import 'package:even_companion/services/streaming_render_queue.dart';
import 'package:even_companion/services/text_service.dart';

abstract class ContextPushRendererPort {
  Future<ContextPushAck> render(ContextPush push);
}

class ContextPushRenderer implements ContextPushRendererPort {
  StreamingRenderQueue? _queue;
  Completer<void>? _drained;
  Timer? _clearTimer;

  bool get isDisplayVisible => _clearTimer != null || _queue != null;

  @override
  Future<ContextPushAck> render(ContextPush push) async {
    if (push.pushId.isEmpty || push.body.trim().isEmpty || push.isExpired) {
      return ContextPushAck(pushId: push.pushId, status: 'expired');
    }
    if (push.urgency < AppSettingsStore.get.contextMinimumUrgency) {
      return ContextPushAck(pushId: push.pushId, status: 'dismissed');
    }
    final suppressReason = _busySuppressionReason(push);
    if (suppressReason != null) {
      if (suppressReason == 'busy') {
        return _waitForIdleThenRender(push);
      }
      return ContextPushAck(pushId: push.pushId, status: 'dismissed');
    }

    try {
      await _renderNow(push);
      return ContextPushAck(
        pushId: push.pushId,
        status: 'displayed',
        displayedAt: DateTime.now().toUtc(),
      );
    } catch (e) {
      AppLog.error('${DateTime.now()} context render failed -> $e',
          tag: 'ContextScout');
      return ContextPushAck(pushId: push.pushId, status: 'failed');
    }
  }

  Future<void> close({bool clearDisplay = true}) async {
    final wasVisible =
        isDisplayVisible || ContextScoutService.get.isDisplayVisible;
    _clearTimer?.cancel();
    _clearTimer = null;
    _queue?.cancel();
    _queue = null;
    final drained = _drained;
    if (drained != null && !drained.isCompleted) {
      drained.complete();
    }
    _drained = null;
    ContextScoutService.get.markDisplayVisible(false);
    if (!wasVisible) {
      return;
    }
    await Proto.stopStreamingText(sendFinalFrame: false);
    await TextService.get.stopTextSendingByOS();
    if (clearDisplay) {
      await Proto.clearDisplay();
    }
  }

  Future<void> _renderNow(ContextPush push) async {
    final connected = await ContextScoutService.get.ensureGlassesTransport(
      timeout: const Duration(seconds: 8),
    );
    if (!connected) {
      throw StateError('glasses transport unavailable');
    }
    await ContextScoutService.get.pauseLiveCaptureForDisplay();
    await close(clearDisplay: false);
    final mode = _effectiveDisplayMode(push);
    ContextScoutService.get.markDisplayVisible(true);
    if (mode == 'streaming') {
      await _renderStreaming(push);
    } else {
      await _renderShort(push);
    }
    _clearTimer = Timer(Duration(seconds: push.ttlSeconds), () {
      unawaited(close());
    });
  }

  Future<ContextPushAck> _waitForIdleThenRender(ContextPush push) async {
    while (!push.isExpired) {
      await Future<void>.delayed(const Duration(seconds: 1));
      final suppressReason = _busySuppressionReason(push);
      if (suppressReason == null) {
        try {
          await _renderNow(push);
          return ContextPushAck(
            pushId: push.pushId,
            status: 'displayed',
            displayedAt: DateTime.now().toUtc(),
          );
        } catch (e) {
          AppLog.error('${DateTime.now()} queued context render failed -> $e',
              tag: 'ContextScout');
          return ContextPushAck(pushId: push.pushId, status: 'failed');
        }
      }
      if (suppressReason != 'busy') {
        return ContextPushAck(pushId: push.pushId, status: 'dismissed');
      }
    }
    return ContextPushAck(pushId: push.pushId, status: 'expired');
  }

  Future<void> _renderShort(ContextPush push) async {
    final text = _displayText(push);
    var displayed = await TextService.get.startSendText(text);
    if (!displayed &&
        await ContextScoutService.get.ensureGlassesTransport(
          timeout: const Duration(seconds: 6),
        )) {
      displayed = await TextService.get.startSendText(text);
    }
    if (!displayed) {
      throw StateError('short text render failed');
    }
  }

  Future<void> _renderStreaming(ContextPush push) async {
    await TextService.get.stopTextSendingByOS();
    await Proto.exit();
    await Proto.startStreamingText();
    _drained = Completer<void>();
    _queue = StreamingRenderQueue(
      sendLine: (line, text, {required isActive}) async {
        await Proto.sendStreamingLine(text, line: line, confirmed: false);
      },
      onDrained: () {
        final drained = _drained;
        if (drained != null && !drained.isCompleted) {
          drained.complete();
        }
      },
    );
    _queue!.appendText(_displayText(push));
    _queue!.markBackendComplete();
    await _drained!.future;
  }

  String _effectiveDisplayMode(ContextPush push) {
    final setting = AppSettingsStore.get.contextPushDisplayMode;
    if (setting == ContextPushDisplayMode.shortText) {
      return 'short_text';
    }
    if (setting == ContextPushDisplayMode.streaming) {
      return 'streaming';
    }
    if (push.displayMode == 'streaming' || push.body.length > 220) {
      return 'streaming';
    }
    return 'short_text';
  }

  String _displayText(ContextPush push) {
    final title = push.urgency >= 5 ? 'Heads up' : push.title;
    final body = push.body.length <= 500
        ? push.body
        : '${push.body.substring(0, 500).trimRight()}...';
    return '$title\n$body';
  }

  String? _busySuppressionReason(ContextPush push) {
    if (push.urgency >= 5) {
      return null;
    }
    final controller = CompanionController.get;
    if (AppSettingsStore.get.contextMuteNavigationActive &&
        controller.activeDisplayOwnerLabel == 'Navigate') {
      return 'navigation';
    }
    if (AppSettingsStore.get.contextMuteCallHudActive &&
        GlanceService.get.isCallHudVisible) {
      return 'call';
    }
    if (controller.hasActiveDisplay &&
        controller.activeDisplayOwnerLabel != 'Context') {
      return 'busy';
    }
    return null;
  }
}
