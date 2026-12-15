import importlib.util
import os
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile
import unittest
import zipfile

spec = importlib.util.spec_from_file_location(
    'stage_zygote', Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_zygote64.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import services_jar_fixture

DUAL = (b'service zygote /system/bin/app_process64 -Xzygote /system/bin --zygote'
        b' --start-system-server\\\n    --socket-name=zygote\n    class main\n'
        b'    socket zygote stream 660 root system\n'
        b'    writepid /dev/cpuset/foreground/tasks\n'
        b'\n'
        b'service zygote_secondary /system/bin/app_process32 -Xzygote /system/bin'
        b' --zygote --socket-name=zygote_secondary\n    class main\n'
        b'    socket zygote_secondary stream 660 root system\n'
        b'    writepid /dev/cpuset/foreground/tasks\n')


class SplitTests(unittest.TestCase):
    def test_speed_profile_systemserver_filter_requires_explicit_opt_in(self):
        value = 'dalvik.vm.systemservercompilerfilter=speed-profile'
        with self.assertRaisesRegex(ValueError, 'must be verify'):
            m.compiler_filter_properties([value])
        self.assertIn(value, m.compiler_filter_properties([], diagnostic_speed_profile_filter=True))
        with self.assertRaisesRegex(ValueError, 'mutually exclusive'):
            m.compiler_filter_properties([], True, True)

    def test_extract_systemserver_filter_requires_explicit_diagnostic_opt_in(self):
        value = 'dalvik.vm.systemservercompilerfilter=extract'
        with self.assertRaisesRegex(ValueError, 'must be verify'):
            m.compiler_filter_properties([value])
        self.assertEqual(m.compiler_filter_properties([value], True), [value])
        self.assertIn('dalvik.vm.systemservercompilerfilter=verify', m.compiler_filter_properties([]))
        with self.assertRaisesRegex(ValueError, 'must be extract'):
            m.compiler_filter_properties(['dalvik.vm.systemservercompilerfilter=verify'], True)

    def test_removes_only_the_32_bit_half(self):
        out = m.split_zygote64_rc(DUAL)
        self.assertIn(b'service zygote /system/bin/app_process64', out)
        self.assertIn(b'--socket-name=zygote', out)
        self.assertIn(b'socket zygote stream 660 root system', out)
        self.assertIn(b'writepid /dev/cpuset/foreground/tasks', out)
        self.assertNotIn(b'app_process32', out)
        self.assertNotIn(b'zygote_secondary', out)

    def test_rejects_a_dropped_continuation(self):
        # init would fold the stray argument into the next command.
        with self.assertRaises(ValueError):
            m.split_zygote64_rc(DUAL.replace(b'--start-system-server\\\n',
                                             b'--start-system-server\n'))

    def test_rejects_a_source_without_the_64_bit_service(self):
        with self.assertRaises(ValueError):
            m.split_zygote64_rc(b'service foo /system/bin/app_process32\n')

    def test_rejects_a_source_that_already_defines_zygote64(self):
        with self.assertRaises(ValueError):
            m.split_zygote64_rc(DUAL + b'service zygote64 /system/bin/app_process64\n')


class StageTests(unittest.TestCase):
    def test_installs_derived_rc_and_keeps_label(self):
        debugfs = shutil.which('debugfs') or ('/usr/sbin/debugfs'
                                              if Path('/usr/sbin/debugfs').exists() else None)
        mkfs = shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4'
                                             if Path('/usr/sbin/mkfs.ext4').exists() else None)
        if not debugfs or not mkfs:
            self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = root / 'tree'
            (tree / 'system/etc/init/hw').mkdir(parents=True)
            (tree / 'system/etc/init/hw/init.zygote64_32.rc').write_bytes(DUAL)
            (tree / 'system/etc/init').mkdir(parents=True, exist_ok=True)
            (tree / 'system/framework').mkdir(parents=True, exist_ok=True)
            (tree / 'system/build.prop').write_text('ro.test=true\n')
            (tree / 'system/framework/services.jar').write_bytes(
                services_jar_fixture.build_services_jar())
            network = tree / 'system/priv-app/NetworkStack'
            network.mkdir(parents=True)
            with zipfile.ZipFile(network / 'NetworkStack.apk', 'w') as apk:
                apk.writestr('AndroidManifest.xml', b'synthetic binary manifest')
            permissions = tree / 'system/etc/permissions'
            permissions.mkdir(parents=True)
            (permissions / 'privapp-permissions-networkstack.xml').write_text(
                '<permissions><privapp-permissions package="com.android.networkstack">'
                '<permission name="android.permission.NETWORK_STACK"/>'
                '</privapp-permissions></permissions>')
            oat = tree / 'system/framework/oat/x86_64'
            oat.mkdir(parents=True)
            for suffix in ('odex', 'vdex', 'art'):
                (oat / ('services.' + suffix)).write_text('stale')
            (oat / 'other.odex').write_text('keep')
            (tree / 'system/etc/init/vendor.waydroid.task@1.0-service.rc').write_bytes(
                b'service task-hal-1-0 /vendor/bin/hw/vendor.waydroid.task@1.0-service\n'
                b'    class hal\n    user system\n')
            source = root / 'source.img'
            source.write_bytes(bytes(16 * 1024 * 1024))
            subprocess.run([mkfs, '-q', '-F', '-d', str(tree), str(source)],
                           check=True, capture_output=True)
            for guest in ('/system/etc/init/hw/init.zygote64_32.rc',
                          '/system/etc/init/vendor.waydroid.task@1.0-service.rc',
                          '/system/framework/services.jar'):
                subprocess.run([debugfs, '-w', '-R', f'ea_set {guest} security.selinux '
                                'u:object_r:system_file:s0', str(source)],
                               check=True, capture_output=True)
            self.addCleanup(lambda: None)
            path = str(Path(debugfs).parent)
            import os
            old = os.environ.get('PATH', '')
            os.environ['PATH'] = path + os.pathsep + old
            try:
                result = m.stage(source, root / 'derived.img', root / 'manifest.json',
                                 m.sha(source))
            finally:
                os.environ['PATH'] = old
            self.assertEqual(result['created'], '/system/etc/init/hw/init.zygote64.rc')
            # A Waydroid HAL living on the system image is disabled here too.
            self.assertIn('/system/etc/init/vendor.waydroid.task@1.0-service.rc',
                          result['scanned_init_scripts'])
            self.assertIn('task-hal-1-0', result['disabled_services'])
            dumped_task = root / 'task.rc'
            subprocess.run([debugfs, '-R', 'dump /system/etc/init/'
                            'vendor.waydroid.task@1.0-service.rc ' + str(dumped_task),
                            str(root / 'derived.img')], check=True, capture_output=True)
            self.assertIn(b'    disabled\n', dumped_task.read_bytes())
            self.assertIn(b'vendor.waydroid.task@1.0-service\n', dumped_task.read_bytes())
            self.assertEqual(result['services_jar']['target'],
                             '/system/framework/services.jar')
            self.assertEqual(len(result['services_jar']['patched']), 2)
            audit = result['networkstack_audit']
            self.assertEqual(audit['apk']['path'], '/system/priv-app/NetworkStack/NetworkStack.apk')
            self.assertTrue(audit['requested_xml_present'])
            self.assertIn('android.permission.NETWORK_STACK', audit['permission_xml'][0]['permissions'])
            self.assertEqual(len(result['services_jar']['removed_preopt']), 3)
            self.assertEqual(result['services_jar']['validation']['system_server'], 'classes.dex')
            self.assertIn('dalvik.vm.systemservercompilerfilter=verify', result['set_properties'])
            for prop in ('ro.tether.denied=true', 'net.tethering.noprovider=true', 'config.disable_tethering=true',
                         'tether_dun_required=0'):
                self.assertIn(prop, result['set_properties'])
            stat = subprocess.run([debugfs, '-R', 'stat /system/framework/oat/x86_64/other.odex',
                                   str(root / 'derived.img')], capture_output=True, text=True)
            self.assertIn('Inode:', stat.stdout)
            dumped_services = root / 'services.jar'
            subprocess.run([debugfs, '-R', 'dump /system/framework/services.jar ' + str(dumped_services),
                            str(root / 'derived.img')], check=True, capture_output=True)
            patch_spec = importlib.util.spec_from_file_location(
                'patch_services_jar', Path(__file__).resolve().parents[1] / 'guest-os/tools/patch_services_jar.py')
            patch_module = importlib.util.module_from_spec(patch_spec)
            patch_spec.loader.exec_module(patch_module)
            expected_services, _ = patch_module.patch_jar(services_jar_fixture.build_services_jar())
            self.assertEqual(dumped_services.read_bytes(), expected_services)
            self.assertEqual(result['mode'], '0o644')
            # The installed file is exactly the 64-bit half, with the source's label.
            dumped = root / 'installed.rc'
            subprocess.run([debugfs, '-R', f'dump {result["created"]} {dumped}',
                            str(root / 'derived.img')], check=True, capture_output=True)
            self.assertEqual(dumped.read_bytes(), m.split_zygote64_rc(DUAL))
            label = root / 'label'
            subprocess.run([debugfs, '-R', f'ea_get -f {label} {result["created"]} '
                            'security.selinux', str(root / 'derived.img')],
                           check=True, capture_output=True)
            self.assertEqual(label.read_bytes().rstrip(b'\x00'),
                             b'u:object_r:system_file:s0')
            # The source image is untouched, and re-running on the output is refused.
            self.assertEqual(m.sha(source), result['source_sha256'])
            with self.assertRaises(ValueError):
                m.stage(root / 'derived.img', root / 'again.img', root / 'again.json',
                        m.sha(root / 'derived.img'))

    def test_system_image_loses_unservable_features_and_apps(self):
        """The APKs are on system, so the debloat has to run there, not on vendor."""
        debugfs = shutil.which('debugfs') or ('/usr/sbin/debugfs'
                                              if Path('/usr/sbin/debugfs').exists() else None)
        mkfs = shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4'
                                             if Path('/usr/sbin/mkfs.ext4').exists() else None)
        if not debugfs or not mkfs:
            self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = root / 'tree'
            for path in ('system/etc/init/hw', 'etc/permissions', 'system/priv-app',
                         'app', 'system/app'):
                (tree / path).mkdir(parents=True)
            (tree / 'system/etc/init/hw/init.zygote64_32.rc').write_bytes(DUAL)
            (tree / 'system/framework').mkdir(parents=True, exist_ok=True)
            (tree / 'system/build.prop').write_text('ro.test=true\n')
            (tree / 'system/framework/services.jar').write_bytes(
                services_jar_fixture.build_services_jar())
            (tree / 'etc/permissions/android.hardware.wifi.xml').write_text('<permissions/>')
            (tree / 'etc/permissions/android.hardware.telephony.gsm.xml').write_text('<permissions/>')
            for app in ('Dialer', 'ContactsProvider'):
                (tree / 'system/priv-app' / app).mkdir()
                (tree / 'system/priv-app' / app / (app + '.apk')).write_text('x')
            (tree / 'app/Camera2').mkdir()
            (tree / 'app/Camera2/Camera2.apk').write_text('x')
            (tree / 'system/app/WebView').mkdir()
            (tree / 'system/app/WebView/WebView.apk').write_text('x')
            image = root / 'system.img'
            image.write_bytes(bytes(48 * 1024 * 1024))
            subprocess.run([mkfs, '-q', '-F', '-d', str(tree), str(image)],
                           check=True, capture_output=True)
            subprocess.run([debugfs, '-w', '-R',
                            'ea_set /system/etc/init/hw/init.zygote64_32.rc '
                            'security.selinux u:object_r:system_file:s0', str(image)],
                           check=True, capture_output=True)
            subprocess.run([debugfs, '-w', '-R',
                            'ea_set /system/framework/services.jar '
                            'security.selinux u:object_r:system_file:s0', str(image)],
                           check=True, capture_output=True)
            old = os.environ.get('PATH', '')
            os.environ['PATH'] = str(Path(debugfs).parent) + os.pathsep + old
            try:
                result = m.stage(image, root / 'out.img', root / 'manifest.json', m.sha(image))
            finally:
                os.environ['PATH'] = old
            self.assertEqual(result['removed_feature_xmls'],
                             ['/etc/permissions/android.hardware.telephony.gsm.xml'])
            self.assertEqual(sorted(result['removed_apps']),
                             ['/app/Camera2', '/system/priv-app/Dialer'])
            for kept in ('/etc/permissions/android.hardware.wifi.xml',
                         '/system/priv-app/ContactsProvider/ContactsProvider.apk',
                         '/system/app/WebView/WebView.apk'):
                self.assertNotIn(kept, result['removed_feature_xmls'] + result['removed_apps'])

