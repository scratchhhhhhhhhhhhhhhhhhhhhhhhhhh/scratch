import importlib.util
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('apex_audit', Path('guest-os/tools/audit_clean_apex.py'))
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)

class CleanApexTests(unittest.TestCase):
    def test_inventory_tracks_files_links_and_changes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/'dir').mkdir()
            (root/'dir'/'file').write_bytes(b'first')
            (root/'link').symlink_to('dir/file')
            before = a.inventory(root)
            self.assertEqual(before['link']['target'], 'dir/file')
            self.assertEqual(before['dir']['type'], 'directory')
            (root/'dir'/'file').write_bytes(b'second')
            self.assertNotEqual(before, a.inventory(root))
    def test_empty_tree_fails(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(ValueError):
            a.inventory(d)

if __name__ == '__main__': unittest.main()
