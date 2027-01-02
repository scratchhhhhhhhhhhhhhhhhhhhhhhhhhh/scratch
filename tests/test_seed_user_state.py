"""The pre-provisioned user-0 settings state.

The seed exists to skip one specific one-time path inside SettingsProvider, so
these tests pin down the three things that make it work rather than assuming
them:

* the file names are the ones the framework checks,
* the XML is the shape `SettingsState` parses and persists, and
* the seeded values are the ones the framework must find already present.
"""
import importlib.util
import pathlib
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

spec = importlib.util.spec_from_file_location(
    'seed_user_state',
    pathlib.Path(__file__).resolve().parents[1] / 'guest-os/tools/seed_user_state.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

DEBUGFS = shutil.which('debugfs') or '/sbin/debugfs'
MKFS = shutil.which('mkfs.ext4') or '/sbin/mkfs.ext4'


class RenderTests(unittest.TestCase):
    def test_the_files_are_the_ones_the_framework_checks(self):
        # migrateAllLegacySettingsIfNeeded reads settings_global.xml and
        # migrateLegacySettingsForUserIfNeededLocked reads settings_secure.xml.
        self.assertIn('settings_global.xml', m.FILES)
        self.assertIn('settings_secure.xml', m.FILES)

    def test_the_state_file_parses_as_the_platform_writes_it(self):
        root = ET.fromstring(m.render(m.secure_seed()))
        self.assertEqual(root.tag, m.TAG_SETTINGS)
        # SettingsState.parseSettingsLocked reads this attribute and fails
        # without it.
        self.assertEqual(root.get(m.ATTR_VERSION), str(m.SETTINGS_VERSION))
        # The new encoding is what makes a value its own text.
        self.assertGreaterEqual(m.SETTINGS_VERSION, 121)

    def test_android_id_is_present_and_stable(self):
        first = m.secure_seed()['android_id']
        second = m.secure_seed()['android_id']
        self.assertEqual(first, second)
        # The platform formats it as a hex long.
        self.assertEqual(len(first), 16)
        int(first, 16)
        entry = list(ET.fromstring(m.render(m.secure_seed())))[0]
        self.assertEqual(entry.get(m.ATTR_NAME), 'android_id')
        self.assertEqual(entry.get(m.ATTR_VALUE), first)
        self.assertEqual(entry.get(m.ATTR_PACKAGE), 'android')

    def test_every_setting_carries_the_attributes_the_parser_requires(self):
        # writeSingleSetting refuses an entry with a null id, name or package.
        for setting_name in ('android_id', 'another_setting'):
            root = ET.fromstring(m.render({setting_name: 'x'}))
            entry = list(root)[0]
            for attribute in (m.ATTR_ID, m.ATTR_NAME, m.ATTR_VALUE, m.ATTR_PACKAGE):
                self.assertTrue(entry.get(attribute), attribute)
            int(entry.get(m.ATTR_ID))

    def test_two_settings_do_not_collide_on_id(self):
        root = ET.fromstring(m.render({'a': '1', 'b': '2'}))
        ids = [entry.get(m.ATTR_ID) for entry in root]
        self.assertEqual(len(ids), len(set(ids)))


@unittest.skipUnless(pathlib.Path(MKFS).exists() and pathlib.Path(DEBUGFS).exists(),
                     'e2fsprogs is not installed here')
class SeedImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.image = self.tmp / 'data.img'
        with open(self.image, 'wb') as f:
            f.truncate(32 * 1024 * 1024)
        subprocess.run([MKFS, '-q', '-F', '-b', '4096', str(self.image)],
                       check=True, capture_output=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _dump(self, guest):
        out = self.tmp / 'out'
        if out.exists():
            out.unlink()
        subprocess.run([DEBUGFS, '-R', f'dump {guest} {out}', str(self.image)],
                       capture_output=True)
        return out

    def test_all_three_files_land_under_the_user_directory(self):
        result = m.seed(self.image)
        self.assertEqual(len(result['files']), 3)
        for entry in result['files']:
            self.assertTrue(entry['path'].startswith(m.USER_DIR + '/'), entry['path'])
            self.assertGreater(entry['bytes'], 0)

    def test_the_seeded_file_is_readable_as_settings_state(self):
        m.seed(self.image)
        written = self._dump(f'{m.USER_DIR}/settings_secure.xml')
        root = ET.fromstring(written.read_text())
        names = {entry.get(m.ATTR_NAME) for entry in root}
        self.assertIn('android_id', names)

    def test_provisioning_diagnostic_is_explicit_and_default_remains_unseeded(self):
        standard = m.seed(self.image)
        self.assertFalse(standard['provisioning_diagnostic'])
        global_file = self._dump(f'{m.USER_DIR}/settings_global.xml')
        self.assertNotIn('device_provisioned', global_file.read_text())
        diagnostic = m.seed(self.image, provisioning_diagnostic=True)
        self.assertTrue(diagnostic['provisioning_diagnostic'])
        global_root = ET.fromstring(self._dump(f'{m.USER_DIR}/settings_global.xml').read_text())
        secure_root = ET.fromstring(self._dump(f'{m.USER_DIR}/settings_secure.xml').read_text())
        values = lambda root: {e.get('name'): e.get('value') for e in root}
        self.assertEqual(values(global_root)['device_provisioned'], '1')
        self.assertEqual(values(secure_root)['user_setup_complete'], '1')
        self.assertIn('android_id', values(secure_root))

    def test_desktop_seed_is_fresh_only_and_platform_shaped(self):
        result = m.seed(self.image, desktop_seed_diagnostic=True)
        self.assertTrue(result['desktop_seed_diagnostic'])
        global_root = ET.fromstring(self._dump(f'{m.USER_DIR}/settings_global.xml').read_text())
        secure_root = ET.fromstring(self._dump(f'{m.USER_DIR}/settings_secure.xml').read_text())
        self.assertEqual(global_root.get('version'), '181')
        self.assertEqual(secure_root.get('version'), '181')
        values = {e.get('name'): e.get('value') for e in global_root}
        for name in ('window_animation_scale', 'transition_animation_scale', 'animator_duration_scale'):
            self.assertEqual(values[name], '0.0')
        self.assertEqual(values['device_provisioned'], '1')
        self.assertEqual(values['user_setup_complete'], '1')
        secure = {e.get('name'): e.get('value') for e in secure_root}
        self.assertEqual(secure['android_id'], m.secure_seed()['android_id'])
        self.assertEqual(secure['user_setup_complete'], '1')
        lock = secure_root.find("./setting[@name='lockscreen.disabled']")
        self.assertEqual(lock.attrib, {'id': '2', 'name': 'lockscreen.disabled', 'value': '1',
                                       'package': 'android', 'defaultValue': '1', 'defaultSysSet': 'true'})
        self.assertEqual(len({e.get('id') for e in secure_root}), len(secure_root))
        self.assertTrue(all(e.get('defaultSysSet') == 'true' for e in global_root))
        restrictions = ET.fromstring(self._dump(f'{m.USER_DIR}/package-restrictions.xml').read_text())
        self.assertEqual(restrictions.find('./pkg/disabled-components/item').get('name'),
                         'com.android.settings.FallbackHome')
        latin = restrictions.find('./pkg[@name="com.android.inputmethod.latin"]')
        self.assertEqual(latin.get('enabled'), '2')
        for name in ('settings_global.xml', 'settings_secure.xml', 'package-restrictions.xml'):
            stat = subprocess.run([DEBUGFS, '-R', f'stat {m.USER_DIR}/{name}', str(self.image)],
                                  capture_output=True, text=True).stdout
            self.assertIn('User:  1000', stat)
            self.assertIn('Group:  1000', stat)
            self.assertIn('Mode:  0600', stat)
        with self.assertRaisesRegex(ValueError, 'fresh data'):
            m.seed(self.image, desktop_seed_diagnostic=True)

    def test_animation_seed_is_fresh_only_and_does_not_disable_apps(self):
        result = m.seed(self.image, animation_seed_diagnostic=True)
        self.assertTrue(result['animation_seed_diagnostic'])
        root = ET.fromstring(self._dump(f'{m.USER_DIR}/settings_global.xml').read_text())
        values = {e.get('name'): e.get('value') for e in root}
        self.assertEqual(values, {name: '0.0' for name in (
            'window_animation_scale', 'transition_animation_scale', 'animator_duration_scale')})
        self.assertFalse(self._dump(f'{m.USER_DIR}/package-restrictions.xml').exists())
        with self.assertRaisesRegex(ValueError, 'fresh data'):
            m.seed(self.image, animation_seed_diagnostic=True)
        with self.assertRaisesRegex(ValueError, 'cannot be combined'):
            m.seed(self.image, animation_seed_diagnostic=True, provisioning_diagnostic=True)

    def test_keyguard_seed_preserves_id_scales_and_metadata(self):
        result = m.seed(self.image, animation_seed_diagnostic=True, keyguard_seed_diagnostic=True)
        self.assertTrue(result['keyguard_seed_diagnostic'])
        secure = ET.fromstring(self._dump(f'{m.USER_DIR}/settings_secure.xml').read_text())
        global_ = ET.fromstring(self._dump(f'{m.USER_DIR}/settings_global.xml').read_text())
        for root, name, expected_id in ((secure, 'lockscreen.disabled', '1'),
                                        (secure, 'user_setup_complete', '2'),
                                        (global_, 'device_provisioned', '1')):
            self.assertEqual(root.find(f"./setting[@name='{name}']").attrib,
                             {'id': expected_id, 'name': name, 'value': '1', 'package': 'android',
                              'defaultValue': '1', 'defaultSysSet': 'true'})
            self.assertEqual(len({e.get('id') for e in root}), len(root))
        self.assertEqual(secure.find("./setting[@name='android_id']").get('value'), m.secure_seed()['android_id'])
        for name in ('window_animation_scale', 'transition_animation_scale', 'animator_duration_scale'):
            self.assertEqual(global_.find(f"./setting[@name='{name}']").get('value'), '0.0')
        for name in ('settings_secure.xml', 'settings_global.xml'):
            label = self.tmp / ('label-' + name)
            subprocess.run([DEBUGFS, '-R', f'ea_get -f {label} {m.USER_DIR}/{name} security.selinux', str(self.image)], check=True, capture_output=True)
            self.assertEqual(label.read_bytes(), b'u:object_r:system_data_file:s0\x00')
            entry = next(e for e in result['files'] if e['path'].endswith(name))
            self.assertEqual((entry['owner'], entry['mode']), ('1000:1000', '0600'))
        self.assertFalse(self._dump(f'{m.USER_DIR}/package-restrictions.xml').exists())
        with self.assertRaisesRegex(ValueError, 'fresh data'):
            m.seed(self.image, animation_seed_diagnostic=True, keyguard_seed_diagnostic=True)
        with self.assertRaisesRegex(ValueError, 'requires'):
            m.seed(self.image, keyguard_seed_diagnostic=True)

    def test_the_files_are_owned_and_made_private(self):
        m.seed(self.image)
        stat = subprocess.run([DEBUGFS, '-R', f'stat {m.USER_DIR}/settings_secure.xml',
                               str(self.image)], capture_output=True, text=True).stdout
        self.assertIn('User:  1000', stat)
        self.assertIn('Group:  1000', stat)
        self.assertIn('Mode:  0600', stat)

    def test_seeding_is_idempotent(self):
        first = m.seed(self.image)
        second = m.seed(self.image)
        # The same bytes are written both times, and the run does not fail on
        # an existing file.
        self.assertEqual([e['sha256'] for e in first['files']],
                         [e['sha256'] for e in second['files']])

    def test_a_missing_user_directory_is_created(self):
        # A freshly created image has no /data tree at all.
        m.seed(self.image)
        stat = subprocess.run([DEBUGFS, '-R', f'stat {m.USER_DIR}', str(self.image)],
                              capture_output=True, text=True).stdout
        self.assertIn('Type: directory', stat)

    def test_the_directories_the_framework_writes_into_are_owned_by_system(self):
        # SettingsProvider runs as uid 1000 and writes under the per-user
        # directory. debugfs creates a directory root:root, which is why the
        # seed sets ownership explicitly instead of inheriting it.
        m.seed(self.image)
        for directory in (m.USER_DIR, '/data/system', '/data/system/users'):
            stat = subprocess.run([DEBUGFS, '-R', f'stat {directory}', str(self.image)],
                                  capture_output=True, text=True).stdout
            self.assertIn('User:  1000', stat, directory)
            self.assertIn('Group:  1000', stat, directory)


if __name__ == '__main__':
    unittest.main()
