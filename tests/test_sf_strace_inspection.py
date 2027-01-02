import importlib.util
from pathlib import Path
import unittest
spec = importlib.util.spec_from_file_location('sf_strace', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_sf_strace.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class SfStraceTests(unittest.TestCase):
    def test_overlap_and_skipped_calls(self):
        text = ('[pid 1] 123.1 mmap(NULL, 8192, PROT_READ, MAP_SHARED, 4, 0) = 0x1000\n'
                '[pid 1] 123.2 munmap(0x1000, 8192) = 0\n'
                '[pid 1] 123.3 munmap(0x1000, 8192) = -1 EINVAL\n'
                '[pid 1] 123.4 mmap(NULL, 8192, <unfinished ...>\n'
                '[pid 1] 123.5 mremap(0x1000, 2, 3, 0) = 0x2000\n')
        result = m.inspect(text, 0x2000)
        self.assertIn('overlapping_completed_mmap_munmap=2', result)
        self.assertIn('unfinished_or_resumed_lines=1 mremap_lines=1', result)
        self.assertNotIn('EINVAL', result)
        self.assertIn('overlapping_completed_mmap_munmap=0', m.inspect(text, 0x3000))


if __name__ == '__main__':
    unittest.main()
