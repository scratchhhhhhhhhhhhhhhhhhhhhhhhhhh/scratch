import hashlib
import shutil
import subprocess
from unittest.mock import patch
import sys
import tempfile
from pathlib import Path
import unittest

sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import update_reference_home as update
import patch_services_jar as ext4

class ReferenceHomeUpdateTests(unittest.TestCase):
    def test_update_ext4_verifies_bytes_metadata_and_refuses_second_update(self):
        mkfs = shutil.which('mkfs.ext4') or '/usr/sbin/mkfs.ext4'
        debugfs = shutil.which('debugfs') or '/usr/sbin/debugfs'
        if not Path(mkfs).exists() or not Path(debugfs).exists():
            self.skipTest('ext4 tools unavailable')
        old = b'#!/system/bin/sh\necho original\n'
        with tempfile.TemporaryDirectory() as td:
            d = Path(td); image = d / 'vendor.img'; image.touch()
            with image.open('r+b') as f: f.truncate(32 * 1024 * 1024)
            subprocess.run([mkfs, '-q', '-F', str(image)], check=True)
            payload = d/'old'; payload.write_bytes(old)
            label = d/'label'; label.write_bytes(b'u:object_r:vendor_file:s0\x00')
            for cmd in ('mkdir /bin', f'write {payload} {update.PATH}',
                        f'set_inode_field {update.PATH} mode 0100755',
                        f'ea_set -f {label} {update.PATH} security.selinux'):
                ext4._run_debugfs(image, cmd, True)
            with patch.object(update, 'OLD_SHA', hashlib.sha256(old).hexdigest()):
                self.assertEqual(update.update(image)['old_sha256'], update.OLD_SHA)
                # A lineage vendor whose trigger already equals the currently
                # staged script is idempotent, not an error; unknown bytes still
                # fail closed.
                second = update.update(image)
                self.assertTrue(second.get('already_staged'))
                self.assertEqual(second['old_sha256'], hashlib.sha256(update.stage_drm_vendor.HOME_DIAG_SH).hexdigest())
                other = d/'other'; other.write_bytes(b'#!/system/bin/sh\necho other\n')
                for cmd in (f'rm {update.PATH}', f'write {other} {update.PATH}',
                            f'set_inode_field {update.PATH} mode 0100755',
                            f'ea_set -f {label} {update.PATH} security.selinux'):
                    ext4._run_debugfs(image, cmd, True)
                with self.assertRaises(ValueError): update.update(image)

if __name__ == '__main__': unittest.main()
