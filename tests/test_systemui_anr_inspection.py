import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('anr', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_systemui_anr.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SystemUIAnrTests(unittest.TestCase):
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
