import hashlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import stage_reference_frame_trace as trace


class ReferenceFrameTraceTests(unittest.TestCase):
    def test_pinned_marker_and_opt_in(self):
        original = b'#!/system/bin/sh\n' + trace.MARKER + b'echo done\n'
        with patch.object(trace, 'REFERENCE_SHA256', hashlib.sha256(original).hexdigest()):
            result = trace.transform(original)
            self.assertIn(b'nexus.drm_owner_diagnostic=1', result)
            self.assertIn(b'timeout 1600 logcat', result)
            self.assertIn(b'-r 256 -n 2', result)
            self.assertIn(b'NexusUnmapCaller:V', result)
            self.assertIn(b'boot_id=$boot_id', result)
            self.assertIn(b'dumpsys $service', result)
            self.assertEqual(result.count(trace.MARKER), 1)
            with self.assertRaises(ValueError): trace.transform(original + b'modified')
        with self.assertRaises(ValueError): trace.transform(b'unexpected')

    def test_reject_duplicate_marker_even_with_correct_hash(self):
        original = trace.MARKER * 2
        with patch.object(trace, 'REFERENCE_SHA256', hashlib.sha256(original).hexdigest()):
            with self.assertRaises(ValueError): trace.transform(original)


if __name__ == '__main__': unittest.main()
