import sys
from pathlib import Path
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path('guest-os/tools').resolve()))
import stage_reference_animation as animation
import stage_reference_drm_handover as handover

class ReferenceAnimationTests(unittest.TestCase):
    def test_exact_requested_properties_and_no_other_changes(self):
        source = b'keep=1\nlockscreen.disabled=0\n'
        output = handover.rewrite_properties(source, animation.REQUESTED).decode().splitlines()
        self.assertEqual(len(animation.REQUESTED), 7)
        for key, value in animation.REQUESTED.items():
            self.assertEqual(output.count(key + '=' + value), 1)
        self.assertIn('keep=1', output)
        self.assertNotIn('lockscreen.disabled=0', output)
        with self.assertRaises(ValueError):
            handover.rewrite_properties(b'lockscreen.disabled=0\nlockscreen.disabled=1\n', animation.REQUESTED)

    def test_both_partitions_required_and_reported(self):
        calls = []
        def replace(image, path, transform):
            calls.append((image, path, transform(b'keep=1\n')))
            return {'path': path}
        with patch.object(animation.vendor, 'resolve', side_effect=[('/system/build.prop', None), ('/build.prop', None)]), \
             patch.object(animation.handover, 'replace', side_effect=replace):
            result = animation.stage('system', 'vendor')
        self.assertEqual(len(result['partitions']), 2)
        self.assertEqual(len(calls), 2)
        for _, _, payload in calls:
            for key, value in animation.REQUESTED.items():
                self.assertIn((key + '=' + value + '\n').encode(), payload)
        with patch.object(animation.vendor, 'resolve', return_value=None):
            with self.assertRaises(ValueError): animation.stage('system', 'vendor')

if __name__ == '__main__': unittest.main()
