import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('audit', Path(__file__).resolve().parents[1] / 'guest-os/tools/audit_sf_client_format.py')
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


class SfClientFormatAuditTests(unittest.TestCase):
    def test_selects_only_named_function_bodies(self):
        text = ('0001 <android::RenderSurface::initialize()>:\n 01: mov $0x1\n'
                '0002 <unrelated()>:\n 02: ret\n'
                '0003 <android::RenderSurface::setBufferPixelFormat(int)>:\n 03: call\n')
        out = audit.select_functions(text)
        self.assertIn('mov $0x1', out)
        self.assertIn('03: call', out)
        self.assertNotIn('unrelated', out)
        self.assertIn('unknown', audit.select_functions('stripped'))


if __name__ == '__main__':
    unittest.main()
