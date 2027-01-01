import importlib.util
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('symbolize_rip', ROOT / 'scripts' / 'symbolize_rip.py')
sr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sr)

SYSTEM_MAP = """\
ffffffff81000000 T _stext
ffffffff81029000 t fake_deadline_path
ffffffff81029100 T fake_console_write
ffffffff81040000 D some_data
ffffffff81050000 T later_function
"""


class SymbolizeTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.dir.name)
        self.map = self.root / 'System.map'
        self.map.write_text(SYSTEM_MAP)
        self.symbols = sr.load_system_map(self.map)

    def tearDown(self):
        self.dir.cleanup()

    def test_text_symbols_only_and_sorted(self):
        names = [name for _, name in self.symbols]
        self.assertNotIn('some_data', names)
        self.assertEqual(self.symbols, sorted(self.symbols))

    def test_rip_maps_to_containing_function_and_offset(self):
        self.assertEqual(sr.symbolize(0xffffffff81029185, self.symbols), 'fake_console_write+0x85')
        self.assertEqual(sr.symbolize(0xffffffff81029100, self.symbols), 'fake_console_write+0x0')
        self.assertEqual(sr.symbolize(0xffffffff81029000, self.symbols), 'fake_deadline_path+0x0')

    def test_user_and_missing_map_are_labelled_not_guessed(self):
        self.assertEqual(sr.symbolize(0x00007f0000001000, self.symbols), 'user-or-unmapped')
        self.assertEqual(sr.symbolize(0xffffffff81029185, []), 'no-system-map')

    def test_collects_and_counts_deadline_events_across_files(self):
        first = self.root / 'waydroid-handoff.stderr'
        second = self.root / 'waydroid-other.log'
        first.write_text(
            'x\nLAPIC CPU1 run deadline exceeded; RIP=0xffffffff81029185 flags=0x202\n'
            'LAPIC CPU1 run deadline exceeded; RIP=0xffffffff81029185 flags=0x202\n')
        second.write_text('LAPIC CPU3 run deadline exceeded; RIP=0xffffffff81050010 flags=0x2\n')
        counts = sr.collect([first, second, self.root / 'missing.stdout'])
        self.assertEqual(counts[(1, 0xffffffff81029185)], 2)
        self.assertEqual(counts[(3, 0xffffffff81050010)], 1)
        self.assertEqual(sum(counts.values()), 3)

    def test_report_orders_by_count_and_names_symbols(self):
        counts = {(1, 0xffffffff81029185): 5, (3, 0xffffffff81050010): 1}
        lines = sr.report(counts, self.symbols, 'present')
        self.assertEqual(lines[0], 'DEADLINE_EVENTS total=6 unique=2 system_map=present')
        self.assertIn('RIP cpu=1 rip=0xffffffff81029185 count=5 symbol=fake_console_write+0x85', lines[1])
        self.assertIn('symbol=later_function+0x10', lines[2])

    def test_main_writes_file_and_never_fails_on_missing_inputs(self):
        out = self.root / 'waydroid-rip-symbols.txt'
        rc = sr.main([str(self.root / 'absent.map'), str(out), str(self.root / 'absent.stderr')])
        self.assertEqual(rc, 0)
        self.assertIn('DEADLINE_EVENTS total=0 unique=0 system_map=missing', out.read_text())

    def test_notice_is_escaped_and_bounded(self):
        stderr = self.root / 'waydroid-handoff.stderr'
        stderr.write_text(
            'LAPIC CPU0 run deadline exceeded; RIP=0xffffffff81029185 flags=0x1\n' * 3)
        out = self.root / 'out.txt'
        import io
        import contextlib
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            sr.main(['--notice', str(self.map), str(out), str(stderr)])
        notice = [l for l in buffer.getvalue().splitlines() if l.startswith('::notice::APIC_RIP_SYMBOLS=')]
        self.assertEqual(len(notice), 1)
        self.assertLessEqual(len(notice[0]), sr.NOTICE_LIMIT + 40)
        self.assertIn('%0A', notice[0])


if __name__ == '__main__':
    unittest.main()
