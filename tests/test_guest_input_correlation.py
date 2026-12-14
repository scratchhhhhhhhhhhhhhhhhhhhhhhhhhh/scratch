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

    def test_recent_queue_is_observation_not_delivery_or_correlation(self):
        text = """NEXUS_INPUT_EVENTS_BEGIN
[ 123.000] /dev/input/event2: EV_KEY KEY_HOMEPAGE DOWN
[ 123.020] /dev/input/event2: EV_KEY KEY_HOMEPAGE UP
[ 123.030] /dev/input/event2: EV_ABS ABS_MT_TRACKING_ID 00000001
[ 123.040] /dev/input/event2: EV_ABS ABS_MT_POSITION_X 00000123
[ 123.050] /dev/input/event2: EV_ABS ABS_MT_POSITION_Y 00000321
[ 123.060] /dev/input/event2: EV_SYN SYN_REPORT 00000000
NEXUS_INPUT_EVENTS_END rc=124
NEXUS_INPUT_DUMPSYS_BEGIN
Input Dispatcher State:
  FocusedWindows:
    displayId=0, name=com.android.launcher3/.uioverrides.QuickstepLauncher
  RecentQueue: length=4
    KeyEvent(deviceId=1, action=DOWN, keyCode=3), age=120ms
    KeyEvent(deviceId=1, action=UP, keyCode=3), age=110ms
    MotionEvent(deviceId=1, action=DOWN), age=100ms
    MotionEvent(deviceId=1, action=UP), age=90ms
  InboundQueue: <empty>
NEXUS_INPUT_DUMPSYS_END rc=0
"""
        result = inspector.correlate_input_evidence(text)
        self.assertTrue(result['evdev_home'])
        self.assertTrue(result['evdev_touch'])
        for name in ('recent_queue_present', 'recent_home_down', 'recent_home_up',
                     'recent_motion_down', 'recent_motion_up'):
            self.assertTrue(result[name], name)
        self.assertFalse(result['dispatcher_key_verified'])
        self.assertFalse(result['dispatcher_touch_verified'])
        self.assertFalse(result['guest_input_verified'])

    def test_recent_queue_outside_successful_dump_is_ignored(self):
        text = """RecentQueue: length=1
  KeyEvent(action=DOWN, keyCode=3), age=2ms
NEXUS_INPUT_DUMPSYS_BEGIN
Input Dispatcher State:
  RecentQueue: length=1
    KeyEvent(action=DOWN, keyCode=3), age=2ms
NEXUS_INPUT_DUMPSYS_END rc=124
"""
        self.assertFalse(inspector.recent_dispatcher_observations(text)['recent_queue_present'])

    def test_proposed_policy_markers_are_not_delivery_evidence(self):
        # Policy interception is before target delivery; these constant
        # markers contain neither window, action, device, nor event time.
        text = """NEXUS_INPUT_EVENTS_BEGIN
[ 123.000] /dev/input/event2: EV_KEY KEY_HOMEPAGE DOWN
[ 123.020] /dev/input/event2: EV_KEY KEY_HOMEPAGE UP
[ 123.030] /dev/input/event2: EV_ABS ABS_MT_TRACKING_ID 00000001
[ 123.040] /dev/input/event2: EV_ABS ABS_MT_POSITION_X 00000123
[ 123.050] /dev/input/event2: EV_ABS ABS_MT_POSITION_Y 00000321
[ 123.060] /dev/input/event2: EV_SYN SYN_REPORT 00000000
NEXUS_INPUT_EVENTS_END rc=124
NEXUS_INPUT_DISPATCH_LOG_BEGIN
[ 123.100]  1000 1000 I NexusInputVerifier: NEXUS_INPUT_DELIVERED type=KEY key=3
[ 123.110]  1000 1000 I NexusInputVerifier: NEXUS_INPUT_DELIVERED type=TOUCH
NEXUS_INPUT_DISPATCH_LOG_END rc=0
"""
        result = inspector.correlate_input_evidence(text)
        self.assertTrue(result['evdev_home'])
        self.assertTrue(result['evdev_touch'])
        self.assertFalse(result['dispatcher_key_verified'])
        self.assertFalse(result['dispatcher_touch_verified'])
        self.assertFalse(result['guest_input_verified'])

    def test_policy_and_pointer_monitor_are_not_launcher_delivery(self):
        text = """NEXUS_INPUT_DISPATCH_LOG_BEGIN
[ 123.100] I/NexusInputVerifier( 1000): NEXUS_INPUT_DELIVERED type=POLICY_KEY key=3
[ 123.110]  1000 1000 I NexusInputVerifier: NEXUS_INPUT_DELIVERED type=POINTER_TOUCH
NEXUS_INPUT_DISPATCH_LOG_END rc=0
"""
        result = inspector.correlate_input_evidence(text)
        self.assertTrue(result['policy_key_marker_observed'])
        self.assertTrue(result['pointer_monitor_marker_observed'])
        self.assertFalse(result['guest_input_verified'])
        incomplete = inspector.correlate_input_evidence(text.replace('rc=0', 'rc=124'))
        self.assertFalse(incomplete['policy_key_marker_observed'])
        self.assertFalse(incomplete['pointer_monitor_marker_observed'])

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
