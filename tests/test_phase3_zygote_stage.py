import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    'stage_zygote', Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_zygote64.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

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
            source = root / 'source.img'
            source.write_bytes(bytes(16 * 1024 * 1024))
            subprocess.run([mkfs, '-q', '-F', '-d', str(tree), str(source)],
                           check=True, capture_output=True)
            subprocess.run([debugfs, '-w', '-R',
                            'ea_set /system/etc/init/hw/init.zygote64_32.rc security.selinux '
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

    def test_publishes_a_copy_into_a_second_image(self):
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
            source = root / 'source.img'
            source.write_bytes(bytes(16 * 1024 * 1024))
            subprocess.run([mkfs, '-q', '-F', '-d', str(tree), str(source)],
                           check=True, capture_output=True)
            subprocess.run([debugfs, '-w', '-R',
                            'ea_set /system/etc/init/hw/init.zygote64_32.rc security.selinux '
                            'u:object_r:system_file:s0', str(source)],
                           check=True, capture_output=True)
            publish = root / 'publish.img'
            publish.write_bytes(source.read_bytes())
            import os
            old = os.environ.get('PATH', '')
            os.environ['PATH'] = str(Path(debugfs).parent) + os.pathsep + old
            try:
                result = m.stage(source, root / 'derived.img', root / 'manifest.json',
                                 m.sha(source), publish_image=publish)
            finally:
                os.environ['PATH'] = old
            self.assertEqual(result['published_to'], str(publish))
            dumped = root / 'published.rc'
            subprocess.run([debugfs, '-R', f'dump {result["created"]} {dumped}', str(publish)],
                           check=True, capture_output=True)
            self.assertEqual(dumped.read_bytes(), m.split_zygote64_rc(DUAL))
            # Publishing twice must not silently overwrite.
            with self.assertRaises(ValueError):
                m.stage(source, root / 'third.img', root / 'third.json', m.sha(source),
                        publish_image=publish)


if __name__ == '__main__':
    unittest.main()
