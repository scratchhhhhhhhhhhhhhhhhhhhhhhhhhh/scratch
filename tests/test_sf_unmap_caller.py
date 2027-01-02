import importlib.util
from pathlib import Path
import sys
import unittest
TOOLS = Path(__file__).resolve().parents[1] / 'guest-os/tools'
sys.path.insert(0, str(TOOLS))
spec = importlib.util.spec_from_file_location('unmap_stage', TOOLS / 'stage_sf_unmap_caller.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class UnmapCallerStageTests(unittest.TestCase):
    def test_inject_is_exact_and_refuses_repeated_insertion(self):
        original = b'service surfaceflinger\n    ' + m.OLD + b'\n'
        result = m.inject(original)
        self.assertIn(m.NEW, result)
        with self.assertRaises(ValueError): m.inject(result)
        with self.assertRaises(ValueError): m.inject(b'not the expected service')
        with self.assertRaises(ValueError): m.inject(original + original)


if __name__ == '__main__':
    unittest.main()
