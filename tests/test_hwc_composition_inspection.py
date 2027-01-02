import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('hwc', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_hwc_composition.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class HwcInspectionTests(unittest.TestCase):
    def test_kms_trace_preserves_property_mapping_and_commit_errors(self):
        text = ('W/NexusGrallocGuard: kms property id=11 name=ACTIVE\n'
                'unrelated\nW/NexusGrallocGuard: kms atomic rc=-1 errno=22 flags=0x100 objects=1\n'
                'W/NexusGrallocGuard: kms atomic object_id=42 property_id=11 value=1\n')
        out = module.kms_trace(text)
        self.assertIn('name=ACTIVE', out)
        self.assertEqual(out.count('name=ACTIVE'), 1)
        self.assertIn('errno=22', out)
        self.assertIn('property_id=11 value=1', out)
        self.assertIn('kms decoded object_id=42 property=ACTIVE value=1', out)
        self.assertNotIn('unrelated', out)
        self.assertIn('may bypass interposition', module.kms_trace(''))

    def test_hwc_dump_stays_inside_sample(self):
        text = ('-- drm_hwcomposer --\noutside\nNEXUS_SF_DUMP_BEGIN\n'
                '-- drm_hwcomposer --\nlayer=123\n-- other --\notherdata\nNEXUS_SF_DUMP_END rc=0\noutside\n')
        out = module.hwc_dump(text)
        self.assertIn('layer=123', out)
        self.assertNotIn('outside', out)
        self.assertNotIn('otherdata', out)
        self.assertIn('not captured', module.hwc_dump('-- drm_hwcomposer --'))

    def test_hwc_dump_stops_at_allocator_section(self):
        text = ('NEXUS_SF_DUMP_BEGIN\n-- drm_hwcomposer --\n'
                '- Display on: NULL-DISPLAY\nGraphicBufferAllocator buffers:\n'
                'unrelated buffer\nNEXUS_SF_DUMP_END rc=0\n')
        out = module.hwc_dump(text)
        self.assertIn('NULL-DISPLAY', out)
        self.assertNotIn('unrelated buffer', out)

    def test_drm_state_does_not_borrow_other_sections(self):
        text = ('NEXUS_DRM_FILE /sys/kernel/debug/dri/0/state\n'
                'plane[31]: fb=36\nNEXUS_COMPOSITION_END\nunrelated\n'
                'NEXUS_DRM_PROBE_ACTIVE_FB id=36\n')
        out = module.drm_state(text)
        self.assertIn('plane[31]: fb=36', out)
        self.assertIn('ACTIVE_FB id=36', out)
        self.assertNotIn('unrelated', out)

    def test_sysfs_virtual_preserves_values_not_unrelated_paths(self):
        text = ('NEXUS_DRM_FILE /sys/class/drm/card0-Virtual-1/status\nconnected\n'
                'NEXUS_DRM_FILE /sys/class/drm/card0-HDMI-A-1/status\ndisconnected\n'
                'NEXUS_DRM_FILE /sys/class/drm/card0-Virtual-1/enabled\nenabled\n')
        out = module.sysfs_connectors(text)
        self.assertIn('connected', out)
        self.assertIn('enabled', out)
        self.assertNotIn('HDMI', out)
        self.assertNotIn('disconnected', out)

    def test_drm_clients_does_not_borrow_other_sections(self):
        text = ('NEXUS_DRM_FILE /sys/kernel/debug/dri/0/clients\n'
                'master pid\nNEXUS_DRM_FILE /sys/kernel/debug/dri/0/state\n'
                'unrelated\n')
        out = module.drm_clients(text)
        self.assertIn('master pid', out)
        self.assertNotIn('unrelated', out)

    def test_composer_section_is_bounded(self):
        text = ('ignore\nNEXUS_COMPOSER_SERVICE_BEGIN\nNEXUS_COMPOSER_PID 7\n'
                '/dev/dri/card0\nNEXUS_COMPOSER_SERVICE_END\nignore\n')
        out = module.composer_service(text)
        self.assertIn('/dev/dri/card0', out)
        self.assertNotIn('ignore', out)

    def test_init_sequence_is_not_fd_open_order(self):
        text = ("I init: starting service 'vendor.gralloc-2-0'...\n"
                "I init: starting service 'vendor.hwcomposer-2-1'...\n"
                "I app: started com.example\n")
        out = module.startup_sequence(text)
        self.assertIn('vendor.gralloc', out)
        self.assertIn('vendor.hwcomposer', out)
        self.assertNotIn('com.example', out)
        self.assertNotIn('master acquired', out)

    def test_allocator_log_keeps_node_and_failure(self):
        out = module.allocator_log('GRALLOC-GBM: opening /dev/dri/renderD128\n'
                                   'other: unrelated\nhwc-drm-device: DRM/KMS master access required')
        self.assertIn('renderD128', out)
        self.assertIn('master access required', out)
        self.assertNotIn('unrelated', out)

    def test_allocator_distinct_errors_count_without_assuming_cause(self):
        text = ('10.000 140 283 E GRALLOC-GBM: failed to create BO\n'
                '11.000 140 284 E GRALLOC-GBM: failed to create BO\n'
                '12.000 140 284 E libgbm: unsupported format\n'
                '13.000 140 284 I other: unrelated\n')
        result = module.allocator_distinct_errors(text)
        self.assertIn('count=2', result)
        self.assertIn('unsupported format', result)
        self.assertNotIn('unrelated', result)

    def test_guard_master_evidence_does_not_infer_ownership(self):
        text = ('W/NexusGrallocGuard: diagnostic interposer loaded\n'
                'W/NexusGrallocGuard: primary open fd=5 window-open\n'
                'W/NexusGrallocGuard: windowed drop after dumb create fd=5 rc=0 errno=0\n'
                'E/hwc-drm-device: DRM/KMS master access required\n'
                'unrelated line\n')
        result = module.master_guard_log(text)
        self.assertIn('window-open', result)
        self.assertIn('windowed drop after dumb create', result)
        self.assertIn('master access required', result)
        self.assertNotIn('unrelated', result)

    def test_composer_pid_log_matches_exact_pid(self):
        text = ('1796798006.127 162 12 I drm: selected\n'
                '1796798006.130 1620 12 I drm: different\n'
                'E/DRM (  162): failed\nE/DRM (  1620): other\n')
        out = module.composer_process_log(text, '162')
        self.assertIn('selected', out)
        self.assertIn('failed', out)
        self.assertNotIn('different', out)
        self.assertNotIn('other', out)
        self.assertIn('not captured', module.composer_process_log(text, ''))

    def test_hwc_log_does_not_match_irrelevant_global(self):
        self.assertIn('no matching', module.hwc_log('LineageGlobalActionsService'))
        self.assertIn('drmModeAtomicCommit', module.hwc_log('drmModeAtomicCommit failed'))


if __name__ == '__main__':
    unittest.main()
