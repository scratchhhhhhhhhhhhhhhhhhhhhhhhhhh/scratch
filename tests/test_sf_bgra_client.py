import hashlib
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('bgra', Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_sf_bgra_client.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class SfBgraClientTest(unittest.TestCase):
    def test_exactly_one_byte_changed_in_verified_fixture(self):
        raw = b'abc' + m.OLD + b'xyz'
        digest = hashlib.sha256(raw).hexdigest()
        out = m.patch(raw, digest)
        self.assertEqual(out, b'abc' + m.NEW + b'xyz')
        self.assertEqual(sum(a != b for a, b in zip(raw, out)), 1)
        with self.assertRaises(ValueError):
            m.patch(raw, '0' * 64)
        duplicated = m.OLD + m.OLD
        with self.assertRaises(ValueError):
            m.patch(duplicated, hashlib.sha256(duplicated).hexdigest())
        with self.assertRaises(ValueError):
            m.patch(b'wrong', hashlib.sha256(b'wrong').hexdigest())


if __name__ == '__main__':
    unittest.main()
