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


class StackWordTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.dir.name)
        self.map = self.root / 'System.map'
        self.map.write_text(SYSTEM_MAP)
        self.symbols = sr.load_system_map(self.map)

    def tearDown(self):
        self.dir.cleanup()

    def test_stack_words_are_named_and_deduplicated_across_files(self):
        stderr = self.root / 'waydroid-a.stderr'
        copy = self.root / 'waydroid-b.log'
        rows = ['LAPIC_STACK cpu=0 slot=0 rsp=0xffff0000 value=0x1',
                'LAPIC_STACK cpu=0 slot=1 rsp=0xffff0000 value=0xffffffff81029185',
                'LAPIC_STACK cpu=0 slot=2 rsp=0xffff0000 value=0xffffffff81050010',
                'LAPIC_STACK cpu=0 slot=3 rsp=0xffff0000 untranslated']
        stderr.write_text('\n'.join(rows) + '\n')
        copy.write_text('\n'.join(rows[1:3]) + '\n')
        words, missing = sr.collect_stack([stderr, copy])
        self.assertEqual(words[0][1], 0xffffffff81029185)
        self.assertEqual(missing[0], 1)
        out = sr.stack_lines(words, missing, self.symbols)
        self.assertIn('STACK cpu=0 words=3 untranslated=1 kernel_text=2', out)
        self.assertIn('STACK_TEXT cpu=0 slot=1 value=0xffffffff81029185 symbol=fake_console_write+0x85', out)
        self.assertIn('STACK_TEXT cpu=0 slot=2 value=0xffffffff81050010 symbol=later_function+0x10', out)
        self.assertFalse(any('value=0x1 ' in line for line in out))

    def test_stack_section_is_empty_without_stack_lines(self):
        plain = self.root / 'plain.stderr'
        plain.write_text('LAPIC CPU0 run deadline exceeded; RIP=0xffffffff81029185 flags=0x13\n')
        words, missing = sr.collect_stack([plain])
        self.assertEqual(sr.stack_lines(words, missing, self.symbols), [])
        report = sr.report(sr.collect([plain]), self.symbols, 'present', words, missing)
        self.assertTrue(any(line.startswith('RIP cpu=0') for line in report))
        self.assertFalse(any(line.startswith('STACK') for line in report))


if __name__ == '__main__':
    unittest.main()


class ExitHistogramSummaryTest(unittest.TestCase):
    """EXIT_HISTOGRAM lines are summaries too: they lead the report."""

    def test_histogram_lines_lead_the_report_and_are_deduplicated(self):
        text = '\n'.join([
            'LAPIC CPU0 run deadline exceeded; RIP=0xffffffff814cbbe3 flags=0x246 RSP=0xffffffff81a03eb8 CR3=0x2a3d005 last_exit_reason=0x1000',
            'EXIT_HISTOGRAM cpu=0 exits=10 other=0 wall_ms=100.0 in_run_ms=40.0 outside_run_ms=60.0 reasons=0x2001:n=8,run_ms=30.0 0x1000:n=2,run_ms=10.0',
            'EXIT_HISTOGRAM unavailable=lock_poisoned',
            'RIP cpu=0 rip=0x1 count=1 symbol=none',
        ]) + '\n'
        with tempfile.TemporaryDirectory() as d:
            a = pathlib.Path(d) / 'a.log'
            b = pathlib.Path(d) / 'b.log'
            a.write_text(text)
            b.write_text(text)
            summaries = sr.summary_lines([a, b])
        self.assertEqual(summaries, [
            'EXIT_HISTOGRAM cpu=0 exits=10 other=0 wall_ms=100.0 in_run_ms=40.0 outside_run_ms=60.0 reasons=0x2001:n=8,run_ms=30.0 0x1000:n=2,run_ms=10.0',
        ])


class LastExitSummaryTest(unittest.TestCase):
    """The four-vCPU last-exit lines and the stack summary lead the report, so
    the notice cap cannot cut them off behind the RIP lines."""

    def test_last_exit_and_stack_summary_lead_and_are_deduplicated(self):
        text = '\n'.join([
            'LAPIC CPU0 run deadline exceeded; RIP=0xffffffff814cbbe3 flags=0x246 RSP=0xffffffff81a03eb8 CR3=0x2a3d005 last_exit_reason=0x2001',
            'VCPU_LAST_EXIT cpu=0 reason=0x2001 rip=0xffffffff814cbbe3 rflags=0x246',
            'VCPU_LAST_EXIT cpu=1 reason=0x2001 rip=0xffffffff810632c4 rflags=0x202',
            'LAPIC_STACK_SUMMARY cpu=0 translated=64/64 rsp=0xffffffff81a03eb8',
            'LAPIC_STACK cpu=0 slot=0 rsp=0xffffffff81a03eb8 value=0xffffffff814cbcbd',
        ]) + '\n'
        with tempfile.TemporaryDirectory() as d:
            a = pathlib.Path(d) / 'a.log'
            b = pathlib.Path(d) / 'b.log'
            a.write_text(text)
            b.write_text(text)
            summaries = sr.summary_lines([a, b])
        self.assertEqual(summaries, [
            'VCPU_LAST_EXIT cpu=0 reason=0x2001 rip=0xffffffff814cbbe3 rflags=0x246',
            'VCPU_LAST_EXIT cpu=1 reason=0x2001 rip=0xffffffff810632c4 rflags=0x202',
            'LAPIC_STACK_SUMMARY cpu=0 translated=64/64 rsp=0xffffffff81a03eb8',
        ])
        lines = sr.report({}, [], 'missing', None, None, summaries)
        self.assertTrue(lines[0].startswith('VCPU_LAST_EXIT cpu=0'))
        self.assertTrue(lines[-1].startswith('DEADLINE_EVENTS'))
