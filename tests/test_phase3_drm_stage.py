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
    def test_gralloc_is_staged_with_the_foreign_composer(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        binary=Path('/bin/true')
        if not debugfs or not mkfs or not binary.exists(): self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            for path in ('lib64/hw','etc/init','bin','etc/vintf'): (tree/path).mkdir(parents=True)
            (tree/'build.prop').write_text('ro.hardware.hwcomposer=waydroid\n')
            (tree/'lib64/hw/hwcomposer.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'lib64/hw/gralloc.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'lib64/hw/gralloc.gbm.so').write_bytes(binary.read_bytes())
            (tree/'bin/sh').write_bytes(binary.read_bytes())
            (tree/'etc/init/android.hardware.graphics.composer@2.1-service.rc').write_text('service dummy\n')
            (tree/'etc/vintf/manifest.xml').write_text('<manifest><hal><name>vendor.waydroid.display</name></hal></manifest>\n')
            source=root/'source.img';source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            for guest in ('/build.prop','/lib64/hw/hwcomposer.waydroid.so','/lib64/hw/gralloc.waydroid.so',
                          '/lib64/hw/gralloc.gbm.so','/bin/sh',
                          '/etc/init/android.hardware.graphics.composer@2.1-service.rc',
                          '/etc/vintf/manifest.xml'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            composer=root/'hwcomposer.drm.so'; composer.write_bytes(binary.read_bytes())
            gralloc=root/'gralloc.gbm.so'; gralloc.write_bytes(b'/bin/false' and binary.read_bytes())
            old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                result=m.stage(source,composer,root/'derived.img',root/'manifest.json',
                               m.sha(source),m.sha(composer),str(gralloc),m.sha(gralloc))
                targets=[f['target'] for f in result['files']]
                self.assertIn('/lib64/hw/hwcomposer.drm.so',targets)
                self.assertIn('/lib64/hw/gralloc.gbm.so',targets)
                self.assertEqual(result['foreign_gralloc_sha256'],m.sha(gralloc))
                with self.assertRaises(ValueError):
                    m.stage(source,composer,root/'other.img',root/'other.json',
                            m.sha(source),m.sha(composer),gralloc,'0'*64)
            finally: os.environ['PATH']=old

    def test_zygote64_rc_is_derived_from_the_dual_runtime_file(self):
        source = (b'service zygote /system/bin/app_process64 -Xzygote /system/bin --zygote'
                  b' --start-system-server\\\n    --socket-name=zygote\n    class main\n'
                  b'    socket zygote stream 660 root system\n'
                  b'    writepid /dev/cpuset/foreground/tasks\n'
                  b'\n'
                  b'service zygote_secondary /system/bin/app_process32 -Xzygote /system/bin'
                  b' --zygote --socket-name=zygote_secondary\n    class main\n'
                  b'    socket zygote_secondary stream 660 root system\n'
                  b'    writepid /dev/cpuset/foreground/tasks\n')
        out = m.split_zygote64_rc(source)
        self.assertIn(b'app_process64', out)
        self.assertIn(b'socket zygote stream 660 root system', out)
        self.assertIn(b'--socket-name=zygote', out)
        self.assertNotIn(b'app_process32', out)
        self.assertNotIn(b'zygote_secondary', out)
        self.assertIn(b'writepid /dev/cpuset/foreground/tasks', out)
        # A dropped continuation would silently change the service's argv.
        with self.assertRaises(ValueError):
            m.split_zygote64_rc(source.replace(b'--start-system-server\\\n',
                                               b'--start-system-server\n'))
        # A file that already defines `zygote` is not a dual-runtime file.
        with self.assertRaises(ValueError):
            m.split_zygote64_rc(source.replace(b'app_process64 ', b'app_process64 ', 1)
                                + b'service zygote64 /system/bin/app_process64\n')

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
            (tree/'etc/vintf').mkdir()
            (tree/'etc/vintf/manifest.xml').write_text(
                '<manifest version="1.0">' + ''.join(
                    f'<hal format="hidl"><name>vendor.waydroid.{name}</name>'
                    f'<version>1.0</version><interface><name>I</name>'
                    f'<instance>default</instance></interface></hal>'
                    for name in ('display','task','window','clipboard'))
                + '<hal><name>android.hardware.audio</name></hal></manifest>\n')
            (tree/'etc/init/init.waydroid.rc').write_text(
                'service vendor.hwcomposer-2-1 /vendor/bin/hw/android.hardware.graphics.composer@2.1-service'
                ' --desktop_file_hint=Waydroid.desktop\n    override\n    class hal animation\n'
                '    user host\n    group system graphics drmrpc\n    capabilities SYS_NICE\n'
                '    onrestart restart surfaceflinger\n')
            source=root/'source.img'; source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            for guest in ('/build.prop','/lib64/hw/hwcomposer.waydroid.so','/bin/sh','/etc/init/android.hardware.graphics.composer@2.1-service.rc','/etc/vintf/manifest.xml','/etc/init/init.waydroid.rc'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            original=m.sha(source); old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                result=m.stage(source,binary,root/'derived.img',root/'manifest.json',original,m.sha(binary))
                self.assertEqual(len(result['files']),7)
                self.assertEqual(m.sha(source),original)
                with self.assertRaises(FileExistsError): m.stage(source,binary,root/'derived.img',root/'manifest2.json',original,m.sha(binary))
            finally: os.environ['PATH']=old

    def test_vintf_waydroid_hals_are_stripped_without_touching_others(self):
        block=lambda name:(b'<hal format="hidl"><name>vendor.waydroid.'+name+
                            b'</name><version>1.0</version></hal>')
        data=(b'<manifest version="1.0">'+b''.join(block(n) for n in (b'display',b'task',b'window',b'clipboard'))+
              b'<hal><name>android.hardware.audio</name></hal></manifest>')
        out=m.strip_waydroid_hals(data)
        self.assertNotIn(b'vendor.waydroid.',out)
        self.assertIn(b'<name>android.hardware.audio</name>',out)
        self.assertTrue(out.startswith(b'<manifest version="1.0">'))
        # Any count is accepted and reported; a manifest with none is an error.
        removed=[]
        partial=m.strip_waydroid_hals(b'<manifest>'+block(b'display')+b'<hal><name>android.hardware.audio</name></hal></manifest>',removed)
        self.assertNotIn(b'vendor.waydroid.',partial)
        self.assertEqual(removed,['<name>vendor.waydroid.display</name>'])
        three=b'<manifest>'+b''.join(block(n) for n in (b'display',b'task',b'window'))+b'</manifest>'
        self.assertEqual(m.strip_waydroid_hals(three).count(b'<hal'),0)
        with self.assertRaises(ValueError): m.strip_waydroid_hals(b'<manifest><hal><name>android.hardware.audio</name></hal></manifest>')
    def test_composer_service_drops_waydroid_desktop_hint_and_host_user(self):
        rc=(b'on post-fs-data\n    mkdir /data/x\n\n'
            b'service vendor.hwcomposer-2-1 /vendor/bin/hw/android.hardware.graphics.composer@2.1-service'
            b' --desktop_file_hint=Waydroid.desktop\n    override\n    class hal animation\n'
            b'    user host\n    group system graphics drmrpc\n    capabilities SYS_NICE\n'
            b'    onrestart restart surfaceflinger\n\nservice other /bin/true\n    user host\n')
        out=m.rewrite_composer_service(rc)
        self.assertNotIn(b'--desktop_file_hint',out)
        self.assertIn(b'    user system\n',out)
        self.assertIn(b'    capabilities SYS_NICE\n',out)
        self.assertIn(b'on post-fs-data\n    mkdir /data/x\n',out)
        self.assertIn(b'service other /bin/true\n    user host\n',out)
        self.assertEqual(out.count(b'service vendor.hwcomposer-2-1'),1)
        with self.assertRaises(ValueError): m.rewrite_composer_service(b'service vendor.hwcomposer-2-1 /bin/x\n    user host\n')
        with self.assertRaises(ValueError): m.rewrite_composer_service(
            b'service vendor.hwcomposer-2-1 /bin/x\n    user system\n')
    def test_lcd_density_is_pinned_for_framework_boot(self):
        out=m.properties(b'ro.hardware.hwcomposer=waydroid\n').decode()
        self.assertIn('ro.sf.lcd_density=160\n',out)

    def test_symlinked_build_prop_is_followed_not_replaced(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        binary=Path('/bin/true')
        if not debugfs or not mkfs or not binary.exists(): self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            for path in ('lib64/hw','etc/init','bin','etc/vintf'): (tree/path).mkdir(parents=True)
            (tree/'system-build.prop').write_text('ro.hardware.hwcomposer=waydroid\n')
            (tree/'lib64/hw/hwcomposer.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'bin/sh').write_bytes(binary.read_bytes())
            (tree/'etc/init/android.hardware.graphics.composer@2.1-service.rc').write_text('service dummy\n')
            (tree/'etc/vintf/manifest.xml').write_text('<manifest>'+''.join(
                f'<hal><name>vendor.waydroid.{n}</name></hal>' for n in ('display','task','window','clipboard'))+'</manifest>\n')
            (tree/'etc/init/init.waydroid.rc').write_text(
                'service vendor.hwcomposer-2-1 /vendor/bin/hw/android.hardware.graphics.composer@2.1-service'
                ' --desktop_file_hint=Waydroid.desktop\n    user host\n    group system graphics drmrpc\n'
                '    capabilities SYS_NICE\n')
            source=root/'source.img';source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            subprocess.run([debugfs,'-w','-R','symlink /build.prop /system-build.prop',str(source)],check=True,capture_output=True)
            for guest in ('/system-build.prop','/lib64/hw/hwcomposer.waydroid.so','/bin/sh',
                          '/etc/init/android.hardware.graphics.composer@2.1-service.rc',
                          '/etc/vintf/manifest.xml','/etc/init/init.waydroid.rc'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            subprocess.run([debugfs,'-w','-R','ea_set /build.prop security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                result=m.stage(source,binary,root/'derived.img',root/'manifest.json',m.sha(source),m.sha(binary))
                self.assertEqual(result['skipped'][0]['path'],'/build.prop')
                targets=[f['target'] for f in result['files']]
                self.assertIn('/system-build.prop',targets)
                self.assertNotIn('/build.prop',targets)
                self.assertEqual(m.kind(root/'derived.img','/build.prop'),'symlink:/system-build.prop')
                dump=root/'prop.out'
                subprocess.run([debugfs,'-R',f'dump /system-build.prop {dump}',str(root/'derived.img')],check=True,capture_output=True)
                self.assertIn(b'ro.hardware.hwcomposer=drm',dump.read_bytes())
            finally: os.environ['PATH']=old

    def test_symlinked_waydroid_init_rc_is_rewritten_at_its_target(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        binary=Path('/bin/true')
        if not debugfs or not mkfs or not binary.exists(): self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            for path in ('lib64/hw','etc/init','bin','etc/vintf','vendor/etc/init/hw'): (tree/path).mkdir(parents=True)
            (tree/'build.prop').write_text('ro.hardware.hwcomposer=waydroid\n')
            (tree/'lib64/hw/hwcomposer.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'bin/sh').write_bytes(binary.read_bytes())
            (tree/'etc/init/android.hardware.graphics.composer@2.1-service.rc').write_text('service dummy\n')
            (tree/'etc/vintf/manifest.xml').write_text('<manifest>'+''.join(
                f'<hal><name>vendor.waydroid.{n}</name></hal>' for n in ('display','task','window','clipboard'))+'</manifest>\n')
            (tree/'vendor/etc/init/hw/init.waydroid.rc').write_text(
                'service vendor.hwcomposer-2-1 /vendor/bin/hw/android.hardware.graphics.composer@2.1-service'
                ' --desktop_file_hint=Waydroid.desktop\n    user host\n    group system graphics drmrpc\n'
                '    capabilities SYS_NICE\n')
            source=root/'source.img';source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            subprocess.run([debugfs,'-w','-R','symlink /etc/init/init.waydroid.rc /vendor/etc/init/hw/init.waydroid.rc',
                            str(source)],check=True,capture_output=True)
            for guest in ('/build.prop','/lib64/hw/hwcomposer.waydroid.so','/bin/sh',
                          '/etc/init/android.hardware.graphics.composer@2.1-service.rc','/etc/vintf/manifest.xml',
                          '/vendor/etc/init/hw/init.waydroid.rc','/etc/init/init.waydroid.rc'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                result=m.stage(source,binary,root/'derived.img',root/'manifest.json',m.sha(source),m.sha(binary))
                self.assertEqual(m.kind(root/'derived.img','/etc/init/init.waydroid.rc'),
                                 'symlink:/vendor/etc/init/hw/init.waydroid.rc')
                self.assertIn('/vendor/etc/init/hw/init.waydroid.rc',[f['target'] for f in result['files']])
                dump=root/'rc.out'
                subprocess.run([debugfs,'-R',f'dump /vendor/etc/init/hw/init.waydroid.rc {dump}',
                                str(root/'derived.img')],check=True,capture_output=True)
                text=dump.read_text()
                self.assertNotIn('--desktop_file_hint',text)
                self.assertIn('user system',text)
                self.assertIn('capabilities SYS_NICE',text)
            finally: os.environ['PATH']=old

    def test_absent_waydroid_init_rc_is_reported_not_required(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        binary=Path('/bin/true')
        if not debugfs or not mkfs or not binary.exists(): self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            for path in ('lib64/hw','etc/init','bin','etc/vintf'): (tree/path).mkdir(parents=True)
            (tree/'build.prop').write_text('ro.hardware.hwcomposer=waydroid\n')
            (tree/'lib64/hw/hwcomposer.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'bin/sh').write_bytes(binary.read_bytes())
            (tree/'etc/init/android.hardware.graphics.composer@2.1-service.rc').write_text('service dummy\n')
            (tree/'etc/vintf/manifest.xml').write_text('<manifest>'+''.join(
                f'<hal><name>vendor.waydroid.{n}</name></hal>' for n in ('display','task','window','clipboard'))+'</manifest>\n')
            source=root/'source.img';source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            for guest in ('/build.prop','/lib64/hw/hwcomposer.waydroid.so','/bin/sh',
                          '/etc/init/android.hardware.graphics.composer@2.1-service.rc','/etc/vintf/manifest.xml'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                result=m.stage(source,binary,root/'derived.img',root/'manifest.json',m.sha(source),m.sha(binary))
                skipped={item['path']:item['reason'] for item in result['skipped']}
                self.assertEqual(skipped['/etc/init/init.waydroid.rc'],'absent in this image')
                targets=[f['target'] for f in result['files']]
                self.assertIn('/etc/vintf/manifest.xml',targets)
                self.assertIn('/lib64/hw/hwcomposer.drm.so',targets)
            finally: os.environ['PATH']=old

    def test_guest_path_probe_follows_one_in_image_symlink(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        if not debugfs or not mkfs: self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            (tree/'etc').mkdir(parents=True)
            (tree/'etc/prop.default').write_text('ro.secure=1\n')
            image=root/'v.img';image.write_bytes(bytes(8*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(image)],check=True,capture_output=True)
            subprocess.run([debugfs,'-w','-R','symlink /default.prop /etc/prop.default',str(image)],check=True,capture_output=True)
            old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                self.assertEqual(m.resolve(image,'/default.prop'),('/etc/prop.default','/default.prop'))
                self.assertEqual(m.resolve(image,'/etc/prop.default'),('/etc/prop.default',None))
                self.assertIsNone(m.resolve(image,'/missing'))
            finally: os.environ['PATH']=old

    def test_requested_device_rules(self):
        self.assertIn(b'/dev/dri/card0 0660 system graphics',m.UEVENTD)
        self.assertIn(b'/dev/binder 0666 root root',m.UEVENTD)
        self.assertIn(b'/dev/input/event* 0660 system input',m.UEVENTD)

if __name__=='__main__': unittest.main()
