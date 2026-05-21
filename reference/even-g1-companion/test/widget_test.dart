import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

import 'package:even_companion/main.dart';

void main() {
  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
  });

  testWidgets('app renders companion home screen', (WidgetTester tester) async {
    await tester.pumpWidget(const EvenCompanionApp());

    expect(find.text('Even Companion'), findsWidgets);
    expect(find.text('Modes'), findsOneWidget);
    expect(find.byTooltip('Settings'), findsOneWidget);
  });
}
