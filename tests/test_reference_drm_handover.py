import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import stage_reference_drm_handover as handover
import patch_services_jar as ext4

class ReferenceDrmHandoverTests(unittest.TestCase):
    def test_properties_are_exact_and_duplicates_fail(self):
        result = handover.rewrite_properties(b'other=1\ndebug.sf.hw=0\n').decode()
        for key, value in handover.DISPLAY.items():
            self.assertEqual(result.splitlines().count(key + '=' + value), 1)
        self.assertIn('ro.sensor.orientation=0', result.splitlines())
        self.assertIn('config.override_forced_orient=true', result.splitlines())
        with self.assertRaises(ValueError):
            handover.rewrite_properties(b'debug.sf.hw=0\ndebug.sf.hw=1\n')
        existing = b'debug.sf.hw=1\n'
        result = handover.rewrite_properties(existing, {'ro.surface_flinger.default_composition_pixel_format': '5'})
        self.assertEqual(result, existing + b'ro.surface_flinger.default_composition_pixel_format=5\n')

    def test_regular_file_replace_preserves_label_and_metadata(self):
        mkfs = shutil.which('mkfs.ext4') or '/usr/sbin/mkfs.ext4'
        if not Path(mkfs).exists() or not Path(ext4.DEBUGFS).exists(): self.skipTest('ext4 tools unavailable')
        with tempfile.TemporaryDirectory() as td:
            d = Path(td); image = d / 'disk'; image.touch()
            with image.open('r+b') as f: f.truncate(32 * 1024 * 1024)
            subprocess.run([mkfs, '-q', '-F', str(image)], check=True)
            p = d/'p'; p.write_bytes(b'other=1\ndebug.sf.hw=0\n')
            label = d/'label'; label.write_bytes(b'u:object_r:system_file:s0\x00')
            for command in (f'write {p} /build.prop', 'set_inode_field /build.prop mode 0100644',
                            'set_inode_field /build.prop uid 1000', 'set_inode_field /build.prop gid 1000',
                            f'ea_set -f {label} /build.prop security.selinux'):
                ext4._run_debugfs(image, command, True)
            report = handover.replace(image, '/build.prop', handover.rewrite_properties)
            self.assertEqual((report['uid'], report['gid']), ('1000', '1000'))
            self.assertEqual(ext4._kind(image, '/build.prop'), 'regular')
            out = d/'out'; ext4._run_debugfs(image, f'dump /build.prop {out}')
            self.assertIn(b'debug.sf.hw=1\n', out.read_bytes())
            self.assertIn(b'debug.sf.enable_hwc_vds=0\n', out.read_bytes())
            ext4._run_debugfs(image, f'write {p} /unlabeled.prop', True)
            handover.replace(image, '/unlabeled.prop', handover.rewrite_properties)
            self.assertNotIn('security.selinux', ext4._run_debugfs(image, 'ea_list /unlabeled.prop'))

if __name__ == '__main__': unittest.main()