class PropertyKeyGrammarTests(unittest.TestCase):
    """pm.dexopt.first-boot is a legal property key and must survive staging."""

    def test_keys_with_hyphens_are_legal(self):
        key = 'pm.dexopt.first-boot'
        self.assertTrue(m._PROPERTY_LINE.match(key + '=x'))

    def test_other_platform_keys_with_hyphens_are_legal(self):
        for key in ('dalvik.vm.dex2oat-filter', 'pm.dexopt.bg-dexopt', 'ro.build.version.incremental'):
            self.assertTrue(m._PROPERTY_LINE.match(key + '=x'), key)

    def test_illegal_keys_are_still_rejected(self):
        for key in ('with space', 'semi;colon', 'quote"', 'a/b', 'a(b)'):
            self.assertIsNone(m._PROPERTY_LINE.match(key + '=x'), key)


if __name__ == '__main__':
    unittest.main()


class PropertyWriteTests(unittest.TestCase):
    """The two system-partition properties system_server reads.

    `debug.stagefright.ccodec=0` is consumed by
    Codec2InfoBuilder::buildMediaCodecList while the codec list is built, and
    `qemu.hw.mainkeys=1` by DisplayPolicy.setInitialDisplaySize. Both run inside
    system_server, which reads /system/build.prop, so the setting has to reach
    that file rather than only the vendor one. The writer is tested against a
    real ext4 image because the thing that can go wrong is the edit itself.
    """

    MKFS = shutil.which('mkfs.ext4') or shutil.which('mke2fs') or '/sbin/mkfs.ext4'
    DEBUGFS = shutil.which('debugfs') or '/sbin/debugfs'

    def setUp(self):
        if not (Path(self.MKFS).exists() and Path(self.DEBUGFS).exists()):
            self.skipTest('e2fsprogs is not installed here')
        self.tmp = Path(tempfile.mkdtemp())
        self.image = self.tmp / 'system.img'
        with open(self.image, 'wb') as f:
            f.truncate(24 * 1024 * 1024)
        subprocess.run([self.MKFS, '-q', '-F', '-b', '4096', str(self.image)],
                       check=True, capture_output=True)
        # A real image already has these; a fresh one has only the root inode.
        for directory in ('/system',):
            subprocess.run([self.DEBUGFS, '-w', '-R', f'mkdir {directory}', str(self.image)],
                           capture_output=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, guest, payload):
        staged = self.tmp / 'staged'
        staged.write_bytes(payload)
        subprocess.run([self.DEBUGFS, '-w', '-R', f'write {staged} {guest}', str(self.image)],
                       check=True, capture_output=True)

    def _read(self, guest):
        out = self.tmp / 'out'
        if out.exists():
            out.unlink()
        subprocess.run([self.DEBUGFS, '-R', f'dump {guest} {out}', str(self.image)],
                       capture_output=True)
        return out.read_bytes() if out.is_file() else b''

    def test_settings_are_applied_to_the_system_property_file(self):
        self._write('/system/build.prop',
                    b'ro.product.brand=Nexus\nqemu.hw.mainkeys=0\n')
        applied = m.write_properties(self.image, ['debug.stagefright.ccodec=0',
                                                  'qemu.hw.mainkeys=1'])
        self.assertIn('debug.stagefright.ccodec=0', applied)
        text = self._read('/system/build.prop').decode()
        # The existing key is replaced in place, not duplicated.
        self.assertEqual(text.count('qemu.hw.mainkeys='), 1)
        self.assertIn('qemu.hw.mainkeys=1', text)
        self.assertIn('debug.stagefright.ccodec=0', text)
        # Nothing else in the file is disturbed.
        self.assertIn('ro.product.brand=Nexus', text)

    def test_a_missing_key_is_appended(self):
        self._write('/system/build.prop', b'ro.product.brand=Nexus\n')
        m.write_properties(self.image, ['qemu.hw.mainkeys=1'])
        lines = self._read('/system/build.prop').decode().splitlines()
        self.assertEqual(lines[0], 'ro.product.brand=Nexus')
        self.assertEqual(lines[-1], 'qemu.hw.mainkeys=1')

    def test_removed_config_hints_are_deleted_from_system_image(self):
        self._write('/system/build.prop', b'config.disable_location=true\nconfig.disable_telephony=false\nconfig.disable_cameraservice=true\nconfig.disable_bluetooth=true\nro.test=ok\n')
        m.write_properties(self.image, ['qemu.hw.mainkeys=1'])
        text = self._read('/system/build.prop').decode()
        self.assertNotIn('config.disable_', text)
        self.assertIn('ro.test=ok', text)
        with self.assertRaises(ValueError):
            m.write_properties(self.image, ['config.disable_location=true'])

    def test_a_symlinked_build_prop_is_followed_not_replaced(self):
        self._write('/system/build.prop', b'ro.product.brand=Nexus\n')
        subprocess.run([self.DEBUGFS, '-w', '-R', 'symlink /build.prop system/build.prop',
                        str(self.image)], check=True, capture_output=True)
        m.write_properties(self.image, ['qemu.hw.mainkeys=1'])
        # The symlink must still be a symlink; init follows it.
        stat = subprocess.run([self.DEBUGFS, '-R', 'stat /build.prop', str(self.image)],
                              capture_output=True, text=True).stdout
        self.assertIn('Type: symlink', stat)
        self.assertIn('qemu.hw.mainkeys=1', self._read('/system/build.prop').decode())

    def test_a_bad_setting_is_refused(self):
        self._write('/system/build.prop', b'ro.product.brand=Nexus\n')
        for bad in ('novalue', '=value', 'key=trailing '):
            with self.assertRaises(ValueError):
                m.write_properties(self.image, [bad])

    def test_stage_accepts_and_records_the_settings(self):
        # An end-to-end run needs an SELinux-labelled init script to copy, which
        # is image metadata rather than anything this tool decides. What has to
        # be true is that the argument reaches the manifest, so the build log
        # says which settings were applied instead of implying them.
        import inspect
        self.assertIn('set_properties', inspect.signature(m.stage).parameters)
        source = inspect.getsource(m.stage)
        self.assertIn("'set_properties': applied_properties", source)
        self.assertIn('write_properties(output, properties)', source)
        # The CLI exposes it repeatably, so each setting is one flag.
        self.assertIn("'--set-property'", inspect.getsource(m.main))
