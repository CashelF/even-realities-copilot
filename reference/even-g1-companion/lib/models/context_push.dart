class ContextPush {
  const ContextPush({
    required this.pushId,
    required this.createdAt,
    required this.urgency,
    required this.category,
    required this.title,
    required this.body,
    required this.displayMode,
    required this.ttlSeconds,
    required this.requiresAck,
  });

  final String pushId;
  final DateTime createdAt;
  final int urgency;
  final String category;
  final String title;
  final String body;
  final String displayMode;
  final int ttlSeconds;
  final bool requiresAck;

  factory ContextPush.fromJson(Map<String, dynamic> json) {
    return ContextPush(
      pushId: json['push_id'] as String? ?? '',
      createdAt: DateTime.tryParse(json['created_at'] as String? ?? '') ??
          DateTime.now().toUtc(),
      urgency: (json['urgency'] as num?)?.toInt() ?? 0,
      category: json['category'] as String? ?? 'other',
      title: json['title'] as String? ?? 'Context',
      body: json['body'] as String? ?? '',
      displayMode: json['display_mode'] as String? ?? 'short_text',
      ttlSeconds: (json['ttl_seconds'] as num?)?.toInt() ?? 20,
      requiresAck: json['requires_ack'] as bool? ?? true,
    );
  }

  bool get isExpired {
    return DateTime.now().toUtc().difference(createdAt).inSeconds > ttlSeconds;
  }
}

class ContextPushAck {
  const ContextPushAck({
    required this.pushId,
    required this.status,
    this.displayedAt,
  });

  final String pushId;
  final String status;
  final DateTime? displayedAt;

  Map<String, Object?> toJson() {
    return {
      'type': 'push_ack',
      'push_id': pushId,
      'status': status,
      'displayed_at': displayedAt?.toUtc().toIso8601String(),
    };
  }
}

