import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('home_startup', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_home_startup.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class HomeStartupInspectionTests(unittest.TestCase):
    def test_dex2oat_error_includes_nearby_context_not_only_usage(self):
        text = ('start dex2oat pid=12\nE dex2oat32: Unknown argument --example\n'
                'E dex2oat32: Usage: dex2oat ...\nunrelated\n')
        out = module.dex2oat_failure_context(text)
        self.assertIn('Unknown argument', out)
        self.assertIn('pid=12', out)
        self.assertEqual(module.dex2oat_failure_context('normal boot'), '')
        self.assertEqual(module.dex2oat_failure_context('W dex2oat32: Accessing method getError() denied'), '')

    def test_invocations_only_prove_presence_not_absence(self):
        text = ('1797394200.330  738  738 I dex2oat32: /apex/com.android.art/bin/dex2oat32 --compiler-filter=extract\n'
                'I PackageManager: dex2oat scheduled\n'
                '1797394201.000 739 739 I dex2oat64: /apex/com.android.art/bin/dex2oat64 --compiler-filter=extract\n')
        observed = module.dex2oat_invocations(text)
        self.assertEqual(len(observed), 2)
        self.assertTrue(all('--compiler-filter=extract' in line for line in observed))
        self.assertEqual(module.dex2oat_invocations('normal boot'), [])

    def test_home_records_require_framework_context(self):
        text = ('I/ActivityTaskManager: START u0 com.android.launcher3/.QuickstepLauncher\n'
                'I/Other: wallpaper changed\n')
        self.assertIn('QuickstepLauncher', module.home_records(text))
        self.assertNotIn('wallpaper', module.home_records(text))

    def test_package_selection_keeps_verification_not_unrelated_app(self):
        text = ('I/PackageManager: verifying com.android.launcher3\n'
                'I/Other: launched app\n')
        self.assertIn('verifying', module.package_records(text))
        self.assertNotIn('unrelated', module.package_records(text))

    def test_unlock_selects_positive_and_failed_observations(self):
        text = ('I/ActivityManager: user 0 unlocking\n'
                'E/vold: unlock user key failed\n'
                'I/Other: no relevant message\n')
        result = module.unlock_records(text)
        self.assertIn('user 0 unlocking', result)
        self.assertIn('unlock user key failed', result)
        self.assertNotIn('no relevant', result)

    def test_unlock_milestones_preserve_send_and_fallback_exit(self):
        text = ('I/uc_send_user_broadcast: [0,android.intent.action.USER_UNLOCKED]\n'
                'I/wm_finish_activity: [0,com.android.settings/.FallbackHome,app-request]\n'
                + 'I/Other: user 0\n' * 200)
        result = module.unlock_milestones(text)
        self.assertIn('uc_send_user_broadcast', result)
        self.assertIn('wm_finish_activity', result)
        self.assertNotIn('I/Other', result)

    def test_monitor_contention_is_observation_only(self):
        self.assertIn('Long monitor contention', module.timing_records('Long monitor contention with owner main'))
        self.assertEqual('', module.timing_records('ordinary log line'))


if __name__ == '__main__':
    unittest.main()
