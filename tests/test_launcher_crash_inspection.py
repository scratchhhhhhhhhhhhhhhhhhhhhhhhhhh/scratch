import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('launcher_crashes', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_launcher_crashes.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class LauncherCrashTests(unittest.TestCase):
    def test_dropbox_listing_filters_type_path_and_size(self):
        text = ('/1/100600/1000/1000/data_app_crash@123.txt/200/\n'
                '/2/100600/1000/1000/system_app_crash@124.txt.gz/300/\n'
                '/3/100600/1000/1000/data_app_crash@125.txt/999999999/\n'
                '/4/100600/1000/1000/unrelated@1.txt/3/\n')
        self.assertEqual(module.dropbox_files(text), ['system_app_crash@124.txt.gz', 'data_app_crash@123.txt'])

    def test_launcher_main_and_owner_are_same_process(self):
        text = ('----- pid 10 at today -----\nCmd line: com.android.launcher3\n'
                '"main" tid=1 Blocked\n - waiting to lock <0x123>\n'
                '"owner" tid=2\n - locked <0x123>\n'
                '"RenderThread" tid=3\n  in renderer\n'
                '----- pid 11 at today -----\nCmd line: com.android.systemui\n'
                '"other" tid=1\n - locked <0x123>\n')
        result = module.launcher_main_stacks(text)
        self.assertIn('"main"', result)
        self.assertIn('"owner"', result)
        self.assertIn('"RenderThread"', result)
        self.assertNotIn('"other"', result)
        renderer = module.launcher_render_stacks(text)
        self.assertIn('"RenderThread"', renderer)
        self.assertNotIn('"other"', renderer)
        self.assertNotIn('"main"', renderer)

    def test_anr_listing_filters_paths_and_size(self):
        data = ('/1/100600/1000/1000/anr_2026-12-10/200/\n'
                '/2/100600/1000/1000/trace_04/100/\n'
                '/3/100600/1000/1000/evil/20/\n')
        self.assertEqual(module.anr_files(data), ['trace_04', 'anr_2026-12-10'])

    def test_launcher_block_does_not_attribute_other_crashes(self):
        text = ('Process: com.android.launcher3, PID: 123\njava.lang.RuntimeException: broken\n'
                'Process: com.android.systemui, PID: 456\nother failure\n')
        result = module.launcher_blocks(text)
        self.assertIn('RuntimeException', result)
        self.assertNotIn('other failure', result)
        self.assertEqual('', module.launcher_blocks('Process: com.android.launcher3.other, PID: 1\n'))


if __name__ == '__main__':
    unittest.main()
