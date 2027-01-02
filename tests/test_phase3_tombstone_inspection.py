import gzip
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    'tombs',
    Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_android_tombstones.py',
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class ListingTests(unittest.TestCase):
    def test_only_small_regular_tombstones(self):
        listing = '''/10/100600/1000/1000/tombstone_00/1250/
/11/120777/0/0/tombstone_01/1/
/12/100600/1000/1000/tombstone_02/999999999/
/13/100600/1000/1000/../../malicious/45/
/14/100600/1000/1000/tombstone_03.txt/200/
/15/100600/1000/1000/tombstone_04.pb/200/
'''
        self.assertEqual(mod.parse_listing(listing), ['tombstone_00', 'tombstone_03.txt'])

    def test_raw_crash_listing_rejects_unsafe_and_oversized_entries(self):
        text = ('/10/100600/1000/1000/system_server_watchdog@123.txt.gz/1250/\n'
                '/11/120777/0/0/link/1/\n'
                '/12/100600/0/0/huge/999999999/\n'
                '/13/100600/0/0/bad name/12/\n')
        valid, skipped = mod.bounded_regular_files(text)
        self.assertEqual(valid, [('system_server_watchdog@123.txt.gz', 1250)])
        self.assertEqual(set(skipped), {'link', 'huge', 'bad name'})

    def test_crash_context_identifies_process_and_home_without_claiming_launch(self):
        text = ('I/ActivityManager: other\nE/AndroidRuntime: FATAL EXCEPTION: main\n'
                'E/AndroidRuntime: Process: com.android.networkstack.process, PID: 1030\n'
                'E/AndroidRuntime: java.lang.IllegalStateException: example\n'
                'I/WindowManager: com.android.settings.FallbackHome\n')
        out = mod.extract_log_evidence(text)
        self.assertIn('com.android.networkstack.process', out)
        self.assertIn('IllegalStateException', out)
        self.assertIn('FallbackHome', out)
        self.assertNotIn('Displayed com.android.launcher3', out)
        self.assertIn('com.android.networkstack.process', mod.extract_crash_blocks(text))

    def test_networkstack_lifecycle_is_not_a_guessed_root_cause(self):
        text = ('D NetworkSecurityConfig: default config\n'
                'I am_proc_start: com.android.networkstack.process\n'
                'I am_proc_died: com.android.networkstack.process\n')
        evidence = mod.extract_networkstack_lifecycle(text)
        self.assertIn('am_proc_died', evidence)
        self.assertNotIn('NetworkSecurityConfig', evidence)
        self.assertNotIn('out of memory', evidence)

    def test_zygote_context_preserves_exception_without_inference(self):
        text = ('before\nE Zygote: System zygote died with exception\n'
                'E Zygote: java.lang.RuntimeException: sample\nafter\n')
        evidence = mod.extract_zygote_death_context(text)
        self.assertIn('java.lang.RuntimeException: sample', evidence)
        self.assertNotIn('watchdog caused death', evidence)
        self.assertEqual('', mod.extract_zygote_death_context('zygote started\n'))

    def test_user_home_evidence_is_observation_not_inference(self):
        lines = ('unrelated line\nI UserController: unlock user 0\n'
                 'I WindowManager: FallbackHome\nI ActivityTaskManager: '
                 'Displayed com.android.launcher3/.uioverrides.QuickstepLauncher\n')
        selected = mod.extract_user_home_evidence(lines)
        self.assertNotIn('unrelated', selected)
        self.assertIn('unlock user 0', selected)
        self.assertIn('FallbackHome', selected)
        self.assertIn('QuickstepLauncher', selected)
        self.assertNotIn('USER_UNLOCKED', selected)

    def test_systemui_anr_is_process_scoped_and_events_are_observations(self):
        data = ('----- pid 42 at time -----\nCmd line: com.android.systemui\n'
                '"main" tid=1 Runnable\n  at example.Foo.run(Foo.java:1)\n'
                '"other" tid=2 Runnable\n  at example.Other.run()\n----- end 42 -----\n'
                '----- pid 43 at time -----\nCmd line: system_server\n'
                '"main" tid=1 Runnable\n  at example.Server.run()\n----- end 43 -----\n')
        out = mod.extract_systemui_anr_main(data)
        self.assertIn('Foo.java:1', out)
        self.assertNotIn('example.Other', out)
        self.assertNotIn('example.Server', out)
        self.assertIn('am_anr', mod.extract_anr_events('noisy\nam_anr: SystemUI\n'))
        self.assertNotIn('caused', mod.extract_anr_events('am_anr: SystemUI\n'))

    def test_sf_runtime_evidence_only_uses_dumps_and_preserves_context(self):
        text = ('logcat power mode fake\nNEXUS_SF_DUMP_BEGIN\n'
                'Display device\n  powerMode=2\n'
                'Layer QuickstepLauncher\n  activeBuffer=42\n  alpha=1.0\n'
                'NEXUS_SF_DUMP_END rc=0\nlogcat powerMode=0\n')
        out = mod.extract_sf_runtime_evidence(text)
        self.assertIn('powerMode=2', out)
        self.assertIn('activeBuffer=42', out)
        self.assertIn('alpha=1.0', out)
        self.assertNotIn('fake', out)
        self.assertNotIn('powerMode=0', out)

    def test_anr_process_summary_reports_main_without_causation(self):
        trace = ('----- pid 42 at time -----\nCmd line: system_server\n'
                 '"main" prio=5 tid=1 Blocked\n  at example.Foo.run(Foo.java:1)\n'
                 '"other" prio=5 tid=2 Runnable\n  at example.Other.run()\n'
                 '----- end 42 -----\n')
        summary = mod.extract_anr_process_summaries(trace)
        self.assertIn('Cmd line: system_server', summary)
        self.assertIn('Foo.java:1', summary)
        self.assertNotIn('example.Other', summary)
        self.assertNotIn('caused', summary)
        self.assertEqual('', mod.extract_anr_process_summaries('no process here'))

    def test_resolver_lock_ownership_comes_from_same_process_dump(self):
        data = ('----- pid 42 at time -----\nCmd line: system_server\n'
                '"main" prio=5 tid=1 Blocked\n'
                '  at com.android.server.pm.ComponentResolver.queryProvider(ComponentResolver.java:355)\n'
                '  - waiting to lock <0x123> (a java.lang.Object)\n'
                '"worker" prio=5 tid=8 Runnable\n'
                '  at example.Worker.run(Worker.java:5)\n'
                '  - locked <0x123> (a java.lang.Object)\n'
                '----- end 42 -----\n')
        out = mod.extract_resolver_lock_threads(data)
        self.assertIn('"main"', out)
        self.assertIn('"worker"', out)
        self.assertIn('Worker.java:5', out)
        chained = data.replace('  - locked <0x123> (a java.lang.Object)\n',
                               '  - locked <0x123> (a java.lang.Object)\n'
                               '  - waiting to lock <0x789> (a java.lang.Object)\n'
                               '"holder" prio=5 tid=9 Runnable\n'
                               '  at example.Holder.run(Holder.java:8)\n'
                               '  - locked <0x789> (a java.lang.Object)\n')
        self.assertIn('Holder.java:8', mod.extract_resolver_lock_threads(chained))
        self.assertIn('Worker.java:5', mod.extract_resolver_lock_threads(data.replace('ComponentResolver.queryProvider', 'PermissionManagerService.checkUidPermission')))
        self.assertIn('ComponentResolver.queryProvider', mod.extract_system_server_mains(data))
        self.assertNotIn('No owning thread', out)
        self.assertIn('No owning thread', mod.extract_resolver_lock_threads(data.replace('- locked <0x123>', '- locked <0x456>')))
        self.assertEqual('', mod.extract_resolver_lock_threads(data.replace('Cmd line: system_server', 'Cmd line: other')))
        mixed = data.replace('Cmd line: system_server', 'Cmd line: other\nCmd line: system_server')
        self.assertEqual('', mod.extract_system_server_mains(mixed))
        self.assertEqual('', mod.extract_resolver_lock_threads(mixed))

    def test_hwc_initialization_does_not_assert_success(self):
        evidence = mod.extract_hwc_initialization('noise\nDrmDevice: Failed to get resources\n')
        self.assertIn('Failed to get resources', evidence)
        self.assertNotIn('noise', evidence)
        self.assertNotIn('master acquired', evidence)

    def test_input_evidence_preserves_raw_events_without_claiming_delivery(self):
        text = ('unrelated\nNEXUS_INPUT_DEVICES_BEGIN\nadd device 1: /dev/input/event0\n'
                'name: virtio_input\nNEXUS_INPUT_EVENTS_BEGIN\n'
                '[ 1.0] /dev/input/event0: EV_KEY KEY_A DOWN\nNEXUS_INPUT_EVENTS_END rc=124\n')
        result = mod.extract_input_evidence(text)
        self.assertIn('EV_KEY KEY_A DOWN', result)
        self.assertIn('virtio_input', result)
        self.assertNotIn('unrelated', result)
        self.assertNotIn('guest_input_verified=true', result)
        self.assertIn('FocusedWindow: launcher', mod.extract_input_evidence('FocusedWindow: launcher\n'))

    def test_input_focused_window_preserves_indented_values(self):
        evidence = mod.extract_input_evidence('  FocusedWindows:\n    displayId=0, name=FallbackHome\n\nother\n')
        self.assertIn('displayId=0, name=FallbackHome', evidence)
        self.assertNotIn('other', evidence)

    def test_gate_diagnostic_is_observational(self):
        evidence = mod.extract_launcher_gate_diagnostic('noise\nmCurrentFocus=FallbackHome\n')
        self.assertIn('mCurrentFocus=FallbackHome', evidence)
        self.assertNotIn('noise', evidence)
        self.assertNotIn('gate passed', evidence)

    def test_window_state_reports_draw_without_inference(self):
        evidence = mod.extract_window_state('Window #1 QuickstepLauncher\n  mDrawState=HAS_DRAWN\n')
        self.assertIn('mDrawState=HAS_DRAWN', evidence)
        self.assertNotIn('desktop verified', evidence)

    def test_hotplug_selection_reports_observations_without_inference(self):
        source = ('noise\nNEXUS_DRM_FILE /sys/class/drm/card0-Virtual-1/status\n'
                  'connected\nSurfaceFlinger: display disconnected\n'
                  'drmModeAtomicCommit: permission denied\n')
        result = mod.extract_hotplug_evidence(source)
        self.assertIn('connected', result)
        self.assertIn('permission denied', result)
        self.assertIn('possible_crtcs=0x1', mod.extract_hotplug_evidence('NEXUS_DRM_PROBE_PLANE id=3 possible_crtcs=0x1'))
        self.assertNotIn('noise', result)
        self.assertIn('Y', mod.extract_hotplug_evidence('NEXUS_DRM_EARLY_PARAMETER /sys/module/virtio_gpu/parameters/modeset\nY\n'))
        self.assertNotIn('onHotplug CONNECTED', result)

    def test_allocator_evidence_is_bounded_and_reports_observations(self):
        source = ('noise\ninit: starting service vendor.gralloc-2-0\n'
                  'hwservicemanager: android.hardware.graphics.allocator@2.0::IAllocator/default not registered\n'
                  'android.hardware.graphics.mapper@2.1-impl.so\n')
        evidence = mod.extract_allocator_evidence(source)
        self.assertIn('not registered', evidence)
        self.assertIn('mapper@2.1', evidence)
        self.assertNotIn('noise', evidence)
        self.assertNotIn('Registered android.hardware', evidence)

    def test_composition_evidence_keeps_real_failure_not_metadata_noise(self):
        text = ('NEXUS_SF_DUMP_BEGIN\nclient composition\n'
                'drmModeAtomicCommit: permission denied\n'
                'CompositionEngine: Failed to set layer name: Unsupported (8)\n')
        evidence = mod.extract_composition_evidence(text)
        self.assertIn('client composition', evidence)
        self.assertIn('drmModeAtomicCommit: permission denied', evidence)
        self.assertNotIn('Failed to set layer name', evidence)
        self.assertIn('connected', mod.extract_composition_evidence('NEXUS_DRM_FILE /sys/class/drm/card0-Virtual-1/status\nconnected\n'))
        self.assertIn('vendor-specific state', mod.extract_composition_evidence('-- drm_hwcomposer --\nvendor-specific state\n'))

    def test_deadline_evidence_preserves_observations_not_assumptions(self):
        source = ('noise\nSystemServer: Entered the Android system server!\n'
                  'init: starting service surfaceflinger\n'
                  'ActivityTaskManager: START FallbackHome\n')
        evidence = mod.extract_deadline_evidence(source)
        self.assertIn('Entered the Android system server', evidence)
        self.assertIn('FallbackHome', evidence)
        self.assertNotIn('Displayed', evidence)
        self.assertNotIn('sys.boot_completed', evidence)

    def test_inspects_synthetic_gzipped_ext4_with_and_without_journal_replay(self):
        mkfs = shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        if not mkfs:
            self.skipTest('mkfs.ext4 unavailable')
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tree = root / 'tree'
            (tree / 'tombstones').mkdir(parents=True)
            (tree / 'tombstones/tombstone_00').write_text('pid: 100\nAbort message: synthetic\nbacktrace:\n#00 pc 00\n')
            (tree / 'nexus-graphics-diag.log').write_text('NEXUS_PROPERTY ro.hardware.hwcomposer=drm\n')
            (tree / 'nexus-logcat-tail.log').write_text('sample Watchdog log\n')
            (tree / 'nexus-logcat-tail.meta').write_text('boot_id=test scope=last_completed_not_host_deadline\n')
            (tree / 'system/dropbox').mkdir(parents=True)
            (tree / 'system/dropbox/system_server_watchdog@123.txt.gz').write_bytes(b'raw-dropbox')
            raw = root / 'data.ext4'
            raw.write_bytes(b'\0' * (16 * 1024 * 1024))
            subprocess.run([mkfs, '-q', '-F', '-d', str(tree), str(raw)], check=True, capture_output=True)
            gz = root / 'data.img.gz'
            with raw.open('rb') as src, gzip.open(gz, 'wb') as dst:
                shutil.copyfileobj(src, dst)
            names_raw = mod.inspect(gz, root / 'out-raw', allow_journal_replay=False)
            names_replayed = mod.inspect(gz, root / 'out-replayed', allow_journal_replay=True,
                                         capture_crashes=root / 'ci-diag/native-kernel')
            self.assertEqual(names_raw, ['tombstone_00'])
            self.assertEqual(names_replayed, ['tombstone_00'])
            self.assertTrue((root / 'out-replayed/graphics-diag.log').is_file())
            self.assertEqual((root / 'ci-diag/native-kernel/dropbox/system_server_watchdog@123.txt.gz').read_bytes(), b'raw-dropbox')
            self.assertTrue((root / 'ci-diag/native-kernel/tombstones/tombstone_00').is_file())
            self.assertTrue((root / 'ci-diag/native-kernel/manifest.json').is_file())
            self.assertEqual((root / 'ci-diag/native-kernel/logcat_tail.log').read_text(), 'sample Watchdog log\n')
            self.assertIn('last_completed_not_host_deadline', (root / 'ci-diag/native-kernel/logcat_tail.meta').read_text())


if __name__ == '__main__':
    unittest.main()
