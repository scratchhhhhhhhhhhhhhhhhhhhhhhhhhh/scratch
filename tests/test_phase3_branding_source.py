import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('extract_source', ROOT / 'guest-os/tools/extract_branding_source.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def tooling():
    debugfs = shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
    mkfs = shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
    return (debugfs, mkfs) if debugfs and mkfs else (None, None)


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.debugfs, self.mkfs = tooling()
        if not self.debugfs:
            self.skipTest('ext4 tooling unavailable')
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def image(self, name, files):
        tree = self.root / (name + '-tree')
        for relative, data in files.items():
            target = tree / relative.lstrip('/')
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        image = self.root / (name + '.img')
        image.write_bytes(bytes(16 * 1024 * 1024))
        subprocess.run([self.mkfs, '-q', '-F', '-d', str(tree), str(image)], check=True, capture_output=True)
        return image

    def test_maps_system_rooted_and_vendor_rooted_images(self):
        system = self.image('system', {
            '/build.prop': b'ro.build.version.sdk=30\n',
            '/etc/NOTICE.html.gz': b'\x1f\x8bnotice',
            '/media/bootanimation.zip': b'PK\x03\x04upstream',
        })
        vendor = self.image('vendor', {'/build.prop': b'ro.hardware.hwcomposer=waydroid\n'})
        report = m.extract(self.root / 'out', system, vendor)
        self.assertEqual(sorted(f['overlay'] for f in report['files']),
                         ['system/build.prop', 'system/etc/NOTICE.html.gz', 'vendor/build.prop'])
        self.assertEqual((self.root / 'out/system/build.prop').read_bytes(), b'ro.build.version.sdk=30\n')
        self.assertTrue(report['notice_present'])
        self.assertIn('system:system/default.prop', report['absent'])
        self.assertEqual(report['required_absent'], [])
        chosen = {f['overlay']: f['guest'] for f in report['files']}
        self.assertEqual(chosen['system/build.prop'], '/build.prop')
        self.assertTrue((self.root / 'out/branding-source.json').is_file())
        with self.assertRaises(FileExistsError):
            m.extract(self.root / 'out', system, vendor)

    def test_maps_android_rooted_images_under_system_and_vendor(self):
        system = self.image('system', {
            '/system/build.prop': b'ro.build.version.sdk=30\n',
            '/system/etc/NOTICE.html.gz': b'\x1f\x8bnotice',
            '/system/media/bootanimation.zip': b'PK\x03\x04upstream',
            '/init.rc': b'on boot\n',
        })
        vendor = self.image('vendor', {'/vendor/build.prop': b'ro.hardware.hwcomposer=waydroid\n'})
        report = m.extract(self.root / 'out', system, vendor)
        chosen = {f['overlay']: f['guest'] for f in report['files']}
        self.assertEqual(chosen['system/build.prop'], '/system/build.prop')
        self.assertEqual(chosen['vendor/build.prop'], '/vendor/build.prop')
        self.assertEqual(chosen['system/etc/NOTICE.html.gz'], '/system/etc/NOTICE.html.gz')
        self.assertTrue(report['notice_present'])
        self.assertNotIn('system/default.prop', chosen)

    def test_prefers_the_image_root_layout_when_both_exist(self):
        system = self.image('system', {
            '/build.prop': b'rooted\n',
            '/system/build.prop': b'nested\n',
        })
        vendor = self.image('vendor', {'/build.prop': b'v\n'})
        report = m.extract(self.root / 'out', system, vendor)
        self.assertEqual((self.root / 'out/system/build.prop').read_bytes(), b'nested\n'.replace(b'nested', b'nested'))
        chosen = {f['overlay']: f['guest'] for f in report['files']}
        self.assertEqual(chosen['system/build.prop'], '/system/build.prop')

    def test_follows_a_single_in_image_symlink_for_an_optional_file(self):
        system = self.image('system', {
            '/system/build.prop': b'ro.build.version.sdk=30\n',
            '/system/etc/prop.default': b'ro.secure=1\n',
        })
        subprocess.run([self.debugfs, '-w', '-R', 'symlink /system/default.prop /system/etc/prop.default',
                        str(system)], check=True, capture_output=True)
        vendor = self.image('vendor', {'/vendor/build.prop': b'v=1\n'})
        report = m.extract(self.root / 'out', system, vendor)
        chosen = {f['overlay']: (f['guest'], f['via_symlink']) for f in report['files']}
        self.assertEqual(chosen['system/default.prop'], ('/system/etc/prop.default', '/system/default.prop'))
        self.assertEqual((self.root / 'out/system/default.prop').read_bytes(), b'ro.secure=1\n')

    def test_refuses_a_system_image_without_build_prop_and_writes_no_tree(self):
        system = self.image('system', {'/etc/NOTICE.html.gz': b'x'})
        vendor = self.image('vendor', {'/build.prop': b'a=b\n'})
        with self.assertRaises(ValueError):
            m.extract(self.root / 'out', system, vendor)
        self.assertFalse((self.root / 'out').exists())

    def test_rejects_symlinked_images(self):
        real = self.image('system', {'/build.prop': b'a=b\n'})
        vendor = self.image('vendor', {'/build.prop': b'a=b\n'})
        link = self.root / 'link.img'
        link.symlink_to(real)
        with self.assertRaises(ValueError):
            m.extract(self.root / 'out', link, vendor)


if __name__ == '__main__':
    unittest.main()
