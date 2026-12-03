import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('stage_drm',Path(__file__).resolve().parents[1]/'guest-os/tools/stage_drm_vendor.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class StageTests(unittest.TestCase):
    def test_property_update_preserves_other_lines_and_prevents_duplicates(self):
        out=m.properties(b'# original\nro.hardware.hwcomposer=waydroid\nother=1\n').decode()
        self.assertIn('# original\n',out)
        self.assertIn('ro.hardware.hwcomposer=drm\n',out)
        self.assertIn('other=1\n',out)
        self.assertEqual(out.count('ro.hardware.gralloc=gbm'),1)
        self.assertEqual(out.count('ro.hardware.egl=swiftshader'),1)
        with self.assertRaises(ValueError): m.properties(b'ro.hardware.egl=a\nro.hardware.egl=b\n')
        with self.assertRaises(ValueError): m.properties(b'bad\0text')
    def test_requested_device_rules(self):
        self.assertIn(b'/dev/dri/card0 0660 system graphics',m.UEVENTD)
        self.assertIn(b'/dev/binder 0666 root root',m.UEVENTD)
        self.assertIn(b'/dev/input/event* 0660 system input',m.UEVENTD)

if __name__=='__main__': unittest.main()
