import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('maps', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_sf_map_history.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class SfMapHistoryTests(unittest.TestCase):
    def test_only_same_pid_and_half_open_interval_counts(self):
        history = ('NEXUS_MAP_HISTORY boot_id=x\n'
                   'NEXUS_MAP_SAMPLE index=1 uptime=10.00 pid=100\n'
                   '1000-2000 rw-s 0 00:00 0 /dev/dri/card0\nNEXUS_MAP_SAMPLE_END\n'
                   'NEXUS_MAP_SAMPLE index=2 uptime=14.00 pid=101\n'
                   '2000-3000 rw-s 0 00:00 0 /dev/dri/card0\nNEXUS_MAP_SAMPLE_END\n'
                   'NEXUS_MAP_SAMPLE index=3 uptime=18.00 pid=100\n'
                   '2000-3000 rw-s 0 00:00 0 /dev/dri/card0\n')
        tombstone = 'pid: 100, tid: 3\nsignal 11 fault addr 0x00002000\n'
        report = m.summarize(history, tombstone)
        self.assertIn('samples=3 complete=2', report)
        self.assertIn('same_pid_samples=2 selected_mapping_hits=1', report)
        self.assertIn('match index=3', report)
        self.assertIn('complete=False', report)
        self.assertIn('does not prove', report)

    def test_explicit_crash_log_fallback_keeps_pid_and_fault_together(self):
        history = ('NEXUS_MAP_SAMPLE index=1 uptime=3.00 pid=239\n'
                   '1000-3000 rw-s 0 00:00 0 /dev/dri/card0\nNEXUS_MAP_SAMPLE_END\n')
        crash = 'F/libc ( 239): Fatal signal 11, fault addr 0x00002000 in tid 2 (surfaceflinger), pid 239 (surfaceflinger)\n'
        report = m.summarize(history, crash)
        self.assertIn('same_pid_samples=1 selected_mapping_hits=1 source=explicit crash log', report)
        self.assertIn('tombstone_pid=239 fault=0x2000', report)
        self.assertIn('tombstone_pid=unknown', m.summarize(history, crash.replace('pid 239 (surfaceflinger)', 'pid 239 (other)')))

    def test_address_lookup_keeps_interval_bounds(self):
        history = ('NEXUS_MAP_SAMPLE index=1 uptime=3.00 pid=239\n'
                   '1000-2000 rw-s 0 00:00 0 /dev/dri/card0\n'
                   '3000-4000 rw-p 0 00:00 0 /other\nNEXUS_MAP_SAMPLE_END\n')
        report = m.inspect_address(history, '239', 0x2000)
        self.assertIn('complete_samples=1 empty_samples=0 containing_samples=0', report)
        self.assertIn('/dev/dri/card0', report)
        self.assertIn('/other', report)
        self.assertIn('containing_samples=1', m.inspect_address(history, '239', 0x1fff))
        with self.assertRaises(ValueError):
            m.inspect_address(history, '1;bad', 1)

    def test_missing_tombstone_cannot_match(self):
        report = m.summarize('NEXUS_MAP_HISTORY boot_id=x\n', '')
        self.assertIn('tombstone_pid=unknown fault=unknown same_pid_samples=0', report)


if __name__ == '__main__':
    unittest.main()
