import 'package:even_companion/models/context_push.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('context push parses desktop payload', () {
    final push = ContextPush.fromJson({
      'push_id': 'p1',
      'created_at': '2026-05-20T20:15:40.000Z',
      'urgency': 3,
      'category': 'direct_question',
      'title': 'Context',
      'body': 'Restaurant was Nami Nori.',
      'display_mode': 'short_text',
      'ttl_seconds': 20,
      'requires_ack': true,
    });

    expect(push.pushId, 'p1');
    expect(push.urgency, 3);
    expect(push.body, contains('Nami Nori'));
    expect(push.requiresAck, isTrue);
  });

  test('context push ack serializes desktop schema', () {
    final ack = ContextPushAck(
      pushId: 'p1',
      status: 'displayed',
      displayedAt: DateTime.utc(2026, 5, 20, 20, 16),
    );

    expect(ack.toJson()['type'], 'push_ack');
    expect(ack.toJson()['push_id'], 'p1');
    expect(ack.toJson()['status'], 'displayed');
  });
}

