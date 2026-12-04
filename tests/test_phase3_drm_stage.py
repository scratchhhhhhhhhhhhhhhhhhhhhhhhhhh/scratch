import importlib.util
from pathlib import Path
import unittest
import os
import subprocess
import tempfile
import shutil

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
    def test_stages_synthetic_ext4_without_touching_source(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        binary=Path('/bin/true')
        if not debugfs or not mkfs or not binary.exists(): self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); tree=root/'tree'
            for path in ('lib64/hw','etc/init','bin'): (tree/path).mkdir(parents=True)
            (tree/'build.prop').write_text('ro.hardware.hwcomposer=waydroid\n')
            (tree/'lib64/hw/hwcomposer.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'bin/sh').write_bytes(binary.read_bytes())
            (tree/'etc/init/android.hardware.graphics.composer@2.1-service.rc').write_text('service dummy\n')
            source=root/'source.img'; source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            for guest in ('/build.prop','/lib64/hw/hwcomposer.waydroid.so','/bin/sh','/etc/init/android.hardware.graphics.composer@2.1-service.rc'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            original=m.sha(source); old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                result=m.stage(source,binary,root/'derived.img',root/'manifest.json',original,m.sha(binary))
                self.assertEqual(len(result['files']),5)
                self.assertEqual(m.sha(source),original)
                with self.assertRaises(FileExistsError): m.stage(source,binary,root/'derived.img',root/'manifest2.json',original,m.sha(binary))
            finally: os.environ['PATH']=old

    def test_requested_device_rules(self):
        self.assertIn(b'/dev/dri/card0 0660 system graphics',m.UEVENTD)
        self.assertIn(b'/dev/binder 0666 root root',m.UEVENTD)
        self.assertIn(b'/dev/input/event* 0660 system input',m.UEVENTD)

if __name__=='__main__': unittest.main()
