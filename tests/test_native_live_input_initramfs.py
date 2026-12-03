"""Host-only structural tests; do not imply the fixture booted in a guest."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from native_initramfs_tests import unpack_archive
from native_initramfs import initramfs as combined_initramfs, init_elf
from native_live_input_initramfs import initramfs

GUEST = Path(__file__).resolve().parent / 'guest' / 'native_input_init.c'


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('cc'), 'requires Linux C compiler')
class LiveInputInitramfsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.exe = Path(cls.directory.name) / 'init'
        subprocess.run(['cc', '-std=c11', '-D_GNU_SOURCE', '-static', '-O2',
                        '-Wall', '-Wextra', '-Werror', str(GUEST), '-o', str(cls.exe)], check=True)
        cls.elf = cls.exe.read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_archive_contains_only_console_and_compiled_init(self):
        image = initramfs(self.elf)
        self.assertEqual(image, initramfs(self.elf))
        entries = unpack_archive(image)
        self.assertEqual(set(entries), {'dev', 'dev/console', 'init', 'TRAILER!!!'})
        self.assertEqual(entries['init'][1], self.elf)
        self.assertEqual(entries['init'][0][1], 0o100755)
        self.assertEqual(entries['dev/console'][0][9:11], [5, 1])

    def test_combined_child_fixture_packages_static_helper_and_waits_before_ready(self):
        helper = Path(self.directory.name) / 'input-helper'
        subprocess.run(['cc', '-std=c11', '-D_GNU_SOURCE', '-DNEXUS_INPUT_CHILD', '-static', '-O2',
                        '-Wall', '-Wextra', '-Werror', str(GUEST), '-o', str(helper)], check=True)
        data=helper.read_bytes()
        options=dict(disk_write=True, filesystem=True, display=True, gpu=True, binder_ashmem=True,
                     virtio_input=True, bridge=True, expected_cpus=4, live_input_elf=data)
        archive=unpack_archive(combined_initramfs(**options))
        self.assertEqual(archive['native-input-helper'][1],data)
        self.assertEqual(archive['native-input-helper'][0][1],0o100755)
        init=archive['init'][1]
        self.assertIn(b'/native-input-helper\0',init)
        self.assertIn(b'\xb8\x39\x00\x00\x00\x0f\x05',init)  # fork
        self.assertIn(b'\xb8\x3d\x00\x00\x00',init)  # wait4
        self.assertIn(b'\xb8\x3b\x00\x00\x00\x0f\x05',init)  # execve
        with self.assertRaises(ValueError): combined_initramfs(live_input_elf=data)
        with self.assertRaises(ValueError): combined_initramfs(virtio_input=True,live_input_elf=b'bad')
        with self.assertRaises(ValueError): init_elf(live_input=True)

    def test_guest_init_cannot_enable_host_stream_bypass(self):
        result = subprocess.run(['cc', '-std=c11', '-D_GNU_SOURCE',
                                 '-DNEXUS_INPUT_STREAM_TEST', '-c', str(GUEST),
                                 '-o', str(Path(self.directory.name) / 'bad.o')],
                                capture_output=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'guest init must never', result.stderr)

    def test_non_pid_one_refused(self):
        result = subprocess.run([str(self.exe)], capture_output=True, timeout=3)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'must run as guest PID 1', result.stderr)
        self.assertNotIn(b'NEXUS_USERSPACE_READY', result.stdout)

    def test_rejects_invalid_or_truncated_elf(self):
        for blob in (b'', b'not an ELF', self.elf[:64], self.elf[:100]):
            with self.subTest(size=len(blob)), self.assertRaises(ValueError):
                initramfs(blob)

    def test_rejects_dynamic_elf(self):
        dynamic = Path(self.directory.name) / 'dynamic'
        subprocess.run(['cc', '-std=c11', '-D_GNU_SOURCE', '-no-pie', str(GUEST), '-o', str(dynamic)], check=True)
        with self.assertRaisesRegex(ValueError, 'static'):
            initramfs(dynamic.read_bytes())


if __name__ == '__main__':
    unittest.main()
