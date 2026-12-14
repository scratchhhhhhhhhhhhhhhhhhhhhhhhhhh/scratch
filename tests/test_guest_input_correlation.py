"""Raw input is useful evidence, never a substitute for dispatcher delivery."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('inspector', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_android_tombstones.py')
inspector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inspector)


class GuestInputCorrelationTests(unittest.TestCase):
    def test_realistic_raw_key_and_touch_do_not_prove_dispatch(self):
        text = '''NEXUS_INPUT_EVENTS_BEGIN
[ 123.000] /dev/input/event2: EV_KEY KEY_HOMEPAGE DOWN
[ 123.010] /dev/input/event2: EV_SYN SYN_REPORT 00000000
[ 123.020] /dev/input/event2: EV_KEY KEY_HOMEPAGE UP
[ 123.030] /dev/input/event2: EV_ABS ABS_MT_TRACKING_ID 00000001
[ 123.040] /dev/input/event2: EV_ABS ABS_MT_POSITION_X 00000123
[ 123.050] /dev/input/event2: EV_ABS ABS_MT_POSITION_Y 00000321
[ 123.060] /dev/input/event2: EV_SYN SYN_REPORT 00000000
NEXUS_INPUT_EVENTS_END rc=124
NEXUS_INPUT_DUMPSYS_BEGIN
  FocusedWindows: com.android.launcher3/.uioverrides.QuickstepLauncher
NEXUS_INPUT_DUMPSYS_END rc=0
NEXUS_INPUT_DISPATCH_LOG_BEGIN
InputDispatcher: dispatchKey - keyCode=0x3
InputDispatcher: dispatchMotion - action=0x0
NEXUS_INPUT_DISPATCH_LOG_END rc=0
'''
        result = inspector.correlate_input_evidence(text)
        self.assertTrue(result['capture_complete'])
        self.assertTrue(result['evdev_home'])
        self.assertTrue(result['evdev_touch'])
        self.assertFalse(result['guest_input_verified'])
        self.assertFalse(result['dispatcher_key_verified'])
        self.assertFalse(result['dispatcher_touch_verified'])

    def test_incomplete_and_cross_device_do_not_verify(self):
        text = '''NEXUS_INPUT_EVENTS_BEGIN
[ 1.0] /dev/input/event0: 0001 00ac 00000001
[ 1.1] /dev/input/event1: 0001 00ac 00000000
[ 1.2] /dev/input/event0: 0003 0039 00000001
[ 1.3] /dev/input/event1: 0003 0035 00000100
[ 1.4] /dev/input/event0: 0003 0036 00000100
[ 1.5] /dev/input/event0: 0000 0000 00000000
NEXUS_INPUT_EVENTS_END rc=124
'''
        result = inspector.correlate_input_evidence(text)
        self.assertFalse(result['evdev_home'])
        self.assertFalse(result['evdev_touch'])
        self.assertFalse(inspector.correlate_input_evidence(text.split('NEXUS_INPUT_EVENTS_END')[0])['capture_complete'])

    def test_numeric_evdev_timeout_does_not_join_unrelated_events(self):
        text = '''NEXUS_INPUT_EVENTS_BEGIN
[ 1.0] /dev/input/event0: 0001 00ac 00000001
[ 7.0] /dev/input/event0: 0001 00ac 00000000
[ 8.0] /dev/input/event0: 0003 0039 ffffffff
[ 8.1] /dev/input/event0: 0003 0035 00000001
[ 8.2] /dev/input/event0: 0003 0036 00000001
[ 8.3] /dev/input/event0: 0000 0000 00000000
NEXUS_INPUT_EVENTS_END rc=124
'''
        result = inspector.correlate_input_evidence(text)
        self.assertFalse(result['evdev_home'])
        self.assertFalse(result['evdev_touch'])


if __name__ == '__main__':
    unittest.main()
