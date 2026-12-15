import importlib.util
from pathlib import Path
import unittest
spec = importlib.util.spec_from_file_location('runtime_permissions', Path('guest-os/tools/inspect_runtime_permissions.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class RuntimePermissionsInspectionTests(unittest.TestCase):
    def test_distinguishes_packages_and_shared_users(self):
        xml = b'<runtime-permissions version="1" fingerprint="build?pc_version=4"><package name="com.android.launcher3"><permission name="android.permission.CAMERA" granted="false" flags="20"/></package><shared-user name="android.uid.system"><permission name="android.permission.RECORD_AUDIO" granted="true" flags="10"/></shared-user></runtime-permissions>'
        result = m.summarize(xml)
        self.assertEqual(result['package_count'], 1)
        self.assertEqual(result['shared_user_count'], 1)
        self.assertEqual(result['core_packages']['com.android.launcher3'][0]['granted'], 'false')
        self.assertIsNone(result['core_packages']['com.android.systemui'])
    def test_malformed_state_rejected(self):
        for xml in (b'<wrong/>', b'<runtime-permissions version="bad"/>',
                    b'<runtime-permissions><package name="p"><permission name="x" granted="true" flags="xx"/></package></runtime-permissions>',
                    b'<runtime-permissions><package name="p"/><package name="p"/></runtime-permissions>'):
            with self.subTest(xml=xml), self.assertRaises(ValueError): m.summarize(xml)

if __name__ == '__main__': unittest.main()
