import importlib.util
import base64
import gzip
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('sf_restart', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_surfaceflinger_restart.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SurfaceFlingerRestartTests(unittest.TestCase):
    def test_unmap_summary_counts_only_completed_explicit_entries(self):
        trace = ('[pid 7] 1.0 munmap(0x1000, 4096) = 0\n'
                 '[pid 8] 1.1 munmap(0x2000, 4096) = 0\n'
                 'munmap(0x3000, 1234 <unfinished ...>\n')
        result = module.unmap_length_summary(trace)
        self.assertIn('length=4096 rc=0 count=2', result)
        self.assertNotIn('length=1234', result)
        self.assertIn('not resolved', result)
        self.assertIn('No completed', module.unmap_length_summary(''))

    def test_packed_crash_record_round_trips_or_fails_closed(self):
        text = 'surfaceflinger crash: test\n' * 300
        parts = module.packed_tombstone(text)
        self.assertTrue(parts)
        self.assertEqual(gzip.decompress(base64.b64decode(''.join(parts))).decode(), text)
        self.assertEqual(module.packed_tombstone(text, limit=1), [])

    def test_tombstone_requires_own_process_identity(self):
        sf = 'pid: 153, tid: 153, name: surfaceflinger  >>> /system/bin/surfaceflinger <<<\nsignal 11 (SIGSEGV)\n#00 libfoo.so'
        self.assertIn('SIGSEGV', module.surfaceflinger_tombstone(sf))
        self.assertIn('signal 6', module.surfaceflinger_tombstone('Cmdline: /system/bin/surfaceflinger\nsignal 6'))
        self.assertEqual('', module.surfaceflinger_tombstone('Cmdline: other\n/system/bin/surfaceflinger mapped'))
        self.assertEqual('', module.surfaceflinger_tombstone('Cmdline: /system/bin/surfaceflinger-helper\nsignal 6'))

    def test_mapping_context_does_not_claim_ownership(self):
        text = ('signal 11 fault addr 0x7f001100\n'
                'rax 0 rip 000000007f002100\n'
                "  00000000'7f002000-00000000'7f003000 rwxp [anon:libc_malloc]\n"
                'memory near rip:\n  000000007f002100 12345678\n')
        result = module.fault_context(text)
        self.assertIn('[anon:libc_malloc]', result)
        self.assertIn('fault=0x7f001100', result)
        self.assertIn('no matching mapping retained', result)
        self.assertIn('memory near rip', result)
        self.assertNotIn('SwiftShader', result)

    def test_lifecycle_does_not_attribute_other_process_crash(self):
        text = ("NEXUS_BOOT_PROGRESS tick=4 surfaceflinger=153\n"
                "init: Service 'surfaceflinger' exited with status 1\n"
                'libc: Fatal signal 11 in com.android.other\n')
        result = module.lifecycle_lines(text)
        self.assertIn('surfaceflinger=153', result)
        self.assertIn('exited with status 1', result)
        self.assertNotIn('com.android.other', result)

    def test_crash_blocks_require_explicit_process_name(self):
        self.assertEqual('', module.crash_blocks('Fatal signal 11 in com.android.other'))
        self.assertIn('backtrace', module.crash_blocks('Fatal signal 11 in surfaceflinger\nbacktrace'))


if __name__ == '__main__':
    unittest.main()
