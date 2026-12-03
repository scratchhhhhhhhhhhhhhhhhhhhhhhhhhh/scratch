import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('tombs', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_android_tombstones.py')
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)


class ListingTests(unittest.TestCase):
    def test_only_small_regular_tombstones(self):
        listing = '''/10/100600/1000/1000/tombstone_00/1250/
/11/120777/0/0/tombstone_01/1/
/12/100600/1000/1000/tombstone_02/999999999/
/13/100600/1000/1000/../../malicious/45/
/14/100600/1000/1000/tombstone_03.txt/200/
/15/100600/1000/1000/tombstone_04.pb/200/
'''
        self.assertEqual(mod.parse_listing(listing), ['tombstone_00','tombstone_03.txt'])


if __name__ == '__main__': unittest.main()
