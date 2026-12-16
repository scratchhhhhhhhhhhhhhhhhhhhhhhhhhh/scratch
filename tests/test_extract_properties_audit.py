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

    def test_optional_jit_is_explicit_and_unique(self):
        text = '\n'.join(k+'='+v for k,v in audit.EXPECTED.items())
        with self.assertRaises(ValueError): audit.check(text, require_jit=True)
        with self.assertRaises(ValueError): audit.check(text + '\ndalvik.vm.usejit=false', require_jit=True)
        with self.assertRaises(ValueError): audit.check(text + '\ndalvik.vm.usejit=true\ndalvik.vm.usejit=true', require_jit=True)
        self.assertEqual(audit.check(text + '\ndalvik.vm.usejit=true', require_jit=True)['dalvik.vm.usejit'], 'true')
        self.assertEqual(audit.check(text), audit.EXPECTED)

if __name__ == '__main__': unittest.main()
