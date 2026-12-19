import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('bitmap_patch', Path(__file__).resolve().parents[1] / 'guest-os/tools/patch_launcher_software_bitmap.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class LauncherBitmapPatchTests(unittest.TestCase):
    def test_wrong_apk_fails_before_tools(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            apk = Path(d) / 'x.apk'
            apk.write_bytes(b'not a launcher')
            with self.assertRaisesRegex(ValueError, 'fingerprint'):
                module.build(apk, Path(d) / 'out', None, None, None, None, None)

    def test_prefix_switch_keeps_branch_and_noop_alignment(self):
        self.assertEqual(module.REPLACEMENT, bytes.fromhex('12000000'))
        self.assertEqual(module.EXPECTED[4:8], bytes.fromhex('39000700'))


if __name__ == '__main__':
    unittest.main()
