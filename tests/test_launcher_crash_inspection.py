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

    def test_launcher_block_does_not_attribute_other_crashes(self):
        text = ('Process: com.android.launcher3, PID: 123\njava.lang.RuntimeException: broken\n'
                'Process: com.android.systemui, PID: 456\nother failure\n')
        result = module.launcher_blocks(text)
        self.assertIn('RuntimeException', result)
        self.assertNotIn('other failure', result)
        self.assertEqual('', module.launcher_blocks('Process: com.android.launcher3.other, PID: 1\n'))


if __name__ == '__main__':
    unittest.main()
