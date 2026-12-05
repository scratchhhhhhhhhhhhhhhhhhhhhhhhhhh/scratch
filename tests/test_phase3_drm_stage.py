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
            # A Waydroid HAL defined in its own script, not in init.waydroid.rc:
            # this is the shape that kept restarting on the real image.
            (tree/'system/etc/init').mkdir(parents=True)
            (tree/'system/etc/init/vendor.waydroid.task@1.0-service.rc').write_text(
                'service task-hal-1-0 /vendor/bin/hw/vendor.waydroid.task@1.0-service\n'
                '    class hal\n    user system\n    group system graphics\n')
            (tree/'etc/vintf/manifest.xml').write_text('<manifest><hal><name>vendor.waydroid.display</name></hal></manifest>\n')
            source=root/'source.img';source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            for guest in ('/build.prop','/lib64/hw/hwcomposer.waydroid.so','/lib64/hw/gralloc.waydroid.so',
                          '/lib64/hw/gralloc.gbm.so','/bin/sh',
                          '/system/etc/init/vendor.waydroid.task@1.0-service.rc',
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
                self.assertIn('task-hal-1-0',result['disabled_services'])
                dumped=root/'task.rc'
                subprocess.run([debugfs,'-R',f'dump /system/etc/init/vendor.waydroid.task@1.0-service.rc {dumped}',str(root/'derived.img')],check=True,capture_output=True)
                self.assertIn(b'    disabled\n',dumped.read_bytes())
                with self.assertRaises(ValueError):
                    m.stage(source,composer,root/'other.img',root/'other.json',
                            m.sha(source),m.sha(composer),gralloc,'0'*64)
            finally: os.environ['PATH']=old

    def test_container_hal_services_are_disabled_not_removed(self):
        sample = (b'service vendor.hwcomposer-2-1 /vendor/bin/hw/android.hardware.graphics'
                  b'.composer@2.1-service\n    override\n    class hal animation\n\n'
                  b'service vendor.waydroid.task@1.0-service /vendor/bin/hw/'
                  b'vendor.waydroid.task@1.0-service\n    class hal\n    user system\n\n'
                  b'on post-fs-data\n    start vendor.waydroid.task@1.0-service\n')
        out, names = m.disable_waydroid_services(sample)
        self.assertEqual(names, ['vendor.waydroid.task@1.0-service'])
        # The definition stays, so the image keeps its own service block; only
        # the start is suppressed, which is what stops the restart storm.
        self.assertIn(b'service vendor.waydroid.task@1.0-service', out)
        self.assertIn(b'    disabled\n', out)
        self.assertIn(b'    user system\n', out)
        self.assertIn(b'on post-fs-data', out)
        # The composer this experiment installs is never disabled.
        self.assertNotIn(b'    override\n    class hal animation\n    disabled', out)
        again, names_again = m.disable_waydroid_services(out)
        self.assertEqual(names_again, [])
        self.assertEqual(again, out)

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
    def test_declared_sensors_hal_is_dropped_because_its_service_cannot_run(self):
        # A declared-but-dead sensors HAL is worse than none: SensorDevice only
        # waits for one that the manifest declares, so SensorService never
        # connects and system_server's main thread blocks in nativeCreate until
        # the framework watchdog kills it.
        sensors=(b'<hal format="hidl"><name>android.hardware.sensors</name>'
                  b'<transport>hwbinder</transport><version>1.0</version>'
                  b'<interface><name>ISensors</name><instance>default</instance>'
                  b'</interface></hal>')
        keep=b'<hal format="hidl"><name>android.hardware.graphics.composer</name></hal>'
        data=b'<manifest version="1.0">'+sensors+keep+b'</manifest>'
        removed=[]
        out=m.drop_unserviceable_hals(data,removed)
        self.assertNotIn(b'android.hardware.sensors',out)
        self.assertIn(b'android.hardware.graphics.composer',out)
        self.assertEqual(removed,['<name>android.hardware.sensors</name>'])
        # Idempotent, and silent when there is nothing to drop.
        self.assertEqual(m.drop_unserviceable_hals(out),out)
        self.assertEqual(m.drop_unserviceable_hals(keep),keep)
        # A HAL that merely mentions sensors in another interface is untouched.
        other=b'<hal><name>android.hardware.audio</name><interface><name>ISensors</name></interface></hal>'
        self.assertEqual(m.drop_unserviceable_hals(other),other)
    def test_crashing_camera_provider_is_undeclared_and_disabled(self):
        # The camera provider exits with status 1 three seconds after start, so
        # cameraserver loops; it is undeclared like sensors and its service is
        # marked disabled in whichever init script defines it.
        man=(b'<manifest version="1.0">'
             b'<hal format="hidl"><name>android.hardware.camera.provider</name>'
             b'<version>2.4</version></hal>'
             b'<hal format="hidl"><name>android.hardware.camera.device</name></hal>'
             b'</manifest>')
        removed=[]
        out,found=m.drop_camera_hals(man,removed)
        self.assertNotIn(b'camera.provider',out)
        self.assertIn(b'camera.device',out)
        self.assertEqual(found,['<name>android.hardware.camera.provider</name>'])
        self.assertEqual(m.drop_camera_hals(out)[0],out)
        rc=(b'service vendor.camera-provider-2-4 /vendor/bin/hw/provider_64\n'
            b'    class hal\n    user cameraserver\n\n'
            b'on boot\n    start vendor.camera-provider-2-4\n')
        marked,changed=m.disable_camera_provider(rc)
        self.assertEqual(changed,['vendor.camera-provider-2-4'])
        self.assertIn(b'    disabled\n',marked)
        self.assertIn(b'start vendor.camera-provider-2-4',marked)
        # Idempotent, and silent when the service is absent.
        self.assertEqual(m.disable_camera_provider(marked)[1],[])
        self.assertEqual(m.disable_camera_provider(b'service other /bin/x\n')[1],[])
    def test_unserviceable_hals_are_declared_away_but_graphics_kept(self):
        # Every one of these has no working implementation in the container, and
        # a declared-but-absent HAL is what makes a client block on it.
        gone=['sensors','camera.provider','radio','radio.config','radio.deprecated',
              'bluetooth','bluetooth.audio','gnss','nfc','biometrics.fingerprint',
              'biometrics.face','ir','vibrator','thermal','vr']
        keep=['graphics.composer','graphics.allocator','audio','keymaster','gatekeeper','wifi']
        block=lambda n:b'<hal format="hidl"><name>android.hardware.'+n.encode()+b'</name></hal>'
        man=b'<manifest>'+b''.join(block(n) for n in gone+keep)+b'</manifest>'
        removed=[]
        out=m.drop_unserviceable_hals(man,removed)
        self.assertEqual(len(removed),len(gone))
        for n in gone:
            self.assertNotIn(b'android.hardware.'+n.encode()+b'<',out)
        for n in keep:
            self.assertIn(b'android.hardware.'+n.encode()+b'</name>',out)
        # A second pass changes nothing.
        self.assertEqual(m.drop_unserviceable_hals(out),out)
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
                # skipped now also lists absent optional paths (the camera
                # provider rc among them), so the build.prop entry is found by
                # path rather than by position.
                self.assertIn('/build.prop',[s['path'] for s in result['skipped']])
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
