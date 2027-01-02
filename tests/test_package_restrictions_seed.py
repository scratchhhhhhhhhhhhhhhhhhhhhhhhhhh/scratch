import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import patch_services_jar as ext4
import seed_package_restrictions as seed


class PackageRestrictionsSeedTests(unittest.TestCase):
    def test_android_11_names_and_default_values(self):
        root = ET.fromstring(seed.render(['com.example.app', 'android']))
        self.assertEqual(root.tag, 'package-restrictions')
        self.assertEqual([x.attrib for x in root], [
            {'name': 'android', 'enabled': '0', 'inst': 'true', 'stopped': 'false'},
            {'name': 'com.example.app', 'enabled': '0', 'inst': 'true', 'stopped': 'false'}])
        for names in ([], ['bad name'], ['a', 'a'], ['a/b']):
            with self.assertRaises(ValueError): seed.render(names)

    def test_metadata_and_refusal_to_overwrite(self):
        mkfs = shutil.which('mkfs.ext4') or '/usr/sbin/mkfs.ext4'
        if not Path(mkfs).exists() or not Path(ext4.DEBUGFS).exists(): self.skipTest('ext4 tools unavailable')
        with tempfile.TemporaryDirectory() as td:
            image = Path(td) / 'data.img'
            with image.open('wb') as f: f.truncate(32 * 1024 * 1024)
            subprocess.run([mkfs, '-q', '-F', str(image)], check=True)
            for path in ('/data', '/data/system', '/data/system/users', '/data/system/users/0'):
                ext4._run_debugfs(image, 'mkdir ' + path, True)
            result = seed.install(image, ['android', 'com.example.app'])
            self.assertEqual(result['package_count'], 2)
            self.assertEqual(result['mode'], '0600')
            with self.assertRaises(ValueError): seed.install(image, ['android'])


if __name__ == '__main__': unittest.main()
