import hashlib
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import seed_captured_permissions as seed

SAMPLE = (b'<runtime-permissions version="8" fingerprint="build?pc_version=1">'
          b'<package name="com.android.launcher3"><permission name="p1" granted="false" flags="2100"/></package>'
          b'<shared-user name="android.uid.system"><permission name="p2" granted="true" flags="30"/></shared-user>'
          b'</runtime-permissions>')

class CapturedPermissionSeedTests(unittest.TestCase):
    def test_full_policy_legacy_roundtrip_preserves_denials_and_flags(self):
        summary = {'sha256': hashlib.sha256(SAMPLE).hexdigest(), 'version': '8',
                   'fingerprint': 'build?pc_version=1', 'package_count': 1, 'shared_user_count': 1}
        with patch.object(seed, 'validate_runtime', return_value=summary):
            xml = ET.fromstring(seed.legacy_convert(SAMPLE))
        self.assertEqual(xml.find('package/item').attrib, {'name':'p1', 'granted':'false', 'flags':'2100'})
        self.assertEqual(xml.find('shared-user/item').attrib, {'name':'p2', 'granted':'true', 'flags':'30'})
        self.assertIsNone(xml.find('.//permission'))
    def test_unknown_fields_and_unpinned_policy_fail_closed(self):
        with self.assertRaises(ValueError): seed.legacy_convert(SAMPLE)
        with patch.object(seed, 'validate_runtime'):
            with self.assertRaises(ValueError): seed.legacy_convert(SAMPLE.replace(b'flags="30"', b'flags="30" unknown="x"'))
    def test_replay_is_explicit_and_incompatible_with_warm_overlay(self):
        workflow = Path('.github/workflows/android11-drm-vm-disk.yml').read_text()
        self.assertIn('captured_permission_replay:', workflow)
        self.assertIn("if [ '${{ inputs.captured_permission_replay || false }}' = true ]; then", workflow)
        self.assertIn("test -z '${{ inputs.warm_overlay_run }}'", workflow)
        self.assertIn('--system "$system_for_disk" --vendor "$vendor_for_disk"', workflow)
        self.assertIn('49545320113', workflow)
        self.assertIn('49546448053', workflow)

    def test_default_entries_require_actual_captured_package(self):
        report = {'directories': {}, 'files': [{'exceptions':[{'package':'org.example.kept'}]}]}
        with patch.object(seed.audit_default_permissions, 'audit', return_value=report):
            self.assertEqual(seed.validate_default_xml('unused', {'packages':{'org.example.kept':{}}})['exception_entries'], 1)
            with self.assertRaises(ValueError): seed.validate_default_xml('unused', {'packages':{}})

if __name__ == '__main__': unittest.main()
