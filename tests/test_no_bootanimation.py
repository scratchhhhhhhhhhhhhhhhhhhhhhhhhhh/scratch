import sys
import shutil
import subprocess
import tempfile
from pathlib import Path
import unittest
sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import stage_no_bootanimation as stage
import stage_reference_drm_handover as handover

class NoBootAnimationTests(unittest.TestCase):
    def test_explicit_start_cannot_resolve_old_service_and_class_is_disabled(self):
        original = (b'on boot\n    start servicemanager\n\n'
                    b'service bootanim /system/bin/bootanimation\n    class core animation\n'
                    b'    user graphics\n\non property:service.bootanim.exit=1\n    stop bootanim\n')
        output = stage.disable(original)
        self.assertIn(b'service nexus-suppressed-bootanim /system/bin/bootanimation\n    disabled\n', output)
        self.assertNotIn(b'service bootanim /system/bin/bootanimation', output)
        self.assertIn(b'on property:service.bootanim.exit=1\n    stop bootanim', output)
        self.assertEqual(sum(m.group(1) == b'bootanim' for m in stage.SERVICE.finditer(output)), 0)
        with self.assertRaises(ValueError): stage.disable(output)
        with self.assertRaises(ValueError): stage.disable(original + original)
        with self.assertRaises(ValueError): stage.disable(b'service bootanim /other/binary\n')

    def test_existing_disabled_is_not_duplicated(self):
        output = stage.disable(b'service bootanim /system/bin/bootanimation\n    class core\n    disabled\n')
        self.assertEqual(output.count(b'    disabled\n'), 1)

    def test_ext4_stage_edits_only_the_service_and_requested_properties(self):
        mkfs = shutil.which('mkfs.ext4') or '/sbin/mkfs.ext4'
        debugfs = shutil.which('debugfs') or '/sbin/debugfs'
        if not Path(mkfs).exists() or not Path(debugfs).exists(): self.skipTest('ext4 tools unavailable')
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            system = root / 'system.img'
            vendor = root / 'vendor.img'
            for image in (system, vendor):
                with image.open('wb') as f: f.truncate(32 * 1024 * 1024)
                subprocess.run([mkfs, '-q', '-F', str(image)], check=True)
            rc = root / 'service.rc'; rc.write_bytes(b'service bootanim /system/bin/bootanimation\n    class core\n')
            prop = root / 'prop'; prop.write_bytes(b'ro.product.brand=EMU_BRAND\nkeep=1\n')
            for image, commands in ((system, ('mkdir /system', 'mkdir /system/etc', 'mkdir /system/etc/init', 'symlink /etc /system/etc',
                                               f'write {rc} /system/etc/init/bootanim.rc', f'write {prop} /system/build.prop')),
                                    (vendor, (f'write {prop} /build.prop',))):
                for command in commands: stage.ext4._run_debugfs(image, command, True)
            report = stage.stage(system, vendor, fresh_unencrypted_diagnostic=True)
            self.assertEqual(report['service_definitions_found'], 1)
            self.assertEqual(report['service_paths_found'], 2)
            self.assertTrue(report['fresh_unencrypted_diagnostic'])
            self.assertIn(b'ro.crypto.state=unencrypted\n', stage.read(system, '/system/build.prop'))
            self.assertIn(b'ro.crypto.type=none\n', stage.read(vendor, '/build.prop'))
            self.assertEqual(len(report['properties']), 2)
            self.assertIn(b'service nexus-suppressed-bootanim', stage.read(system, '/system/etc/init/bootanim.rc'))
            self.assertIn(b'ro.product.brand=Nexus\n', stage.read(system, '/system/build.prop'))
            # A lineage that already carries the suppression stages idempotently;
            # unknown service content still fails closed.
            second = stage.stage(system, vendor, fresh_unencrypted_diagnostic=True)
            self.assertIn('already suppressed', second['suppressed_service'])
            self.assertIn(b'service nexus-suppressed-bootanim', stage.read(system, '/system/etc/init/bootanim.rc'))
            other = root / 'other.rc'; other.write_bytes(b'service something-else /system/bin/other\n    class core\n')
            for command in ('rm /system/etc/init/bootanim.rc', f'write {other} /system/etc/init/bootanim.rc'):
                stage.ext4._run_debugfs(system, command, True)
            with self.assertRaises(ValueError): stage.stage(system, vendor)

    def test_properties_are_exact_and_nexus_branded(self):
        out = handover.rewrite_properties(b'ro.product.brand=EMU_BRAND\n', stage.PROPERTIES).decode()
        self.assertNotIn('EMU_BRAND', out)
        for name, value in stage.PROPERTIES.items():
            self.assertEqual(out.splitlines().count(name + '=' + value), 1)
        self.assertEqual(stage.PROPERTIES['debug.sf.nobootanimation'], '1')
        self.assertEqual(stage.PROPERTIES['ro.bootanim.disable'], '1')
        self.assertNotIn('ro.crypto.state', stage.PROPERTIES)
        self.assertEqual(stage.CRYPTO_PROPERTIES['ro.crypto.state'], 'unencrypted')

if __name__ == '__main__': unittest.main()
