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

    def test_optional_background_dexopt_settings(self):
        text = '\n'.join(k+'='+v for k,v in audit.EXPECTED.items())
        with self.assertRaises(ValueError): audit.check(text, require_bg_disabled=True)
        settings = '\npm.dexopt.disable_bg_dexopt=true\npm.dexopt.downgrade_after_inactive_days=0'
        self.assertEqual(audit.check(text + settings, require_bg_disabled=True)['pm.dexopt.disable_bg_dexopt'], 'true')
        with self.assertRaises(ValueError): audit.check(text + settings + '\npm.dexopt.disable_bg_dexopt=true', require_bg_disabled=True)
        with self.assertRaises(ValueError): audit.check(text + settings.replace('days=0', 'days=1'), require_bg_disabled=True)

if __name__ == '__main__': unittest.main()
