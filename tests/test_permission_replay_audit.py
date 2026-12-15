import sys
from pathlib import Path
import unittest
import tempfile
import zipfile
sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import audit_permission_replay as audit

class PermissionReplayAuditTests(unittest.TestCase):
    def test_jar_payload_comparison_ignores_timestamp_not_dex_changes(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / 'a.jar', Path(d) / 'b.jar'
            for path, date in ((a, (2020, 1, 1, 0, 0, 0)), (b, (2021, 1, 1, 0, 0, 0))):
                with zipfile.ZipFile(path, 'w') as jar:
                    jar.writestr(zipfile.ZipInfo('classes.dex', date), b'same dex')
            self.assertEqual(audit.jar_content_inventory(a), audit.jar_content_inventory(b))
            with zipfile.ZipFile(b, 'w') as jar:
                jar.writestr('classes.dex', b'different dex')
            self.assertNotEqual(audit.jar_content_inventory(a), audit.jar_content_inventory(b))

    def test_fails_closed_when_any_package_or_signing_bytes_differ(self):
        entry = {'packages': {'x': {'version': '1'}}, 'apk_sha256': {'/x.apk': 'a'},
                 'runtime_sha256': 'b', 'shared_users': {'android.uid.system': '1000'},
                 'system_partition_sha256': 'c', 'policy_files': {'/permissions/x.xml':'d'},
                 'extended_fingerprint': 'build?pc_version=1', 'all_apk_files': {'/x.apk': 'a'}}
        self.assertEqual(audit.compare(entry, entry)['package_count'], 1)
        for key in ('packages', 'apk_sha256', 'runtime_sha256', 'shared_users', 'all_apk_files', 'policy_files', 'extended_fingerprint'):
            changed = dict(entry); changed[key] = {} if isinstance(entry[key], dict) else 'different'
            with self.subTest(key=key), self.assertRaises(ValueError): audit.compare(entry, changed)

if __name__ == '__main__': unittest.main()
