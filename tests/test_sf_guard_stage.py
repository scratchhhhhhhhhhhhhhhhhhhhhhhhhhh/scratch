import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('sf_guard', Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_sf_guard.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class TestSurfaceFlingerGuard(unittest.TestCase):
    def test_exact_service_only(self):
        rc = b'service surfaceflinger /system/bin/surfaceflinger\n    class core animation\n    user system\n'
        out = m.inject(rc)
        self.assertIn(b'    setenv LD_PRELOAD /system/lib64/libnexus_sf_guard.so\n', out)
        self.assertIn(b'    class core animation\n    user system\n', out)
        with self.assertRaises(ValueError):
            m.inject(out)
        with self.assertRaises(ValueError):
            m.inject(rc + rc)
        with self.assertRaises(ValueError):
            m.inject(b'service other /system/bin/surfaceflinger\n')


if __name__ == '__main__':
    unittest.main()
