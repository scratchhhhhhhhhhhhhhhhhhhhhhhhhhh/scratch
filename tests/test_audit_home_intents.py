import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('audit_home', Path(__file__).resolve().parents[1] / 'guest-os/tools/audit_home_intents.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class HomeAuditTests(unittest.TestCase):
    def test_home_filter_is_scoped_to_same_activity_and_filter(self):
        report = m.audit('''E: manifest (line=1)
  A: package="com.android.launcher3" (Raw: "com.android.launcher3")
  E: application (line=2)
    E: activity (line=3)
      A: android:name(0x01010003)=".uioverrides.QuickstepLauncher"
      E: intent-filter (line=4)
        E: action (line=5)
          A: android:name(0x01010003)="android.intent.action.MAIN"
        E: category (line=6)
          A: android:name(0x01010003)="android.intent.category.HOME"
        E: category (line=7)
          A: android:name(0x01010003)="android.intent.category.DEFAULT"
    E: activity (line=8)
      A: android:name(0x01010003)=".Other"
      E: intent-filter (line=9)
        E: category (line=10)
          A: android:name(0x01010003)="android.intent.category.LAUNCHER"
''')
        self.assertEqual(report['package'], 'com.android.launcher3')
        self.assertEqual(report['home_filters'], [{'component': '.uioverrides.QuickstepLauncher',
                                                   'kind': 'activity', 'main': True, 'default': True}])


if __name__ == '__main__':
    unittest.main()
