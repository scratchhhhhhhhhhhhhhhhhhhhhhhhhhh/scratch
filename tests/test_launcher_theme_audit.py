import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('launcher_audit', Path(__file__).resolve().parents[1] / 'guest-os/tools/audit_launcher_theme.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class LauncherThemeAuditTests(unittest.TestCase):
    def test_extracts_target_blocks_without_borrowing_adjacent_values(self):
        text = ('resource 0x7f010000 com.android.launcher3:style/BaseLauncherTheme: <bag>\n'
                '  item: windowBackground=transparent\n'
                'resource 0x7f010001 com.android.launcher3:style/Other: <bag>\n'
                '  item: unrelated\n'
                'resource 0x7f010002 com.android.launcher3:style/LauncherTheme.Dark: <bag>\n'
                '  item: color\n')
        result = module.select_theme_blocks(text)
        self.assertIn('windowBackground=transparent', result)
        self.assertIn('LauncherTheme.Dark', result)
        self.assertNotIn('unrelated', result)


if __name__ == '__main__':
    unittest.main()
