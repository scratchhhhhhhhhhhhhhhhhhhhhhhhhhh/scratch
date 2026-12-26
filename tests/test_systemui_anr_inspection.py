import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('anr', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_systemui_anr.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SystemUIAnrTests(unittest.TestCase):
    def test_content_observer_server_side_is_retained(self):
        text = ('----- pid 10 at now -----\nCmd line: system_server\n'
                '"Binder:10_1" tid=1\n at com.android.server.content.ContentService.registerContentObserver\n'
                ' - waiting to lock <0x456>\n'
                '"owner" tid=2\n - locked <0x456>\n')
        result = module.related_system_server_threads(text)
        self.assertIn('ContentService.registerContentObserver', result)
        self.assertIn('"owner"', result)

    def test_task_listener_server_and_same_dump_lock_owner(self):
        text = ('----- pid 10 at now -----\nCmd line: system_server\n'
                '"Binder:10_1" tid=1\n at ActivityTaskManagerService.registerTaskStackListener\n'
                ' - waiting to lock <0x456>\n'
                '"owner" tid=2\n - locked <0x456>\n'
                '----- pid 11 at now -----\nCmd line: other\n'
                '"other" tid=1\n - locked <0x456>\n')
        result = module.related_system_server_threads(text, r'registerTaskStackListener')
        self.assertIn('ActivityTaskManagerService.registerTaskStackListener', result)
        self.assertIn('"owner"', result)
        self.assertNotIn('"other"', result)

    def test_global_locks_only_come_from_system_server(self):
        text = ('----- pid 10 at now -----\nCmd line: system_server\n'
                '"holder" tid=1\n - locked <0x456> (a com.android.server.wm.WindowManagerGlobalLock)\n'
                '"waiter" tid=2\n - waiting to lock <0x456> (a com.android.server.wm.WindowManagerGlobalLock)\n'
                '----- pid 11 at now -----\nCmd line: other\n'
                '"other" tid=1\n - locked <0x456> (a com.android.server.wm.WindowManagerGlobalLock)\n')
        result = module.task_global_lock_threads(text)
        self.assertIn('"holder"', result)
        self.assertIn('"waiter"', result)
        self.assertNotIn('"other"', result)

    def test_binder_counts_are_process_scoped_and_not_a_capacity_claim(self):
        text = ('----- pid 10 at now -----\nCmd line: system_server\n'
                '"Binder:10_1" tid=1 Blocked\n - waiting to lock <0x456> (a Lock)\n at Server.call(Server.java:1)\n'
                '"Binder:10_2" tid=2 Native\n native: IPCThreadState::getAndExecuteCommand\n'
                '----- pid 11 at now -----\nCmd line: other\n'
                '"Binder:11_1" tid=1 Blocked\n - waiting to lock <0x456>\n')
        result = module.binder_pool_samples(text)
        self.assertIn('captured_binder_threads=2 java_monitor_waiters=1 apparent_idle=1', result)
        self.assertIn('capacity_and_exhaustion=unknown', result)
        self.assertNotIn('Binder:11_1', result)

    def test_later_cmd_line_does_not_relabel_other_process(self):
        text = ('----- pid 949 at now -----\nCmd line: com.android.systemui\n'
                '"main" tid=1\n at ActivityManagerService.registerReceiverWithFeature\n'
                '----- end 949 -----\nCmd line: system_server\n')
        self.assertEqual(module.related_system_server_threads(text), '')

    def test_server_lock_owners_belong_to_same_process(self):
        text = ('----- pid 10 at now -----\nCmd line: system_server\n'
                '"binder:10_1" tid=1\n  at ActivityManagerService.registerReceiverWithFeature\n'
                '  - waiting to lock <0xabc>\n'
                '"owner" tid=2\n  - locked <0xabc>\n'
                '----- pid 11 at now -----\nCmd line: com.android.systemui\n'
                '"other" tid=1\n  - locked <0xabc>\n')
        result = module.related_system_server_threads(text)
        self.assertIn('binder:10_1', result)
        self.assertIn('"owner"', result)
        self.assertNotIn('"other"', result)


if __name__ == '__main__':
    unittest.main()
