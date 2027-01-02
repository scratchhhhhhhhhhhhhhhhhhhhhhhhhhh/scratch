import importlib.util
import json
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

    def test_mode_request_is_explicit_and_bounded(self):
        self.assertIn('800x600@60', module.handoff_drm_mode('800x600'))
        self.assertIn('1024x768@60', module.handoff_drm_mode('1024x768'))
        with self.assertRaises(ValueError):
            module.handoff_drm_mode('1920x1080; inject')

    def test_unsafe_mount_requires_explicit_opt_in(self):
        self.assertEqual(module.data_mount_mode('0'), '')
        self.assertEqual(module.data_mount_mode('1'), ' nexus.data_mount=unsafe_diagnostic')
        for value in ('', 'true', '1 other=1'):
            with self.assertRaises(ValueError):
                module.data_mount_mode(value)

    def test_non_default_requires_matching_system_and_vendor_manifests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module.verify_diagnostic_mode_inventory(root, '800x600')
            with self.assertRaises(ValueError):
                module.verify_diagnostic_mode_inventory(root, '1024x768')
            (root / 'derived-vendor.json').write_text(json.dumps({'properties': {'debug.drm.mode.force': '1024x768@60'}}))
            system = root / 'zygote64.json'
            system.write_text(json.dumps({'set_properties': ['debug.drm.mode.force=800x600@60']}))
            with self.assertRaises(ValueError):
                module.verify_diagnostic_mode_inventory(root, '1024x768')
            system.write_text(json.dumps({'set_properties': ['debug.drm.mode.force=1024x768@60']}))
            module.verify_diagnostic_mode_inventory(root, '1024x768')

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

    def test_poll_gate_requires_matching_geometry_and_uses_either_threshold(self):
        base = {'exists': True, 'valid': True, 'header': ['P6', '1024', '768', '255'],
                'non_black_pixels': 78642, 'mean_luminance_fraction': 0.0,
                'uniform_neighbour_fraction': 0.9}
        self.assertFalse(module.scanout_ready_for_input(base))
        self.assertTrue(module.scanout_ready_for_input({**base, 'non_black_pixels': 78643}))
        self.assertTrue(module.scanout_ready_for_input({**base, 'mean_luminance_fraction': 0.07}))
        # The engine's connector mode (boot DY26: 800x600@60 only, within the
        # capture bound) with the same 10%-of-pixels evidence bar.
        engine = {**base, 'header': ['P6', '800', '600', '255'], 'non_black_pixels': 47999}
        self.assertFalse(module.scanout_ready_for_input(engine))
        self.assertTrue(module.scanout_ready_for_input({**engine, 'non_black_pixels': 48000}))
        self.assertTrue(module.scanout_ready_for_input({**engine, 'non_black_pixels': 100000}))
        self.assertTrue(module.scanout_ready_for_input({**engine, 'mean_luminance_fraction': 0.07}))
        self.assertFalse(module.scanout_ready_for_input({**base, 'valid': False, 'mean_luminance_fraction': 0.07}))
        self.assertEqual(module.scanout_sample_path(Path('frame.ppm'), 0), Path('frame.ppm'))
        self.assertEqual(module.scanout_sample_path(Path('frame.ppm'), 15), Path('frame-15.ppm'))

    def test_continuous_sample_discovery_and_exact_threshold(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / 'frame.ppm'
            for name in ('frame.ppm', 'frame-01.ppm', 'frame-100.ppm',
                         'frame-16.ppm.partial', 'frame-invalid.ppm'):
                (base.parent / name).touch()
            self.assertEqual([i for i, _ in module.available_scanout_samples(base)], [0, 1, 100])
        frame = {'valid': True, 'header': ['P6', '1024', '768', '255'],
                 'non_black_pixels': 0, 'mean_luminance_fraction': 0.07,
                 'uniform_neighbour_fraction': 0.9}
        self.assertTrue(module.scanout_ready_for_input(frame))
        self.assertFalse(module.scanout_ready_for_input({**frame, 'mean_luminance_fraction': 0.069999}))

    def test_poll_selection_is_brightest_valid_and_never_fabricates_fallback(self):
        self.assertFalse(module.select_scanout_sample([])['valid'])
        samples = [{'exists': True, 'valid': True, 'mean_luminance_fraction': 0.01},
                   {'exists': True, 'valid': False, 'mean_luminance_fraction': 1},
                   {'exists': True, 'valid': True, 'mean_luminance_fraction': 0.2}]
        self.assertIs(module.select_scanout_sample(samples), samples[2])

    def test_optional_selected_image_capture_does_not_change_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source.ppm'
            output = Path(directory) / 'best.ppm'
            source.write_bytes(b'P6\n1 1\n255\n' + bytes([12, 13, 14]))
            first = {'valid': True, 'mean_luminance_fraction': 0.1}
            second = {'valid': True, 'mean_luminance_fraction': 0.2}
            self.assertFalse(module.retain_selected_scanout(source, first, [first], output))
            self.assertFalse(output.exists())
            self.assertTrue(module.retain_selected_scanout(source, first, [first], output, enabled=True))
            self.assertEqual(output.read_bytes(), source.read_bytes())
            source.write_bytes(b'second')
            self.assertFalse(module.retain_selected_scanout(source, first, [first, second], output, enabled=True))
            self.assertNotEqual(output.read_bytes(), b'second')
            self.assertTrue(module.retain_selected_scanout(source, second, [first, second], output, enabled=True))
            self.assertEqual(output.read_bytes(), b'second')

    def test_malformed_capture_is_fail_closed(self):
        for data in (b'P6\n1 1\n255\n\x01', b'P6\n1 1\n255\n\x01\x02\x03X',
                     b'P3\n1 1\n255\n\x01\x02\x03', b'P6\n1 1\n256\n\x01\x02\x03',
                     b'P6\n2000 1\n255\n', b'P6\n1 1\n255'):
            facts = self.read(data)
            self.assertFalse(facts['valid'], facts)
            self.assertEqual(facts['non_black_pixels'], 0)


    def _frame_800x600(self, pixel):
        rows = bytearray()
        for y in range(600):
            for x in range(800):
                rows.extend(pixel(x, y))
        return b'P6\n800 600\n255\n' + bytes(rows)

    def test_noise_frame_is_rejected_even_when_brightness_passes(self):
        import random
        rng = random.Random(7)
        noise = bytearray(rng.getrandbits(8) for _ in range(800 * 600 * 3))
        facts = self.read(b'P6\n800 600\n255\n' + bytes(noise))
        # The noise clears both brightness bars, which is exactly the gap.
        self.assertGreaterEqual(facts['mean_luminance_fraction'], 0.07)
        self.assertGreaterEqual(facts['non_black_pixels'], 48000)
        self.assertLess(facts['uniform_neighbour_fraction'], 0.05)
        self.assertFalse(module.scanout_ready_for_input(facts))

    def test_structured_bar_frame_is_accepted(self):
        bars = [(255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0),
                (255, 0, 255), (255, 0, 0), (0, 0, 255), (0, 0, 0)]
        def pixel(x, y):
            if y < 450:
                return bars[min(x * 8 // 800, 7)]
            v = x * 255 // 799
            return (v, v, v)
        facts = self.read(self._frame_800x600(pixel))
        self.assertGreater(facts['uniform_neighbour_fraction'], 0.5)
        self.assertTrue(module.scanout_ready_for_input(facts))

    def test_structure_field_is_mandatory_for_the_gate(self):
        frame = {'valid': True, 'header': ['P6', '800', '600', '255'],
                 'non_black_pixels': 480000, 'mean_luminance_fraction': 0.5}
        self.assertFalse(module.scanout_ready_for_input(frame))
        self.assertFalse(module.scanout_ready_for_input({**frame, 'uniform_neighbour_fraction': 0.5}))
        self.assertTrue(module.scanout_ready_for_input({**frame, 'uniform_neighbour_fraction': 0.6}))

if __name__ == '__main__':
    unittest.main()
