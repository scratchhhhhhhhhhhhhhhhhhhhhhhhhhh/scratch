import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import audit_extract_properties as audit

class ExtractPropertyTests(unittest.TestCase):
    def test_all_expected_required(self):
        text = '\n'.join(k+'='+v for k,v in audit.EXPECTED.items())
        self.assertEqual(audit.check(text), audit.EXPECTED)
        with self.assertRaises(ValueError): audit.check(text.replace('dalvik.vm.dex2oat-minidebuginfo=false', 'dalvik.vm.dex2oat-minidebuginfo=true'))
        with self.assertRaises(ValueError): audit.check(text + '\npm.dexopt.boot=extract')
        with self.assertRaises(ValueError): audit.check('pm.dexopt.boot=extract')

if __name__ == '__main__': unittest.main()
