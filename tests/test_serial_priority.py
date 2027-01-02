import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import serial_priority as sp  # noqa: E402

SERIAL = """\
[   12.000001] init: starting service 'surfaceflinger'...
[   60.500000] shell[1420]: potentially unexpected fatal signal 11.
[   60.500100] CPU: 2 PID: 1420 Comm: servicemanager
[   61.000000] init: Service 'surfaceflinger' (pid 1601) received signal 11
[   61.100000] init: Sending signal 9 to service 'zygote' (pid 1900)
[   61.200000] servicemanager[92]: segfault at 0 ip 00007f sp 00007e error 6
[   62.000000] unrelated line about gralloc and hwcomposer
"""


class ClassifyTest(unittest.TestCase):
    def test_kernel_fatal_signal_and_fault_lines_are_fatal(self):
        self.assertEqual(sp.classify('potentially unexpected fatal signal 11.'), 'FATAL')
        self.assertEqual(sp.classify('servicemanager[92]: segfault at 0 ip 00007f sp 00007e error 6'), 'FATAL')
        self.assertEqual(sp.classify('trap invalid opcode ip:1 sp:2'), 'FATAL')

    def test_init_service_lines_are_service(self):
        self.assertEqual(sp.classify("init: Service 'surfaceflinger' (pid 1601) received signal 11"), 'SERVICE')
        self.assertEqual(sp.classify("init: Service 'surfaceflinger' (pid 1601) exited with status 1"), 'SERVICE')
        self.assertEqual(sp.classify("init: Sending signal 9 to service 'zygote' (pid 1900)"), 'SERVICE')
        self.assertEqual(sp.classify("init: critical process 'x' exited 4 times"), 'SERVICE')

    def test_unrelated_and_plain_service_starts_are_not_matched(self):
        self.assertIsNone(sp.classify("init: starting service 'surfaceflinger'..."))
        self.assertIsNone(sp.classify('unrelated line about gralloc and hwcomposer'))


class ScanTest(unittest.TestCase):
    def test_matches_keep_serial_order_uptime_and_kind(self):
        kept, total = sp.scan(SERIAL.splitlines())
        self.assertEqual(total, 4)
        self.assertEqual(kept[0], 'SERIAL_PRIORITY 60.500000 FATAL [   60.500000] shell[1420]: '
                                  'potentially unexpected fatal signal 11.')
        self.assertTrue(kept[1].startswith('SERIAL_PRIORITY 61.000000 SERVICE '))
        self.assertTrue(kept[-1].startswith('SERIAL_PRIORITY 61.200000 FATAL '))

    def test_limit_caps_output_but_counts_everything(self):
        kept, total = sp.scan(SERIAL.splitlines(), limit=2)
        self.assertEqual(len(kept), 2)
        self.assertEqual(total, 4)

    def test_line_without_uptime_is_marked_dash(self):
        kept, _ = sp.scan(["init: Service 'surfaceflinger' (pid 1) received signal 6"])
        self.assertTrue(kept[0].startswith('SERIAL_PRIORITY - SERVICE '))


class CliTest(unittest.TestCase):
    def run_cli(self, text, *args):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'waydroid-run.log'
            path.write_text(text)
            out = io.StringIO()
            with redirect_stdout(out):
                code = sp.main([*args, str(path)])
            return code, out.getvalue()

    def test_plain_output_lists_matches(self):
        code, out = self.run_cli(SERIAL)
        self.assertEqual(code, 0)
        self.assertIn('SERIAL_PRIORITY 61.000000 SERVICE', out)
        self.assertNotIn('unrelated', out)

    def test_notice_output_is_capped_and_says_how_many_more(self):
        many = ''.join(f"[ {i}.0] init: Service 'surfaceflinger' (pid {i}) received signal 11\n" for i in range(12))
        code, out = self.run_cli(many, '--notice')
        self.assertEqual(code, 0)
        self.assertEqual(out.count('::notice::SERIAL_PRIORITY '), sp.NOTICE_LINES + 1)  # 8 lines + the more= line
        self.assertIn('::notice::SERIAL_PRIORITY more=4 (total matches 12)', out)

    def test_no_match_is_reported_not_silent(self):
        code, out = self.run_cli('[ 1.0] clean boot\n')
        self.assertEqual(code, 0)
        self.assertIn('SERIAL_PRIORITY none', out)

    def test_bad_limit_is_rejected(self):
        proc = subprocess.run([sys.executable, str(ROOT / 'scripts/serial_priority.py'), '--limit', '0', '/dev/null'],
                              capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)


if __name__ == '__main__':
    unittest.main()
