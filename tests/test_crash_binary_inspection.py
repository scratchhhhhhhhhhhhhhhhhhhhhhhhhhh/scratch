import importlib.util
from pathlib import Path
import tempfile
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'guest-os/tools'))
spec = importlib.util.spec_from_file_location('crash_binary', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_crash_binary.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CrashBinaryInspectionTests(unittest.TestCase):
    def test_exactly_one_rejects_missing_and_ambiguous(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(ValueError):
                module.exactly_one(root, 'disk-layout.json')
            first = root / 'disk-layout.json'
            first.write_text('{}')
            self.assertEqual(module.exactly_one(root, 'disk-layout.json'), first)
            (root / 'other').mkdir()
            (root / 'other' / 'disk-layout.json').write_text('{}')
            with self.assertRaises(ValueError):
                module.exactly_one(root, 'disk-layout.json')


if __name__ == '__main__':
    unittest.main()
