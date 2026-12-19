import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import audit_default_permissions as audit

class DefaultPermissionsTests(unittest.TestCase):
    def test_extracts_exact_package_not_directory_guess(self):
        entries = audit.inspect_xml(b'<exceptions><exception package="com.android.contacts"><permission name="android.permission.READ_CONTACTS" fixed="false"/></exception></exceptions>')
        self.assertEqual(entries[0]['package'], 'com.android.contacts')
        self.assertEqual(entries[0]['permissions'][0]['fixed'], 'false')
    def test_invalid_structure_and_flags_fail(self):
        for xml in (b'<other/>', b'<exceptions><exception/></exceptions>',
                    b'<exceptions><exception package="p"><permission name="x" fixed="maybe"/></exception></exceptions>'):
            with self.subTest(xml=xml), self.assertRaises(ValueError): audit.inspect_xml(xml)

if __name__ == '__main__': unittest.main()
