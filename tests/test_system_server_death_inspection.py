import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('server_death', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_system_server_death.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ServerDeathTests(unittest.TestCase):
    def test_listing_is_bounded_and_rejects_unrelated_paths(self):
        listing = ('/1/100600/1000/1000/system_server_watchdog@100.txt/200/\n'
                   '/2/100600/1000/1000/system_server_crash@200.txt.gz/300/\n'
                   '/3/100600/1000/1000/system_server_native_crash@300.txt/999999999/\n'
                   '/4/100600/1000/1000/data_app_crash@400.txt/200/\n')
        self.assertEqual(module.dropbox_names(listing), ['system_server_crash@200.txt.gz', 'system_server_watchdog@100.txt'])

    def test_ui_stack_and_owner_are_from_same_system_server(self):
        text = ('----- pid 519 at today -----\nCmd line: system_server\n'
                '"android.ui" tid=2 Blocked\n - waiting to lock <0x123>\n'
                '"owner" tid=3\n - locked <0x123>\n'
                '"RenderThread" tid=5 Native\n at render()\n'
                '----- pid 520 at today -----\nCmd line: other\n'
                '"other" tid=4\n - locked <0x123>\n')
        result = module.watchdog_ui_stacks(text)
        self.assertIn('"android.ui"', result)
        self.assertIn('"owner"', result)
        self.assertIn('"RenderThread"', result)
        self.assertNotIn('"other"', result)
        self.assertIn('not captured', module.watchdog_ui_stacks('none'))

    def test_main_ui_dependency_distinguishes_wait_from_monitor_contention(self):
        text = ('----- pid 416 at today -----\nCmd line: system_server\n'
                '"main" prio=5 tid=1 Waiting\n - waiting on <0xabc>\n'
                ' at android.os.Handler$BlockingRunnable.postAndWait(Handler.java:991)\n'
                '"android.ui" tid=13 Blocked\n - waiting to lock <0x123>\n'
                '"owner" tid=7\n - locked <0x123>\n'
                '"unrelated" tid=8\n - locked <0xabc>\n'
                '----- pid 417 at today -----\nCmd line: other\n'
                '"other" tid=9\n - locked <0x123>\n')
        result = module.watchdog_main_dependency(text)
        self.assertIn('"main"', result)
        self.assertIn('"android.ui"', result)
        self.assertIn('"owner"', result)
        self.assertNotIn('"unrelated"', result)
        self.assertNotIn('"other"', result)
        self.assertIn('not evidence', result)

    def test_watchdog_context_retains_adjacent_stack(self):
        text = ('123 416 910 W Watchdog: preceding frame\n'
                '124 416 910 W Watchdog: WATCHDOG KILLING SYSTEM PROCESS\n'
                '125 416 910 W Watchdog: following frame\n')
        result = module.watchdog_log_context(text)
        self.assertIn('preceding frame', result)
        self.assertIn('following frame', result)
        self.assertIn('no watchdog kill', module.watchdog_log_context('none'))

    def test_memory_context_does_not_infer_oom_from_missing_logs(self):
        text = ('NEXUS_MEMORY_TRANSITION_BEGIN\nMemAvailable: 120000 kB\n'
                'NEXUS_OOM_DMESG_END rc=0\nNEXUS_LMKD_LOG_BEGIN\n'
                '1790 61 61 I lmkd: Kill process 3033 (system_server)\n')
        self.assertIn('Kill process 3033', module.memory_context(text))
        self.assertIn('MemAvailable', module.memory_context(text))
        self.assertIn('inconclusive', module.memory_context(''))

    def test_cause_selection_prioritizes_server_over_client_cascade(self):
        text = 'Exit zygote because system server has terminated\n' + ('DeadSystemException\n' * 20)
        self.assertIn('Exit zygote', module.primary_cause_context(text))
        self.assertIn('DeadSystemException', module.primary_cause_context('DeadSystemException'))

    def test_context_preserves_unclassified_client_failure(self):
        self.assertIn('DeadSystemException', module.contexts('previous\nDeadSystemException\nnext'))
        self.assertIn('no matching', module.contexts('no crash was recorded'))
        self.assertIn('WATCHDOG KILLING', module.contexts('WATCHDOG KILLING SYSTEM PROCESS'))


if __name__ == '__main__': unittest.main()
