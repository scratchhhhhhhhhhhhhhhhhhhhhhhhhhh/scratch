import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('checkpoint', Path(__file__).with_name('native_waydroid_vm_checkpoint.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class FrameCaptureTests(unittest.TestCase):
    def read(self, data):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'capture.ppm'
            path.write_bytes(data)
            return module.ppm_facts(path)

    def test_white_and_black_captures(self):
        black = self.read(b'P6\n2 1\n255\n' + bytes(6))
        self.assertTrue(black['valid'])
        self.assertEqual(black['non_black_pixels'], 0)
        self.assertFalse(black['above_10_percent_mean_luminance'])
        white = self.read(b'P6\n2 1\n255\n' + bytes([255] * 6))
        self.assertEqual(white['non_black_pixels'], 2)
        self.assertEqual(white['mean_luminance_fraction'], 1.0)
        self.assertTrue(white['above_10_percent_mean_luminance'])

    def test_exact_boundary_and_pixel_whitespace(self):
        exact = self.read(b'P6\n1 1\n255\n' + bytes([255, 0, 0]))
        self.assertGreater(exact['mean_luminance_fraction'], 0.1)
        gray = self.read(b'P6\r\n1 1\r\n255\r\n' + bytes([10, 10, 10]))
        self.assertTrue(gray['valid'])
        self.assertEqual(gray['non_black_pixels'], 1)
        self.assertFalse(gray['above_10_percent_mean_luminance'])
        boundary = self.read(b'P6\n2 1\n255\n' + bytes([51, 51, 51, 0, 0, 0]))
        self.assertEqual(boundary['mean_luminance_fraction'], 0.1)
        self.assertFalse(boundary['above_10_percent_mean_luminance'])

    def test_malformed_capture_is_fail_closed(self):
        for data in (b'P6\n1 1\n255\n\x01', b'P6\n1 1\n255\n\x01\x02\x03X',
                     b'P3\n1 1\n255\n\x01\x02\x03', b'P6\n1 1\n256\n\x01\x02\x03',
                     b'P6\n2000 1\n255\n', b'P6\n1 1\n255'):
            facts = self.read(data)
            self.assertFalse(facts['valid'], facts)
            self.assertEqual(facts['non_black_pixels'], 0)


if __name__ == '__main__':
    unittest.main()
