import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import stage_drmserver_off as d  # noqa: E402

RC = (b'service drm /system/bin/drmserver\n'
      b'    class main\n'
      b'    user drm\n'
      b'    group drm system\n\n'
      b'service surfaceflinger /system/bin/surfaceflinger\n'
      b'    class core\n')


class DrmserverOffTests(unittest.TestCase):
    def test_standard_service_is_renamed_and_disabled(self):
        out = d.disable(RC)
        self.assertIn(b'service nexus-suppressed-drm /system/bin/drmserver\n', out)
        self.assertIn(b'    disabled\n', out)
        self.assertNotIn(b'service drm ', out)
        # The other service is untouched.
        self.assertIn(b'service surfaceflinger /system/bin/surfaceflinger\n    class core\n', out)

    def test_already_suppressed_is_detected_and_not_rewritten_again(self):
        out = d.disable(RC)
        self.assertTrue(d.already_suppressed(out))
        self.assertFalse(d.already_suppressed(RC))

    def test_missing_or_duplicate_definition_fails_closed(self):
        with self.assertRaises(ValueError):
            d.disable(b'service surfaceflinger /system/bin/surfaceflinger\n')
        with self.assertRaises(ValueError):
            d.disable(RC + b'\nservice drm /system/bin/drmserver\n')


if __name__ == '__main__':
    unittest.main()
