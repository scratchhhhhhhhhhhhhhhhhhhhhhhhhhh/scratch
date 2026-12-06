import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('crash_analysis', Path(__file__).resolve().parents[1] / 'guest-os/tools/analyze_android_crashes.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CrashAnalysisTests(unittest.TestCase):
    def test_preserves_context_and_counts_without_inventing_backtrace(self):
        text = "before\ninit: starting service 'vendor.hwcomposer-2-1'...\nfoo\ninit: Service 'vendor.hwcomposer-2-1' (pid 12) received signal 11\nafter\n"
        result = module.analyze(text, context=1, limit=1)
        self.assertEqual(result['categories']['composer_signal']['matches'], 1)
        self.assertEqual(result['categories']['composer_signal']['samples'][0]['excerpt'], "foo\ninit: Service 'vendor.hwcomposer-2-1' (pid 12) received signal 11\nafter")
        self.assertEqual(result['categories']['backtrace']['matches'], 0)
        self.assertEqual(result['categories']['wayland']['matches'], 0)
        self.assertIn('serial log only', result['scope'])

    def test_bounds(self):
        with self.assertRaises(ValueError):
            module.analyze('', context=-1)
        with self.assertRaises(ValueError):
            module.analyze('', limit=101)


if __name__ == '__main__':
    unittest.main()
