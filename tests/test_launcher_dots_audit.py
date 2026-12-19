import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('dots', Path(__file__).resolve().parents[1] / 'guest-os/tools/audit_launcher_dots.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class LauncherDotsAuditTests(unittest.TestCase):
    def test_selects_only_relevant_class_and_method(self):
        lines = ("Class #1 -\nClass descriptor  : 'Lcom/android/launcher3/icons/DotRenderer;'\n"
                 "  name : '<init>'\n  invoke-static makeBitmap\n"
                 "  name : 'unrelated'\n  do not capture\n"
                 "Class #2 -\nClass descriptor  : 'Lother/SomeClass;'\n"
                 "  name : '<init>'\n  unrelated data\n").splitlines(keepends=True)
        result = module.selected_methods(lines)
        self.assertEqual(len(result), 1)
        self.assertIn('makeBitmap', result[0]['disassembly'])
        self.assertNotIn('unrelated', result[0]['disassembly'])
        self.assertIn('Lcom/android/systemui/keyguard/KeyguardService;', module.base.TARGETS)


if __name__ == '__main__':
    unittest.main()
