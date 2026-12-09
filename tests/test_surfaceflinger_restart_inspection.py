import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('sf_restart', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_surfaceflinger_restart.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SurfaceFlingerRestartTests(unittest.TestCase):
    def test_tombstone_requires_own_process_identity(self):
        sf = 'pid: 153, tid: 153, name: surfaceflinger  >>> /system/bin/surfaceflinger <<<\nsignal 11 (SIGSEGV)\n#00 libfoo.so'
        self.assertIn('SIGSEGV', module.surfaceflinger_tombstone(sf))
        self.assertIn('signal 6', module.surfaceflinger_tombstone('Cmdline: /system/bin/surfaceflinger\nsignal 6'))
        self.assertEqual('', module.surfaceflinger_tombstone('Cmdline: other\n/system/bin/surfaceflinger mapped'))
        self.assertEqual('', module.surfaceflinger_tombstone('Cmdline: /system/bin/surfaceflinger-helper\nsignal 6'))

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
