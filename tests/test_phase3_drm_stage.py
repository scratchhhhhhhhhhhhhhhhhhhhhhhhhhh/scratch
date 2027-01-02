import importlib.util
from pathlib import Path
import unittest
import os
import subprocess
import tempfile
import shutil

def _diag_shell():
    """The guest-side shell of the boot diary, as text."""
    source = (Path(__file__).resolve().parents[1] /
              'guest-os/tools/stage_drm_vendor.py').read_text()
    start = source.index("\nDIAG_SH = ")
    body = source[source.index(chr(39) * 3, start) + 3:]
    body = body[:body.index(chr(39) * 3)]
    return body.replace(chr(92) + 'n', chr(10))

spec=importlib.util.spec_from_file_location('stage_drm',Path(__file__).resolve().parents[1]/'guest-os/tools/stage_drm_vendor.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class StageTests(unittest.TestCase):
    def test_sf_map_sampling_is_bounded_and_disposable_opt_in(self):
        source = (Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_drm_vendor.py').read_text()
        workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/android11-drm-vm-disk.yml').read_text()
        script_path = Path(__file__).resolve().parents[1] / 'guest-os/tools/diagnostic_sf_maps.sh'
        script = script_path.read_text()
        self.assertIn('if sf_map_diagnostic:', source)
        self.assertIn('NEXUS_SF_MAP_COLLECTOR_LAUNCH', source)
        self.assertIn("'--sf-map-diagnostic'", source)
        self.assertIn('inputs.sf_map_diagnostic', workflow)
        self.assertIn('max_samples=200 max_bytes=12000000', script)
        self.assertNotIn('kill ', script)
        self.assertNotIn('ptrace', script)
        subprocess.run(['sh', '-n', str(script_path)], check=True)

    def test_baseline_graphics_hints_remain_opt_in_and_unverified(self):
        expected = {
            'ro.surface_flinger.supports_background_blur': '0',
            'debug.sf.disable_blurs': '1', 'ro.sf.blurs_are_expensive': '1',
            'persist.sys.sf.disable_blurs': '1', 'ro.launcher.blur.appLaunch': '0',
            'ro.hwui.drop_shadow_cache_size': '0',
            'debug.hwui.renderer': 'opengl',
            'renderthread.skia.reduceopstasksplitting': 'true',
            'debug.hwui.use_buffer_age': 'false',
        }
        self.assertEqual(m.LIGHTWEIGHT_HWUI_PROPERTIES, expected)
        for key in ('ro.surface_flinger.supports_background_blur',
                    'debug.sf.disable_blurs', 'renderthread.skia.reduceopstasksplitting'):
            self.assertNotIn(key, m.PROPERTIES)
        source = (Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_drm_vendor.py').read_text()
        workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/android11-drm-vm-disk.yml').read_text()
        self.assertIn('if a.lightweight_hwui_diagnostic:', source)
        self.assertIn('properties may be ignored, not certification', workflow)
        for key, value in expected.items():
            self.assertIn(key + '=' + value, workflow)
            self.assertIn(key, m.HOME_DIAG_SH.decode())

    def test_hwui_gl_diagnostic_is_opt_in_and_runtime_sampled(self):
        source = (Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_drm_vendor.py').read_text()
        workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/android11-drm-vm-disk.yml').read_text()
        self.assertNotIn('debug.hwui.renderer', m.PROPERTIES)
        self.assertIn('if a.hwui_gl_diagnostic:', source)
        for value in ('debug.hwui.renderer=opengl', 'ro.opengles.version=196608', 'ro.config.low_ram=false'):
            self.assertIn(value, workflow)
        self.assertIn('NEXUS_FOCUS_PROPERTY', m.HOME_DIAG_SH.decode())
        self.assertIn('not certification', workflow)

    def test_boot_marker_cleanup_is_limited_to_diagnostic_files(self):
        script = m.DIAG_SH.decode()
        self.assertIn('NEXUS_DIAG_BOOT_ID=', script)
        self.assertIn('NEXUS_FRESH_BOOT_COMPLETED boot_id=', script)
        self.assertIn('/data/nexus-focus-draw.log', script)
        self.assertIn('/data/nexus-user-home-0.log', script)
        cleanup = script[script.index('rm -f /data/nexus-current-boot.id'):script.index('LOG=/data/nexus-graphics-diag.log')]
        self.assertNotIn('/data/system/', cleanup)
        self.assertNotIn('/data/anr', cleanup)
        self.assertNotIn('/data/tombstones', cleanup)
        self.assertIn('|| exit 1', cleanup)

    def test_server_lifecycle_starts_before_boot_and_preserves_buffers(self):
        script = m.DIAG_SH.decode()
        self.assertLess(script.index('NEXUS_SERVER_LIFECYCLE_BEGIN'), script.index('if [ $booted -eq 0 ]'))
        self.assertIn('NEXUS_SERVER_LIFECYCLE_CHANGE', script)
        self.assertIn('NEXUS_SERVER_TRANSITION_BEGIN', script)
        self.assertIn('NEXUS_OOM_DMESG_END', script)
        self.assertIn('NEXUS_EARLY_GRAPHICS_PROPERTY', script)
        self.assertIn('persist.sys.sf.disable_blurs', script)
        self.assertIn('NEXUS_LMKD_LOG_END', script)
        self.assertEqual(m.PROPERTIES['ro.zygote.disable_gl_preload'], 'true')
        self.assertIn('for buffer in main system crash', script)
        self.assertIn('"$changes" -lt 4', script)
        self.assertNotIn('logcat -c', script)

    def test_logcat_tail_is_bounded_and_not_claimed_as_deadline(self):
        script = m.DIAG_SH.decode()
        self.assertIn('-d -t 500 -s ActivityTaskManager:V WindowManager:V SurfaceFlinger:V', script)
        self.assertIn('RenderThread:V', script)
        self.assertIn('Watchdog:V', script)
        self.assertIn('scope=last_completed_not_host_deadline', script)
        self.assertIn('"$count" -lt 60', script)

    def test_stack_sampler_is_bounded_and_flag_gated(self):
        script = m.DIAG_SH.decode()
        self.assertIn('NEXUS_STACK_SAMPLER_BEGIN boot_id=$boot_id', script)
        self.assertIn('NEXUS_STACK_SAMPLER_SKIPPED diagnostic_not_enabled', script)
        self.assertIn('nexus.watchdog_stack_diagnostic=1 /proc/cmdline', script)
        self.assertIn('timeout 30 "$dbg" -b "$target_pid"', script)
        self.assertIn('for tag in com.android.launcher3 com.android.settings system_server; do', script)
        self.assertIn('NEXUS_STACK_F', script)
        self.assertIn('"$count" -lt 6', script)
        self.assertNotIn('logcat -c', script)

    def test_watchdog_sample_trigger_is_bounded_and_boot_scoped(self):
        script = m.DIAG_SH.decode()
        self.assertIn('NEXUS_WATCHDOG_TRIGGER_BEGIN boot_id=$boot_id', script)
        self.assertIn("Watchdog: WAITED_HALF", script)
        self.assertIn('"$count" -lt 4', script)
        self.assertIn('kill -3 "$watchdog_pid"', script)
        self.assertIn('nexus.watchdog_stack_diagnostic=1 /proc/cmdline', script)
        self.assertIn('NEXUS_WATCHDOG_SIGNAL_SKIPPED diagnostic_not_enabled', script)
        self.assertIn('/proc/$watchdog_pid/cmdline', script)
        self.assertIn('[ "${1:-}" != system_server ]', script)
        self.assertIn('NEXUS_WATCHDOG_SAMPLE_SKIP', script)
        self.assertIn('logcat -b main -d -v epoch -t 2000', script)
        self.assertNotIn('logcat -c', script)

    def test_focus_home_request_waits_for_observed_unlocked_user(self):
        script = m.HOME_DIAG_SH.decode()
        self.assertIn('dumpsys activity users', script)
        self.assertIn('User #0: state=RUNNING_UNLOCKED', script)
        self.assertIn('[ "$rc" = 0 ] && [ "$unlocked" = true ]', script)
        self.assertIn('NEXUS_UNLOCK_HOME_REQUEST_END', script)
        self.assertIn('NEXUS_UNLOCK_HOME_SETTING name=$setting rc=$setting_rc value=$value', script)
        self.assertLess(script.index('NEXUS_UNLOCK_HOME_SETTING name=$setting'), script.index('NEXUS_UNLOCK_HOME_REQUEST_BEGIN'))
        self.assertIn('"$count" -lt 20', script)
        self.assertIn('never input proof', script.lower())

    def test_post_unlock_home_worker_runs_without_focus_diagnostic(self):
        script = m.HOME_DIAG_SH.decode()
        worker = script[script.index('# A separate bounded worker'):script.index('# Additional focus interventions')]
        self.assertIn('User #0: state=RUNNING_UNLOCKED', worker)
        self.assertIn('timeout 15 am start --user 0 -a android.intent.action.MAIN -c android.intent.category.HOME', worker)
        self.assertIn('"$count" -lt 120', worker)
        self.assertIn("'activity activities' 'window windows' SurfaceFlinger", worker)
        self.assertGreater(worker.index('settings get'), worker.index('NEXUS_POST_UNLOCK_HOME_REQUEST_END'))
        self.assertIn('NEXUS_POST_UNLOCK_KEYGUARD_BEGIN', worker)
        self.assertNotIn('input keyevent', worker)
        self.assertIn(') > /data/nexus-post-unlock-home.log 2>&1 &', worker)
        self.assertIn('wait "$post_unlock_worker"', script)

    def test_postboot_monitor_records_pid_changes_and_bounded_binder_samples(self):
        script = m.DIAG_SH.decode()
        self.assertIn('NEXUS_POSTBOOT_BEGIN boot_id=$boot_id', script)
        self.assertIn('NEXUS_POSTBOOT_PID_CHANGE', script)
        self.assertIn('NEXUS_POSTBOOT_SAMPLE', script)
        self.assertIn('settings get global window_animation_scale', script)
        self.assertIn('NEXUS_POSTBOOT_SETTING name=window_animation_scale', script)
        self.assertIn('for service in activity window input', script)
        self.assertIn('timeout 5 dumpsys "$service" -h', script)
        self.assertIn('"$tick" -lt 120', script)
        self.assertIn('/data/nexus-postboot-monitor.log', script)
        self.assertLess(script.index('if [ $booted -eq 0 ]'), script.index('NEXUS_POSTBOOT_BEGIN'))

    def test_bgra_composition_is_an_explicit_opt_in_allocation_request(self):
        workflow = Path('.github/workflows/android11-drm-vm-disk.yml').read_text()
        self.assertIn('bgra_composition_diagnostic:', workflow)
        self.assertIn('ro.surface_flinger.default_composition_pixel_format=5', workflow)
        self.assertIn('false) composition_props=();;', workflow)
        self.assertIn('"${composition_props[@]}"', workflow)
        self.assertIn('ro.surface_flinger.default_composition_pixel_format', m.HOME_DIAG_SH.decode())
        # No ioctl FourCC rewriting: changing metadata without byte conversion is unsafe.
        guard = Path('guest-os/tools/gralloc_master_guard.c').read_text()
        self.assertNotIn('f.format =', guard)

    def test_launch_lifecycle_buffers_and_conditional_provisioning(self):
        script = m.HOME_DIAG_SH.decode()
        self.assertIn('for buffer in main system crash', script)
        self.assertIn('NEXUS_LAUNCH_TRACE_BEGIN boot_id=', script)
        self.assertIn('NEXUS_PROVISION_BEFORE', script)
        self.assertIn('[ "$rc" = 0 ] && [ "$value" = 0 ]', script)
        self.assertIn('NEXUS_PROVISION_AFTER', script)
        self.assertIn('settings --user 0 put secure lockscreen.disabled 1', script)
        self.assertIn('NEXUS_LOCKSCREEN_GET_RC', script)
        self.assertLess(script.index('NEXUS_FOCUS_COMMAND_END explicit_launcher'), script.index('NEXUS_LAUNCH_TRACE_BEGIN'))

    def test_no_animation_is_opt_in_and_records_each_result(self):
        script = m.HOME_DIAG_SH.decode()
        self.assertIn('nexus.no_animation_diagnostic=1', script)
        for setting in ('window_animation_scale', 'transition_animation_scale', 'animator_duration_scale'):
            self.assertIn(setting, script)
        for field in ('NEXUS_ANIMATION_BEFORE_RC', 'NEXUS_ANIMATION_PUT_RC', 'NEXUS_ANIMATION_AFTER_RC'):
            self.assertIn(field, script)
        self.assertIn('timeout 12 settings put global "$setting" 0.0', script)
        self.assertNotIn('debug.sf.disable_backpressure', script)

    def test_early_home_and_unlock_are_ordered_and_boot_scoped(self):
        script = m.HOME_DIAG_SH.decode()
        early = script[script.index('NEXUS_EARLY_HOME_BEGIN'):script.index('NEXUS_FOCUS_DRAW_BEGIN')]
        self.assertNotIn('am unlock-user', early)
        self.assertNotIn('input keyevent', early)
        self.assertIn('timeout 20 am start --user 0 -a android.intent.action.MAIN -c android.intent.category.HOME', early)
        self.assertLess(early.index('timeout 20 am start --user 0 -a'), early.index('NEXUS_EARLY_HOME_REQUESTS_DONE boot_id='))
        self.assertIn('> /dev/kmsg', early)
        self.assertIn('> /data/nexus-early-home.log 2>&1 &', early)
        self.assertIn(b'on property:sys.boot_completed=1', m.HOME_DIAG_RC)

    def test_focus_draw_is_explicitly_opt_in_and_bounded(self):
        script = m.HOME_DIAG_SH
        self.assertIn(b'nexus.focus_draw_diagnostic=1', script)
        self.assertIn(b'cat /proc/sys/kernel/random/boot_id', script)
        self.assertIn(b'timeout 15 wm dismiss-keyguard', script)
        self.assertIn(b'timeout 20 am start --user 0 -n com.android.launcher3/', script)
        self.assertIn(b'window visible-apps', script)
        self.assertIn(b'NEXUS_SF_DUMP_END rc=$?', script)

    def test_wake_shell_request_is_separate_from_input_capture(self):
        self.assertIn(b'on property:sys.boot_completed=1', m.WAKE_DIAG_RC)
        self.assertNotIn(b'input keyevent', m.WAKE_DIAG_SH)
        wake = m.WAKE_DIAG_SH
        self.assertNotIn(b'input keyevent 82', wake)
        self.assertLess(wake.index(b'wm dismiss-keyguard'), wake.index(b'am start --user 0 -n com.android.launcher3/'))
        self.assertIn(b'NEXUS_POSTBOOT_FOCUS_RC', wake)
        self.assertIn(b'nexus.focus_draw_diagnostic=1', wake)
        self.assertNotIn(b'NEXUS_LAUNCHER_INPUT_CAPTURE_READY', m.WAKE_DIAG_SH)
        self.assertNotIn(b'kill -3', m.WAKE_DIAG_SH)
        self.assertNotIn(b'rm -f /data/anr', m.WAKE_DIAG_SH)
        self.assertEqual(m.HOME_DIAG_SH.count(b'input keyevent'), 0)
        self.assertNotIn(b'input keyevent', m.HOME_DIAG_SH.split(b'NEXUS_INPUT_EVENTS_BEGIN', 1)[1])

    def test_master_trace_is_diagnostic_and_filtered(self):
        self.assertIn(b'nexus.drm_owner_diagnostic=1', m.DIAG_SH)
        self.assertIn(b'NexusGrallocGuard:V hwc-drm-device:V', m.DIAG_SH)
        self.assertIn(b'/data/nexus-master-trace.log', m.DIAG_SH)

    def test_clock_sample_is_bounded_and_diagnostic_only(self):
        script = m.DIAG_SH
        self.assertIn(b'nexus.drm_owner_diagnostic=1', script)
        self.assertIn(b'dumpsys SurfaceFlinger "$option"', script)
        self.assertIn(b'for option in --dispsync --vsync', script)
        self.assertIn(b"for service in display power 'window windows'", script)
        self.assertIn(b'/data/nexus-display-clock.log', script)
        self.assertNotIn(b'setprop debug.sf.no_hw_vsync', script)
        self.assertNotIn(b'setprop debug.sf.vsync_reactor', script)

    def test_composer_trace_only_added_to_guarded_override(self):
        service = m.override_composer_service(b'')
        traced = m.inject_composer_trace(service)
        self.assertIn(b'setenv NEXUS_DRM_TRACE_ONLY 1', traced)
        self.assertIn(b'LD_PRELOAD /vendor/lib64/libnexus_gralloc_guard.so', traced)
        self.assertNotIn(b'NEXUS_DRM_TRACE_ONLY', service)
        with self.assertRaises(ValueError):
            m.inject_composer_trace(b'service other /bin/true\n')

    def test_allocator_guard_is_scoped_to_pinned_service(self):
        src = (b'service vendor.gralloc-2-0 /vendor/bin/hw/android.hardware.graphics.allocator@2.0-service\n'
               b'    class hal\n    user system\n'
               b'service other /vendor/bin/other\n    user system\n')
        result = m.inject_allocator_guard(src)
        self.assertEqual(result.count(b'LD_PRELOAD'), 1)
        self.assertIn(b'LD_PRELOAD /vendor/lib64/libnexus_gralloc_guard.so', result)
        # The allocator is the only process allowed to hold master across its
        # own dumb-buffer ioctl, so its preload must select the windowed
        # mode; every other preloaded process defaults to drop-at-open.
        self.assertIn(b'setenv NEXUS_GUARD_MODE windowed', result)
        self.assertEqual(result.split(b'service other')[1], src.split(b'service other')[1])
        with self.assertRaises(ValueError):
            m.inject_allocator_guard(result)
        with self.assertRaises(ValueError):
            m.inject_allocator_guard(b'service other /vendor/bin/other\n')

    def test_primary_order_wrapper_exact_service_and_opt_in_property(self):
        source = (b'service vendor.gralloc-2-0 /vendor/bin/hw/android.hardware.graphics.allocator@2.0-service\n'
                  b'    class hal\n    user system\n')
        wrapped = m.wrap_allocator_for_primary(source)
        self.assertIn(b'/vendor/bin/nexus-gralloc-wait.sh', wrapped)
        self.assertIn(b'    user system', wrapped)
        with self.assertRaises(ValueError):
            m.wrap_allocator_for_primary(source.replace(b'@2.0-service', b'@2.1-service'))
        self.assertEqual(m.requested_gralloc_primary_node({})['gralloc.gbm.device'], '/dev/dri/card0')
        # The wrapper gates on the composer verifiably holding DRM master in
        # the debugfs clients table; on timeout it starts the allocator
        # anyway, because a masterless gralloc can still allocate while a
        # missing one stops the boot.
        self.assertIn(b'NEXUS_GRALLOC_WAIT_COMPOSER_MASTER', m.GRALLOC_WAIT_SH)
        self.assertIn(b'/sys/kernel/debug/dri/0/clients', m.GRALLOC_WAIT_SH)
        self.assertIn(b'starting-anyway', m.GRALLOC_WAIT_SH)
        # The master verdict must be measured before any userspace claimant
        # starts, so the probe runs even when the gralloc guard is staged;
        # only a note records that the guard branch was present.
        self.assertIn(b'NEXUS_DRM_EARLY_PROBE_GUARD_PRESENT_STILL_PROBING', m.DIAG_SH)
        self.assertNotIn(b'NEXUS_DRM_EARLY_PROBE_SKIPPED_PRIMARY_ORDER', m.DIAG_SH)
        self.assertIn(b'NEXUS_DRM_EARLY_PROBE_END rc=$?', m.DIAG_SH)
        self.assertIn(b'NEXUS_PRIMARY_MONITOR_BEGIN', m.DIAG_SH)

    def test_drm_owner_probe_is_explicitly_opt_in_and_non_mutating(self):
        script = m.DIAG_SH
        self.assertNotIn(b'\x00', script)
        self.assertIn(b'nexus.drm_owner_diagnostic=1', script)
        self.assertIn(b'NEXUS_DRM_OWNER_ERROR_SEEN', script)
        self.assertIn(b'mount -t debugfs debugfs /sys/kernel/debug', script)
        self.assertIn(b'NEXUS_DRM_CLIENTS_SAMPLE', script)
        self.assertIn(b'NEXUS_DRM_OWNER_CLIENTS_IMMEDIATE_BEGIN', script)
        self.assertIn(b'NEXUS_DRM_FDS_SAMPLE', script)
        self.assertIn(b'nexus-drm-probe --render-dumb', script)
        self.assertIn(b'NEXUS_RENDER_DUMB_END rc=$?', script)
        self.assertIn(b'NEXUS_HWC_EARLY_SAMPLE', script)
        self.assertIn(b'NEXUS_SF_DUMP_END rc=$?', script)
        self.assertIn(b'/data/nexus-hwc-early-$delay.log', script)
        self.assertIn(b'/dev/dri/card0|/dev/dri/renderD128', script)
        self.assertIn(b'gralloc_device=$(getprop gralloc.gbm.device)', script)
        self.assertIn(b'/fdinfo/', script)
        self.assertNotIn(b'drmSetMaster', script)

    def test_force_client_experiment_is_exactly_opt_in_and_recorded(self):
        script = m.HOME_DIAG_SH.decode()
        self.assertIn('*" nexus.force_client_diagnostic=1 "*)', script)
        self.assertIn('timeout 10 service call SurfaceFlinger 1008 i32 1', script)
        self.assertIn('NEXUS_FORCE_CLIENT_CALL_RC', script)
        self.assertIn('NEXUS_FORCE_CLIENT_SF_END rc=$?', script)
        self.assertIn('/data/nexus-force-client.log', script)
        self.assertIn('timeout 25 screencap', script)
        self.assertIn('NEXUS_SF_CAPTURE_END delay=$delay rc=$capture_rc', script)
        self.assertIn('NEXUS_RENDER_LOG_END rc=$?', script)

    def test_software_vsync_request_is_opt_in_and_does_not_claim_effect(self):
        requested = m.requested_software_vsync(m.PROPERTIES)
        self.assertEqual(requested['debug.sf.no_hw_vsync'], '1')
        self.assertNotIn('debug.sf.no_hw_vsync', m.PROPERTIES)
        self.assertEqual({k: v for k, v in requested.items() if k != 'debug.sf.no_hw_vsync'}, m.PROPERTIES)
        self.assertIn(b'debug.sf.no_hw_vsync', m.DIAG_SH)

    def test_force_first_present_is_opt_in_and_drives_the_commit_from_sf(self):
        """The forced-first-present experiment detects the composer's card0
        fd, starts SurfaceFlinger immediately (this build's composer logs
        nothing, so the pipeline marker never appears), and fires the
        force-client-composition call three times to drive the composer's
        first atomic commit — the commit the crtc-active-vs-vsync cycle
        never reaches on its own."""
        script = m.DIAG_SH
        self.assertIn(b'nexus.force_first_present=1', script)
        self.assertIn(b'NEXUS_FIRST_PRESENT_COMPOSER pid=', script)
        # DY20: the composer initializes DRM lazily on the first SF client
        # connection, so the marker fires on the HAL process, not an fd.
        self.assertIn(b'service check SurfaceFlinger', script)
        self.assertIn(b'touch /data/local/tmp/nexus-pipeline-ready', script)
        self.assertIn(b'NEXUS_FIRST_PRESENT_MARKER_WITHHELD', script)
        self.assertIn(b'service call SurfaceFlinger 1008 i32 1', script)
        self.assertIn(b'NEXUS_FIRST_PRESENT_CALL$attempt', script)
        self.assertIn(b'NEXUS_FIRST_PRESENT_END', script)
        self.assertIn(b'/data/nexus-first-present.log', script)

    def test_display_preactivate_is_opt_in_kernel_side_and_experimental(self):
        """The pre-activation experiment must be staged inert, gated on the
        cmdline property, drop master before the composer claims it, and never
        touch the SF vsync properties that broke DY7/DY9."""
        script = m.DIAG_SH
        self.assertIn(b'nexus.display_preactivate=1', script)
        self.assertIn(b'nexus-drm-probe --modeset-once', script)
        self.assertIn(b'NEXUS_PREACTIVATE_STATE_AFTER', script)
        self.assertIn(b'NEXUS_PREACTIVATE_LATE', script)
        self.assertIn(b'/data/nexus-preactivate.log', script)
        # The stale marker risk is why the probe, not a logcat watcher, gates
        # the experiment; no software-vsync property may sneak back in.
        self.assertNotIn(b'setprop debug.sf.no_hw_vsync', script)
        probe_source = (Path(__file__).resolve().parents[1] /
                        'guest-os/tools/drm_resource_probe.c').read_bytes()
        self.assertIn(b'--modeset-once', probe_source)
        self.assertIn(b'DRM_IOCTL_MODE_ATOMIC', probe_source)
        self.assertIn(b'DRM_IOCTL_DROP_MASTER', probe_source)
        # A black dumb fallback keeps the scanout gate honest: no test pattern.
        self.assertIn(b'memset(mem,0', probe_source)

    def test_disk_release_cache_prunes_before_publish(self):
        """The rolling release cache caps at 1000 assets; a full cache fails
        every publish and then every boot fetch heal. The publish step must
        prune stale non-kernel assets before uploading its own parts."""
        workflow = (Path(__file__).resolve().parents[1] /
                    '.github/workflows/android11-drm-vm-disk.yml').read_text()
        publish = workflow[workflow.index('Publish disk to the rolling release cache'):]
        publish = publish[:publish.index('- name:', 8) if '- name:' in publish[8:] else len(publish)]
        self.assertIn('caps at 1000 assets', publish)
        self.assertIn('android-vm-linux-kernel-', publish)
        self.assertIn('sort -nu | tail -6', publish)
        self.assertIn('releases/assets/$asset_id', publish)
        # Kernel pins and the newest disk runs survive the prune.
        self.assertIn("case \"$asset_name\" in", publish)

    def test_dex2oat_cpu_set_requires_at_least_two_online_cpus(self):
        workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/android11-drm-vm-disk.yml').read_text()
        for key in ('dalvik.vm.dex2oat-cpu-set', 'dalvik.vm.boot-dex2oat-cpu-set',
                    'dalvik.vm.image-dex2oat-cpu-set'):
            cpus = [int(cpu) for cpu in m.PROPERTIES[key].split(',')]
            self.assertEqual(cpus, [0, 1])
            for online_count in range(2, 9):
                self.assertTrue(all(cpu < online_count for cpu in cpus), key)
            self.assertIn('--set-property ' + key + '=0,1 ', workflow)
        self.assertIn('NEXUS_POSTBOOT_LATINIME_DISABLED', m.DIAG_SH.decode())

    def test_gralloc_device_follows_the_guard_platform_default(self):
        properties = m.requested_gralloc_render_node(m.PROPERTIES)
        self.assertEqual(properties['gralloc.gbm.device'], '/dev/dri/renderD128')
        primary = m.requested_gralloc_primary_node(m.PROPERTIES)
        self.assertEqual(primary['gralloc.gbm.device'], '/dev/dri/card0')
        # The base properties deliberately carry no gralloc device so the
        # property comes from exactly one place: main() pins card0 whenever
        # the drop-at-open guard is staged (the disk workflow always stages
        # it) and leaves the render node only for guardless synthetic
        # fixtures. Boot DY29 proved card0 allocation works masterless (37
        # GPU-backed resources from the guarded allocator) and boot DY31
        # proved the render node yields no GPU resources at all (create=0,
        # software fallback), which leaves the composer nothing scanable.
        # Boot DY30 proved the composer attaches its pipeline and holds
        # master the moment no SF-side mapper claims it first, which the
        # unconditional stage_sf_guard.py step in the disk workflow now
        # guarantees.
        self.assertNotIn('gralloc.gbm.device', m.PROPERTIES)
        self.assertEqual({k: v for k, v in properties.items() if k != 'gralloc.gbm.device'}, m.PROPERTIES)
        self.assertIn(b'gralloc.gbm.device', m.HOME_DIAG_SH)
        source = Path(m.__file__).read_text()
        self.assertIn('if a.gralloc_primary_order_diagnostic or a.gralloc_master_guard:\n        PROPERTIES = requested_gralloc_primary_node(PROPERTIES)\n    else:', source)
        workflow = Path(__file__).resolve().parents[1] / '.github' / 'workflows' / 'android11-drm-vm-disk.yml'
        workflow_text = workflow.read_text()
        self.assertIn('python3 guest-os/tools/stage_sf_guard.py --image candidate/system-runtime.img', workflow_text)
        self.assertNotIn("if [ '${{ inputs.sf_master_guard_diagnostic || false }}' = true ]; then\n            python3 -m unittest discover -s tests -p test_sf_guard_stage.py", workflow_text)

    def test_cert_end_of_run_and_composer_trace_are_unconditional(self):
        script = m.DIAG_SH
        # The certification run must end while the launcher is on screen and
        # the panel must still be lit; both live in the unconditional block
        # because a certification boot carries no diagnostic cmdline flags
        # (the DIAG-scoped copies never execute on such a boot).
        self.assertIn(b'NEXUS_RUN_ENDED_LAUNCHER_DISPLAYED', script)
        self.assertIn(b'stay_on_while_plugged_in 7', script)
        self.assertIn(b'screen_off_timeout 2147483647', script)
        self.assertIn(b'NEXUS_STAYON_APPLIED', script)
        self.assertIn(b'NEXUS_HWC_TRACE', script)
        self.assertIn(b'NEXUS_LAUNCHER_STREAM', script)
        self.assertIn(b'NEXUS_BRINGUP_MARKER_WITHHELD', script)

    def test_insecure_rendering_experiment_is_explicit_and_isolated(self):
        properties, rules = m.requested_rendering_experiment(m.PROPERTIES, m.UEVENTD)
        self.assertEqual(properties['debug.sf.hw'], '0')
        self.assertEqual(properties['persist.sys.setupwizard'], 'DISABLED')
        self.assertEqual(m.PROPERTIES['debug.sf.hw'], '1')
        for line in (b'/dev/dri/* 0666 root graphics',
                     b'/dev/dri/card0 0666 root graphics',
                     b'/dev/dri/renderD128 0666 root graphics',
                     b'/dev/dri/controlD64 0666 root graphics',
                     b'/dev/ion 0666 system system', b'/dev/ashmem 0666 root root'):
            self.assertIn(line, rules)
        self.assertIn(b'/dev/dri/* 0660 system graphics', m.UEVENTD)

    def test_allocator_interface_deduplication_is_scoped_and_idempotent(self):
        line=b'    interface android.hardware.graphics.allocator@2.0::IAllocator default\n'
        rc=(b'service vendor.gralloc-2-0 /vendor/bin/hw/allocator\n'+line+
            b'    class hal animation\n'+line+b'    user system\n\n'
            b'service vendor.other /vendor/bin/other\n'+line+line)
        cleaned=m.deduplicate_allocator_interface(rc)
        self.assertEqual(cleaned.count(line),3)
        self.assertIn(b'    class hal animation\n    user system',cleaned)
        self.assertEqual(m.deduplicate_allocator_interface(cleaned),cleaned)
        repeated=rc+b'service vendor.gralloc-2-0 /vendor/bin/hw/other\n'+line+line
        self.assertEqual(m.deduplicate_allocator_interface(repeated).count(line),4)

    def test_input_and_boot_observation_remain_diagnostic(self):
        self.assertEqual(m.PROPERTIES['ro.surface_flinger.has_HDR_display'], 'false')
        self.assertEqual(m.PROPERTIES['debug.sf.nobootanimation'], '1')
        self.assertEqual(m.PROPERTIES['debug.sf.hw'], '1')
        self.assertEqual(m.PROPERTIES['debug.sf.enable_gl_backpressure'], '1')
        self.assertEqual(m.PROPERTIES['debug.sf.disable_backpressure'], '0')
        # One dex2oat thread: first-boot dexopt starved system_server's main
        # thread on 4 vCPUs and the Watchdog killed system_server and zygote.
        for prop in ('dalvik.vm.dex2oat-threads', 'dalvik.vm.boot-dex2oat-threads', 'dalvik.vm.image-dex2oat-threads'):
            self.assertEqual(m.PROPERTIES[prop], '1')
        self.assertEqual(m.PROPERTIES['debug.sf.latch_unsignaled'], '0')
        self.assertEqual(m.PROPERTIES['ro.hardware.egl'], 'swiftshader')
        self.assertEqual(m.PROPERTIES['ro.hardware.gralloc'], 'gbm')
        self.assertIn(b'NEXUS_HOTPLUG_MODESET_PARAMETER_BEGIN',m.HOME_DIAG_SH)
        self.assertIn(b'NEXUS_WALLPAPER_FILES_BEGIN',m.HOME_DIAG_SH)
        self.assertIn(b'/system/framework/framework-res.apk',m.HOME_DIAG_SH)
        self.assertIn(b'getevent -lt',m.HOME_DIAG_SH)
        self.assertIn(b'NEXUS_LAUNCHER_INPUT_CAPTURE_READY',m.HOME_DIAG_SH)
        self.assertIn(b'NEXUS_LAUNCHER_INPUT_CAPTURE_DONE',m.HOME_DIAG_SH)
        self.assertIn(b'NEXUS_LAUNCHER_GATE_NOT_REACHED',m.HOME_DIAG_SH)
        self.assertIn(b'FocusedWindows:',m.HOME_DIAG_SH)
        self.assertIn(b'mCurrentFocus=',m.HOME_DIAG_SH)
        self.assertIn(b'/data/nexus-hotplug.log',m.HOME_DIAG_SH)
        self.assertIn(b'timeout 15 /vendor/bin/nexus-drm-probe',m.HOME_DIAG_SH)
        self.assertEqual(m.PROPERTIES['ro.surface_flinger.primary_display_orientation'],'ORIENTATION_0')
        self.assertIn(b'dumpsys input',m.HOME_DIAG_SH)
        self.assertIn(b'NEXUS_INPUT_DISPATCH_LOG_BEGIN',m.HOME_DIAG_SH)
        self.assertIn(b'ViewRootImpl', m.HOME_DIAG_SH)
        # The baseline log levels are diagnostic only; no input-consumption claim.
        self.assertNotIn(b'NexusInputVerifier', m.HOME_DIAG_SH)
        self.assertEqual(m.PROPERTIES['log.tag.InputDispatcher'], 'VERBOSE')
        workflow = Path('.github/workflows/android11-drm-vm-disk.yml').read_text()
        for tag in ('InputDispatcher', 'ViewRootImpl', 'EventHub'):
            self.assertNotIn('--set-property log.tag.' + tag + '=DEBUG', workflow)
        for tag in ('ViewRootImpl', 'EventHub'):
            self.assertNotIn('log.tag.' + tag, m.PROPERTIES)
        self.assertNotIn(b'am unlock-user', m.HOME_DIAG_SH)
        self.assertIn(b'NEXUS_USER_BEFORE_BEGIN', m.HOME_DIAG_SH)
        self.assertIn(b'init.svc.bootanim',m.HOME_DIAG_SH)
        self.assertEqual(m.HOME_DIAG_SH.count(b'input keyevent'), 0)
        self.assertNotIn(b'input keyevent', m.HOME_DIAG_SH.split(b'NEXUS_INPUT_EVENTS_BEGIN', 1)[1])

    def test_launcher_gate_requires_focused_window_section(self):
        import re
        script = m.HOME_DIAG_SH.decode()
        found = re.search(r"awk '(.*?)' /data/nexus-launcher-input[.]tmp", script)
        self.assertIsNotNone(found)
        awk = found.group(1)
        focused = ("  FocusedWindows:\n"
                   "    displayId=0, name='Window{1 u0 com.android.launcher3/com.android.launcher3.uioverrides.QuickstepLauncher}'\n"
                   "  TouchStates:\n")
        not_focused = ("  FocusedWindows:\n    displayId=0, name='FallbackHome'\n"
                       "  OtherWindows:\n    displayId=0, com.android.launcher3/QuickstepLauncher\n")
        for text, expected in ((focused, 0), (not_focused, 1)):
            result = subprocess.run(['awk', awk], input=text, text=True, capture_output=True)
            self.assertEqual(result.returncode, expected, result.stderr)

    def test_launcher_gate_retries_handoff_and_parent_waits(self):
        script = m.HOME_DIAG_SH.decode()
        self.assertIn('input_collector=$!', script)
        self.assertIn('wait "$input_collector"', script)
        self.assertGreater(script.index('wait "$input_collector"'),
                           script.index('NEXUS_HOME_START_BEGIN'))
        gate = script[script.index('        gate_no_error_dialog()'):script.index('        echo NEXUS_INPUT_DUMPSYS_BEGIN')]
        with tempfile.TemporaryDirectory() as tmp:
            gate = gate.replace('/data/', tmp + '/').replace('/dev/kmsg', tmp + '/kmsg')
            prelude = r'''#!/bin/sh
count=0
timeout() { shift; "$@"; }
sleep() { /bin/sleep 0.02; }
dumpsys() {
  if [ "$1" = window ]; then
    count=$((count + 1))
    if [ "$count" -eq 1 ]; then
      echo 'mCurrentFocus=Window{1 u0 com.android.settings/.FallbackHome}'
    else
      echo 'mCurrentFocus=Window{2 u0 com.android.launcher3/com.android.launcher3.uioverrides.QuickstepLauncher}'
    fi
  else
    printf "  FocusedWindows:\n    displayId=0, name='Window{2 u0 com.android.launcher3/com.android.launcher3.uioverrides.QuickstepLauncher}'\n  TouchStates:\n"
    if [ "$count" -eq 2 ]; then
      echo "0: name='Window{3 u0 Application Not Responding: com.android.systemui}', visible=true"
    fi
  fi
}
logcat() { echo 'Displayed com.android.launcher3/.uioverrides.QuickstepLauncher'; }
getevent() { /bin/sleep 0.3; }
'''
            result = subprocess.run(['/bin/sh'], input=prelude + gate,
                                    text=True, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('NEXUS_LAUNCHER_GATE_RESULT attempt=2 window_rc=0 input_rc=0 error_dialog=visible next_sleep=10', result.stdout)
            self.assertIn('NEXUS_LAUNCHER_GATE_SAMPLE attempt=3', result.stdout)
            self.assertIn('NEXUS_LAUNCHER_INPUT_CAPTURE_READY', Path(tmp, 'kmsg').read_text())
            self.assertNotIn('NEXUS_LAUNCHER_GATE_NOT_REACHED', result.stdout)

    def test_gate_uses_bounded_backoff_after_dumpsys_timeouts(self):
        script = m.HOME_DIAG_SH.decode()
        self.assertIn('timeout 8 dumpsys window windows > /data/nexus-launcher-window.tmp', script)
        self.assertIn('timeout 8 dumpsys input > /data/nexus-launcher-input.tmp', script)
        self.assertIn('if [ "$win_rc" = 124 ] || [ "$input_rc" = 124 ]; then poll_delay=20; else poll_delay=10; fi', script)
        self.assertIn('sleep "$poll_delay"', script)
        self.assertIn('NEXUS_LAUNCHER_INPUT_CAPTURE_READY', script)

    def test_gralloc_is_staged_with_the_foreign_composer(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        binary=Path('/bin/true')
        if not debugfs or not mkfs or not binary.exists(): self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            for path in ('lib64/hw','etc/init','bin','etc/vintf'): (tree/path).mkdir(parents=True)
            (tree/'build.prop').write_text('ro.hardware.hwcomposer=waydroid\n')
            (tree/'lib64/hw/hwcomposer.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'lib64/hw/gralloc.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'lib64/hw/gralloc.gbm.so').write_bytes(binary.read_bytes())
            (tree/'bin/sh').write_bytes(binary.read_bytes())
            (tree/'etc/init/android.hardware.graphics.composer@2.1-service.rc').write_text('service dummy\n')
            (tree/'etc/init/android.hardware.graphics.allocator@2.0-service.rc').write_text(
                'service vendor.gralloc-2-0 /vendor/bin/hw/allocator\n'
                '    interface android.hardware.graphics.allocator@2.0::IAllocator default\n'
                '    interface android.hardware.graphics.allocator@2.0::IAllocator default\n')
            # A Waydroid HAL defined in its own script, not in init.waydroid.rc:
            # this is the shape that kept restarting on the real image.
            (tree/'system/etc/init').mkdir(parents=True)
            (tree/'system/etc/init/vendor.waydroid.task@1.0-service.rc').write_text(
                'service task-hal-1-0 /vendor/bin/hw/vendor.waydroid.task@1.0-service\n'
                '    class hal\n    user system\n    group system graphics\n')
            (tree/'etc/vintf/manifest.xml').write_text('<manifest><hal><name>vendor.waydroid.display</name></hal></manifest>\n')
            source=root/'source.img';source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            for guest in ('/build.prop','/lib64/hw/hwcomposer.waydroid.so','/lib64/hw/gralloc.waydroid.so',
                          '/lib64/hw/gralloc.gbm.so','/bin/sh',
                          '/system/etc/init/vendor.waydroid.task@1.0-service.rc',
                          '/etc/init/android.hardware.graphics.composer@2.1-service.rc',
                          '/etc/init/android.hardware.graphics.allocator@2.0-service.rc',
                          '/etc/vintf/manifest.xml'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            composer=root/'hwcomposer.drm.so'; composer.write_bytes(binary.read_bytes())
            gralloc=root/'gralloc.gbm.so'; gralloc.write_bytes(b'/bin/false' and binary.read_bytes())
            old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                result=m.stage(source,composer,root/'derived.img',root/'manifest.json',
                               m.sha(source),m.sha(composer),str(gralloc),m.sha(gralloc),binary,m.sha(binary))
                targets=[f['target'] for f in result['files']]
                self.assertIn('/lib64/hw/hwcomposer.drm.so',targets)
                self.assertIn('/lib64/hw/gralloc.gbm.so',targets)
                self.assertIn('/bin/nexus-drm-probe',targets)
                allocator=root/'allocator.rc'
                subprocess.run([debugfs,'-R',f'dump /etc/init/android.hardware.graphics.allocator@2.0-service.rc {allocator}',str(root/'derived.img')],check=True,capture_output=True)
                self.assertEqual(allocator.read_bytes().count(b'interface android.hardware.graphics.allocator@2.0::IAllocator default'),1)
                self.assertEqual(result['foreign_gralloc_sha256'],m.sha(gralloc))
                self.assertIn('task-hal-1-0',result['disabled_services'])
                dumped=root/'task.rc'
                subprocess.run([debugfs,'-R',f'dump /system/etc/init/vendor.waydroid.task@1.0-service.rc {dumped}',str(root/'derived.img')],check=True,capture_output=True)
                self.assertIn(b'    disabled\n',dumped.read_bytes())
                with self.assertRaises(ValueError):
                    m.stage(source,composer,root/'other.img',root/'other.json',
                            m.sha(source),m.sha(composer),gralloc,'0'*64)
            finally: os.environ['PATH']=old

    def test_container_hal_services_are_disabled_not_removed(self):
        sample = (b'service vendor.hwcomposer-2-1 /vendor/bin/hw/android.hardware.graphics'
                  b'.composer@2.1-service\n    override\n    class hal animation\n\n'
                  b'service vendor.waydroid.task@1.0-service /vendor/bin/hw/'
                  b'vendor.waydroid.task@1.0-service\n    class hal\n    user system\n\n'
                  b'on post-fs-data\n    start vendor.waydroid.task@1.0-service\n')
        out, names = m.disable_waydroid_services(sample)
        self.assertEqual(names, ['vendor.waydroid.task@1.0-service'])
        # The definition stays, so the image keeps its own service block; only
        # the start is suppressed, which is what stops the restart storm.
        self.assertIn(b'service vendor.waydroid.task@1.0-service', out)
        self.assertIn(b'    disabled\n', out)
        self.assertIn(b'    user system\n', out)
        self.assertIn(b'on post-fs-data', out)
        # The composer this experiment installs is never disabled.
        self.assertNotIn(b'    override\n    class hal animation\n    disabled', out)
        again, names_again = m.disable_waydroid_services(out)
        self.assertEqual(names_again, [])
        self.assertEqual(again, out)

    def test_property_update_preserves_other_lines_and_prevents_duplicates(self):
        out=m.properties(b'# original\nro.hardware.hwcomposer=waydroid\nother=1\n').decode()
        self.assertIn('# original\n',out)
        self.assertIn('ro.hardware.hwcomposer=drm\n',out)
        self.assertIn('other=1\n',out)
        self.assertEqual(out.count('ro.hardware.gralloc=gbm'),1)
        self.assertEqual(out.count('ro.hardware.egl=swiftshader'),1)
        self.assertEqual(out.count('debug.drm.mode.force=800x600@60'),1)
        self.assertEqual(out.count('drm.hwc.display_primary=Virtual-1'),1)
        self.assertEqual(out.count('vendor.hwc.drm.device=/dev/dri/card0'),1)
        self.assertEqual(out.count('hwc.drm.device=/dev/dri/card0'),2)  # vendor key contains suffix
        with self.assertRaises(ValueError): m.properties(b'ro.hardware.egl=a\nro.hardware.egl=b\n')
        with self.assertRaises(ValueError): m.properties(b'bad\0text')
    def test_stages_synthetic_ext4_without_touching_source(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        binary=Path('/bin/true')
        if not debugfs or not mkfs or not binary.exists(): self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); tree=root/'tree'
            for path in ('lib64/hw','etc/init','bin'): (tree/path).mkdir(parents=True)
            (tree/'build.prop').write_text('ro.hardware.hwcomposer=waydroid\n')
            (tree/'lib64/hw/hwcomposer.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'bin/sh').write_bytes(binary.read_bytes())
            (tree/'etc/init/android.hardware.graphics.composer@2.1-service.rc').write_text('service dummy\n')
            (tree/'etc/vintf').mkdir()
            (tree/'etc/vintf/manifest.xml').write_text(
                '<manifest version="1.0">' + ''.join(
                    f'<hal format="hidl"><name>vendor.waydroid.{name}</name>'
                    f'<version>1.0</version><interface><name>I</name>'
                    f'<instance>default</instance></interface></hal>'
                    for name in ('display','task','window','clipboard'))
                + '<hal><name>android.hardware.audio</name></hal></manifest>\n')
            (tree/'etc/init/init.waydroid.rc').write_text(
                'service vendor.hwcomposer-2-1 /vendor/bin/hw/android.hardware.graphics.composer@2.1-service'
                ' --desktop_file_hint=Waydroid.desktop\n    override\n    class hal animation\n'
                '    user host\n    group system graphics drmrpc\n    capabilities SYS_NICE\n'
                '    onrestart restart surfaceflinger\n')
            source=root/'source.img'; source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            for guest in ('/build.prop','/lib64/hw/hwcomposer.waydroid.so','/bin/sh','/etc/init/android.hardware.graphics.composer@2.1-service.rc','/etc/vintf/manifest.xml','/etc/init/init.waydroid.rc'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            original=m.sha(source); old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                result=m.stage(source,binary,root/'derived.img',root/'manifest.json',original,m.sha(binary))
                # 11 prior stages plus the SwiftShader ini at / (the /system
                # alias is skipped: this minimal tree has no /system dir).
                self.assertEqual(len(result['files']),18)  # +sampler rc and script, +parse-check and perm-dump rc and script
                self.assertEqual(m.sha(source),original)
                with self.assertRaises(FileExistsError): m.stage(source,binary,root/'derived.img',root/'manifest2.json',original,m.sha(binary))
            finally: os.environ['PATH']=old

    def test_vintf_waydroid_hals_are_stripped_without_touching_others(self):
        block=lambda name:(b'<hal format="hidl"><name>vendor.waydroid.'+name+
                            b'</name><version>1.0</version></hal>')
        data=(b'<manifest version="1.0">'+b''.join(block(n) for n in (b'display',b'task',b'window',b'clipboard'))+
              b'<hal><name>android.hardware.audio</name></hal></manifest>')
        out=m.strip_waydroid_hals(data)
        self.assertNotIn(b'vendor.waydroid.',out)
        self.assertIn(b'<name>android.hardware.audio</name>',out)
        self.assertTrue(out.startswith(b'<manifest version="1.0">'))
        # Any count is accepted and reported; a manifest with none is an error.
        removed=[]
        partial=m.strip_waydroid_hals(b'<manifest>'+block(b'display')+b'<hal><name>android.hardware.audio</name></hal></manifest>',removed)
        self.assertNotIn(b'vendor.waydroid.',partial)
        self.assertEqual(removed,['<name>vendor.waydroid.display</name>'])
        three=b'<manifest>'+b''.join(block(n) for n in (b'display',b'task',b'window'))+b'</manifest>'
        self.assertEqual(m.strip_waydroid_hals(three).count(b'<hal'),0)
        with self.assertRaises(ValueError): m.strip_waydroid_hals(b'<manifest><hal><name>android.hardware.audio</name></hal></manifest>')
    def test_declared_sensors_hal_is_dropped_because_its_service_cannot_run(self):
        # A declared-but-dead sensors HAL is worse than none: SensorDevice only
        # waits for one that the manifest declares, so SensorService never
        # connects and system_server's main thread blocks in nativeCreate until
        # the framework watchdog kills it.
        sensors=(b'<hal format="hidl"><name>android.hardware.sensors</name>'
                  b'<transport>hwbinder</transport><version>1.0</version>'
                  b'<interface><name>ISensors</name><instance>default</instance>'
                  b'</interface></hal>')
        keep=b'<hal format="hidl"><name>android.hardware.graphics.composer</name></hal>'
        data=b'<manifest version="1.0">'+sensors+keep+b'</manifest>'
        removed=[]
        out=m.drop_unserviceable_hals(data,removed)
        self.assertNotIn(b'android.hardware.sensors',out)
        self.assertIn(b'android.hardware.graphics.composer',out)
        self.assertEqual(removed,['<name>android.hardware.sensors</name>'])
        # Idempotent, and silent when there is nothing to drop.
        self.assertEqual(m.drop_unserviceable_hals(out),out)
        self.assertEqual(m.drop_unserviceable_hals(keep),keep)
        # A HAL that merely mentions sensors in another interface is untouched.
        other=b'<hal><name>android.hardware.audio</name><interface><name>ISensors</name></interface></hal>'
        self.assertEqual(m.drop_unserviceable_hals(other),other)
    def test_crashing_camera_provider_is_undeclared_and_disabled(self):
        # The camera provider exits with status 1 three seconds after start, so
        # cameraserver loops; it is undeclared like sensors and its service is
        # marked disabled in whichever init script defines it.
        man=(b'<manifest version="1.0">'
             b'<hal format="hidl"><name>android.hardware.camera.provider</name>'
             b'<version>2.4</version></hal>'
             b'<hal format="hidl"><name>android.hardware.camera.device</name></hal>'
             b'</manifest>')
        removed=[]
        out,found=m.drop_camera_hals(man,removed)
        self.assertNotIn(b'camera.provider',out)
        self.assertIn(b'camera.device',out)
        self.assertEqual(found,['<name>android.hardware.camera.provider</name>'])
        self.assertEqual(m.drop_camera_hals(out)[0],out)
        rc=(b'service vendor.camera-provider-2-4 /vendor/bin/hw/provider_64\n'
            b'    class hal\n    user cameraserver\n\n'
            b'on boot\n    start vendor.camera-provider-2-4\n')
        marked,changed=m.disable_camera_provider(rc)
        self.assertEqual(changed,['vendor.camera-provider-2-4'])
        self.assertIn(b'    disabled\n',marked)
        self.assertIn(b'start vendor.camera-provider-2-4',marked)
        # Idempotent, and silent when the service is absent.
        self.assertEqual(m.disable_camera_provider(marked)[1],[])
        self.assertEqual(m.disable_camera_provider(b'service other /bin/x\n')[1],[])
    def test_unserviceable_hals_are_declared_away_but_graphics_kept(self):
        # Every one of these has no working implementation in the container, and
        # a declared-but-absent HAL is what makes a client block on it.
        gone=['sensors','camera.provider','radio','radio.config','radio.deprecated',
              'bluetooth','bluetooth.audio','gnss','nfc','biometrics.fingerprint',
              'biometrics.face','ir','vibrator','thermal','vr']
        keep=['graphics.composer','graphics.allocator','audio','keymaster','gatekeeper','wifi']
        block=lambda n:b'<hal format="hidl"><name>android.hardware.'+n.encode()+b'</name></hal>'
        man=b'<manifest>'+b''.join(block(n) for n in gone+keep)+b'</manifest>'
        removed=[]
        out=m.drop_unserviceable_hals(man,removed)
        self.assertEqual(len(removed),len(gone))
        for n in gone:
            self.assertNotIn(b'android.hardware.'+n.encode()+b'<',out)
        for n in keep:
            self.assertIn(b'android.hardware.'+n.encode()+b'</name>',out)
        # A second pass changes nothing.
        self.assertEqual(m.drop_unserviceable_hals(out),out)
    def test_composer_rc_override_retains_other_services(self):
        original = (b'service vendor.hwcomposer-2-1 /bin/old\n    user system\n'
                    b'    capabilities SYS_NICE\n\nservice other /bin/true\n    user root\n')
        out = m.override_composer_service(original)
        self.assertIn(b'    override\n', out)
        # The composer runs as root again: the uid-system experiment locked
        # it out of DRM master (the probe's SET_MASTER verdicts prove root
        # can claim it, and the gold boot painted pixels under root), while
        # boots 50498478967/50491210183 pinned every non-root variant to a
        # black scanout or worse.
        self.assertIn(b'    user root\n', out)
        self.assertIn(b'    group graphics drmrpc readproc\n', out)
        self.assertIn(b'service other /bin/true\n    user root', out)
        self.assertEqual(out.count(b'service vendor.hwcomposer-2-1'), 1)
        with self.assertRaises(ValueError):
            m.override_composer_service(original + original)

    def test_composer_service_drops_waydroid_desktop_hint_and_host_user(self):
        rc=(b'on post-fs-data\n    mkdir /data/x\n\n'
            b'service vendor.hwcomposer-2-1 /vendor/bin/hw/android.hardware.graphics.composer@2.1-service'
            b' --desktop_file_hint=Waydroid.desktop\n    override\n    class hal animation\n'
            b'    user host\n    group system graphics drmrpc\n    capabilities SYS_NICE\n'
            b'    onrestart restart surfaceflinger\n\nservice other /bin/true\n    user host\n')
        out=m.rewrite_composer_service(rc)
        self.assertNotIn(b'--desktop_file_hint',out)
        self.assertIn(b'    user root\n',out)
        self.assertIn(b'    group graphics drmrpc readproc\n',out)
        self.assertIn(b'on post-fs-data\n    mkdir /data/x\n',out)
        self.assertIn(b'service other /bin/true\n    user host\n',out)
        self.assertEqual(out.count(b'service vendor.hwcomposer-2-1'),1)
        with self.assertRaises(ValueError): m.rewrite_composer_service(b'service vendor.hwcomposer-2-1 /bin/x\n    user host\n')
        with self.assertRaises(ValueError): m.rewrite_composer_service(
            b'service vendor.hwcomposer-2-1 /bin/x\n    user system\n')
    def test_lcd_density_is_pinned_for_framework_boot(self):
        out=m.properties(b'ro.hardware.hwcomposer=waydroid\n').decode()
        self.assertIn('ro.sf.lcd_density=160\n',out)

    def test_symlinked_build_prop_is_followed_not_replaced(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        binary=Path('/bin/true')
        if not debugfs or not mkfs or not binary.exists(): self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            for path in ('lib64/hw','etc/init','bin','etc/vintf'): (tree/path).mkdir(parents=True)
            (tree/'system-build.prop').write_text('ro.hardware.hwcomposer=waydroid\n')
            (tree/'lib64/hw/hwcomposer.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'bin/sh').write_bytes(binary.read_bytes())
            (tree/'etc/init/android.hardware.graphics.composer@2.1-service.rc').write_text('service dummy\n')
            (tree/'etc/init/android.hardware.graphics.allocator@2.0-service.rc').write_text(
                'service vendor.gralloc-2-0 /vendor/bin/hw/allocator\n'
                '    interface android.hardware.graphics.allocator@2.0::IAllocator default\n'
                '    interface android.hardware.graphics.allocator@2.0::IAllocator default\n')
            (tree/'etc/vintf/manifest.xml').write_text('<manifest>'+''.join(
                f'<hal><name>vendor.waydroid.{n}</name></hal>' for n in ('display','task','window','clipboard'))+'</manifest>\n')
            (tree/'etc/init/init.waydroid.rc').write_text(
                'service vendor.hwcomposer-2-1 /vendor/bin/hw/android.hardware.graphics.composer@2.1-service'
                ' --desktop_file_hint=Waydroid.desktop\n    user host\n    group system graphics drmrpc\n'
                '    capabilities SYS_NICE\n')
            source=root/'source.img';source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            subprocess.run([debugfs,'-w','-R','symlink /build.prop /system-build.prop',str(source)],check=True,capture_output=True)
            for guest in ('/system-build.prop','/lib64/hw/hwcomposer.waydroid.so','/bin/sh',
                          '/etc/init/android.hardware.graphics.composer@2.1-service.rc',
                          '/etc/init/android.hardware.graphics.allocator@2.0-service.rc',
                          '/etc/vintf/manifest.xml','/etc/init/init.waydroid.rc'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            subprocess.run([debugfs,'-w','-R','ea_set /build.prop security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                result=m.stage(source,binary,root/'derived.img',root/'manifest.json',m.sha(source),m.sha(binary))
                # skipped now also lists absent optional paths (the camera
                # provider rc among them), so the build.prop entry is found by
                # path rather than by position.
                self.assertIn('/build.prop',[s['path'] for s in result['skipped']])
                targets=[f['target'] for f in result['files']]
                self.assertIn('/system-build.prop',targets)
                self.assertNotIn('/build.prop',targets)
                self.assertEqual(m.kind(root/'derived.img','/build.prop'),'symlink:/system-build.prop')
                dump=root/'prop.out'
                subprocess.run([debugfs,'-R',f'dump /system-build.prop {dump}',str(root/'derived.img')],check=True,capture_output=True)
                self.assertIn(b'ro.hardware.hwcomposer=drm',dump.read_bytes())
            finally: os.environ['PATH']=old

    def test_symlinked_waydroid_init_rc_is_rewritten_at_its_target(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        binary=Path('/bin/true')
        if not debugfs or not mkfs or not binary.exists(): self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            for path in ('lib64/hw','etc/init','bin','etc/vintf','system/etc/init','vendor/etc/init/hw'): (tree/path).mkdir(parents=True)
            (tree/'build.prop').write_text('ro.hardware.hwcomposer=waydroid\n')
            (tree/'lib64/hw/hwcomposer.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'bin/sh').write_bytes(binary.read_bytes())
            (tree/'etc/init/android.hardware.graphics.composer@2.1-service.rc').write_text('service dummy\n')
            (tree/'etc/init/android.hardware.graphics.allocator@2.0-service.rc').write_text(
                'service vendor.gralloc-2-0 /vendor/bin/hw/allocator\n'
                '    interface android.hardware.graphics.allocator@2.0::IAllocator default\n'
                '    interface android.hardware.graphics.allocator@2.0::IAllocator default\n')
            (tree/'etc/vintf/manifest.xml').write_text('<manifest>'+''.join(
                f'<hal><name>vendor.waydroid.{n}</name></hal>' for n in ('display','task','window','clipboard'))+'</manifest>\n')
            (tree/'vendor/etc/init/hw/init.waydroid.rc').write_text(
                'service vendor.hwcomposer-2-1 /vendor/bin/hw/android.hardware.graphics.composer@2.1-service'
                ' --desktop_file_hint=Waydroid.desktop\n    user host\n    group system graphics drmrpc\n'
                '    capabilities SYS_NICE\n')
            source=root/'source.img';source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            subprocess.run([debugfs,'-w','-R','symlink /etc/init/init.waydroid.rc /vendor/etc/init/hw/init.waydroid.rc',
                            str(source)],check=True,capture_output=True)
            for guest in ('/build.prop','/lib64/hw/hwcomposer.waydroid.so','/bin/sh',
                          '/etc/init/android.hardware.graphics.composer@2.1-service.rc',
                          '/etc/init/android.hardware.graphics.allocator@2.0-service.rc','/etc/vintf/manifest.xml',
                          '/vendor/etc/init/hw/init.waydroid.rc','/etc/init/init.waydroid.rc'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                result=m.stage(source,binary,root/'derived.img',root/'manifest.json',m.sha(source),m.sha(binary))
                self.assertEqual(m.kind(root/'derived.img','/etc/init/init.waydroid.rc'),
                                 'symlink:/vendor/etc/init/hw/init.waydroid.rc')
                self.assertIn('/vendor/etc/init/hw/init.waydroid.rc',[f['target'] for f in result['files']])
                dump=root/'rc.out'
                subprocess.run([debugfs,'-R',f'dump /vendor/etc/init/hw/init.waydroid.rc {dump}',
                                str(root/'derived.img')],check=True,capture_output=True)
                text=dump.read_text()
                self.assertNotIn('--desktop_file_hint',text)
                self.assertIn('user root',text)
            finally: os.environ['PATH']=old

    def test_absent_waydroid_init_rc_is_reported_not_required(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        binary=Path('/bin/true')
        if not debugfs or not mkfs or not binary.exists(): self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            for path in ('lib64/hw','etc/init','bin','etc/vintf'): (tree/path).mkdir(parents=True)
            (tree/'build.prop').write_text('ro.hardware.hwcomposer=waydroid\n')
            (tree/'lib64/hw/hwcomposer.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'bin/sh').write_bytes(binary.read_bytes())
            (tree/'etc/init/android.hardware.graphics.composer@2.1-service.rc').write_text('service dummy\n')
            (tree/'etc/init/android.hardware.graphics.allocator@2.0-service.rc').write_text(
                'service vendor.gralloc-2-0 /vendor/bin/hw/allocator\n'
                '    interface android.hardware.graphics.allocator@2.0::IAllocator default\n'
                '    interface android.hardware.graphics.allocator@2.0::IAllocator default\n')
            (tree/'etc/vintf/manifest.xml').write_text('<manifest>'+''.join(
                f'<hal><name>vendor.waydroid.{n}</name></hal>' for n in ('display','task','window','clipboard'))+'</manifest>\n')
            source=root/'source.img';source.write_bytes(bytes(16*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            for guest in ('/build.prop','/lib64/hw/hwcomposer.waydroid.so','/bin/sh',
                          '/etc/init/android.hardware.graphics.composer@2.1-service.rc',
                          '/etc/init/android.hardware.graphics.allocator@2.0-service.rc','/etc/vintf/manifest.xml'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                result=m.stage(source,binary,root/'derived.img',root/'manifest.json',m.sha(source),m.sha(binary))
                skipped={item['path']:item['reason'] for item in result['skipped']}
                self.assertEqual(skipped['/etc/init/init.waydroid.rc'],'absent in this image')
                targets=[f['target'] for f in result['files']]
                self.assertIn('/etc/vintf/manifest.xml',targets)
                self.assertIn('/lib64/hw/hwcomposer.drm.so',targets)
                # The init-directory scan used to read the inode where it meant
                # to read the mode and so reported nothing; every script it saw
                # is now named in the manifest.
                self.assertIn('/etc/init/android.hardware.graphics.composer@2.1-service.rc',
                              result['scanned_init_scripts'])
                # Layers 2 and 3 report what they removed even when an image has
                # nothing to remove, so a boot diff can tell "kept" from "never
                # found".
                self.assertIsInstance(result['removed_feature_xmls'],list)
                self.assertIsInstance(result['removed_apps'],list)
            finally: os.environ['PATH']=old

    def test_guest_path_probe_follows_one_in_image_symlink(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        if not debugfs or not mkfs: self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            (tree/'etc').mkdir(parents=True)
            (tree/'etc/prop.default').write_text('ro.secure=1\n')
            image=root/'v.img';image.write_bytes(bytes(8*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(image)],check=True,capture_output=True)
            subprocess.run([debugfs,'-w','-R','symlink /default.prop /etc/prop.default',str(image)],check=True,capture_output=True)
            old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                self.assertEqual(m.resolve(image,'/default.prop'),('/etc/prop.default','/default.prop'))
                self.assertEqual(m.resolve(image,'/etc/prop.default'),('/etc/prop.default',None))
                self.assertIsNone(m.resolve(image,'/missing'))
            finally: os.environ['PATH']=old

    def test_feature_xmls_that_cannot_be_served_are_removed(self):
        cases=(
            ('android.hardware.audio.xml',False),
            ('android.hardware.wifi.xml',False),
            ('android.hardware.camera.xml',True),
            ('android.hardware.camera.flash-autofocus.xml',True),
            ('android.hardware.telephony.gsm.xml',True),
            ('android.hardware.sensor.compass.xml',True),
            ('android.hardware.bluetooth_le.xml',True),
            ('android.hardware.nfc.xml',True),
            ('android.hardware.location.gps.xml',True),
            ('android.hardware.fingerprint.xml',True),
            ('android.hardware.biometrics.face.xml',True),
            ('android.hardware.consumerir.xml',True),
            ('android.software.print.xml',True),
            ('tablet_core_hardware_camera.xml',True),
            # Not a feature file: directory entries and non-XML payloads.
            ('android.hardware.camera',False),
            ('README.txt',False))
        for name,expected in cases:
            self.assertEqual(m.unwanted_feature_file(name),expected,name)

    def test_the_lock_screen_feature_declaration_is_removed_as_well(self):
        # Property alone is not the whole answer: an app that asks whether this
        # device has a secure lock screen must be told no, or Settings still
        # offers to enrol a PIN, pattern or fingerprint that nothing can unlock.
        self.assertTrue(m.unwanted_feature_file('android.software.secure_lock_screen.xml'))
        for stem in ('android.hardware.fingerprint.xml',
                     'android.hardware.biometrics.face.xml'):
            self.assertTrue(m.unwanted_feature_file(stem), stem)
        # ...while the file that declares the Launcher's own home screen stays.
        self.assertFalse(m.unwanted_feature_file('android.software.home_screen.xml'))

    def test_requested_compiler_filters_staged_in_both_partitions(self):
        keys = ('pm.dexopt.first-boot', 'pm.dexopt.boot', 'pm.dexopt.install',
                'pm.dexopt.bg-dexopt', 'pm.dexopt.core-app', 'pm.dexopt.inactive',
                'pm.dexopt.shared', 'pm.dexopt.cmdline', 'pm.dexopt.ab-ota',
                'dalvik.vm.systemservercompilerfilter', 'dalvik.vm.dex2oat-filter',
                'dalvik.vm.image-dex2oat-filter')
        expected = {key: 'extract' for key in keys}
        expected.update({'dalvik.vm.systemservercompilerfilter': 'extract',
                         'dalvik.vm.dex2oat-filter': 'extract',
                         'dalvik.vm.dex2oat-flags': '--compiler-filter=extract',
                         'dalvik.vm.usejit': 'true', 'dalvik.vm.usejitprofiles': 'false'})
        workflow = Path('.github/workflows/android11-drm-vm-disk.yml').read_text()
        self.assertIn('--diagnostic-extract-filter', workflow)
        for key, value in expected.items():
            self.assertEqual(m.PROPERTIES[key], value)
            self.assertIn('--set-property ' + key + '=' + value, workflow)
            self.assertIn(key, m.DIAG_SH.decode())

    def test_requested_hardware_hints_are_staged_not_proven(self):
        expected = {'ro.radio.noradio': '1', 'ro.telephony.default_network': '0',
                    'keyguard.no_require_sim': 'true'}
        workflow = Path('.github/workflows/android11-drm-vm-disk.yml').read_text()
        for key, value in expected.items():
            self.assertEqual(m.PROPERTIES[key], value)
            self.assertIn('--set-property ' + key + '=' + value, workflow)
            self.assertIn(key, m.DIAG_SH.decode())

    def test_disabled_config_properties_are_removed_not_overridden(self):
        workflow = Path('.github/workflows/android11-drm-vm-disk.yml').read_text()
        source = b'# config.disable_location=true\nconfig.disable_location=true\nconfig.disable_location=false\nconfig.disable_telephony=true\nconfig.disable_cameraservice=true\nconfig.disable_bluetooth=true\nkeep=ok\n'
        result = m.properties(source).decode()
        for key in m.REMOVED_CONFIG_PROPERTIES:
            self.assertNotIn(key, m.PROPERTIES)
            self.assertNotIn('--set-property ' + key + '=', workflow)
            self.assertFalse(any(line.strip().startswith(key + '=') for line in result.splitlines()))
        self.assertIn('# config.disable_location=true', result)
        self.assertIn('keep=ok', result)

    def test_post_boot_home_request_runs_without_focus_diagnostic(self):
        script = m.HOME_DIAG_SH.decode()
        early = script.index('NEXUS_EARLY_HOME_BEGIN')
        diagnostic = script.index('case " $(cat /proc/cmdline) " in')
        self.assertLess(early, diagnostic)
        segment = script[early:diagnostic]
        self.assertNotIn('am unlock-user', segment)
        self.assertNotIn('input keyevent', segment)
        self.assertIn('android.intent.category.HOME', segment)
        self.assertIn(') > /data/nexus-early-home.log 2>&1 &', segment)
        self.assertIn('NEXUS_USER0_UNLOCKED_STATE boot_id=', m.HOME_DIAG_SH.decode())
        self.assertIn('User #0: state=RUNNING_UNLOCKED', m.HOME_DIAG_SH.decode())
        self.assertNotIn('nexus-user0-unlocked-observer.log', script)
        self.assertIn('grep -qE \'User #0: state=RUNNING_UNLOCKED\' /data/nexus-user-before.log', script)
        self.assertEqual(subprocess.run(['sh', '-n'], input=script, text=True).returncode, 0)

    def test_init_boot_marker_does_not_block_init(self):
        rc = m.HOME_DIAG_RC.decode()
        action = rc.split('on property:sys.boot_completed=1', 1)[1]
        self.assertIn('start nexus-boot-marker', action)
        self.assertIn('start nexus-home-trigger', action)
        self.assertNotIn('write /dev/', action)
        marker = m.BOOT_MARKER_SH.decode()
        self.assertIn('timeout 2 /system/bin/sh', marker)
        self.assertIn('> /dev/kmsg', marker)
        self.assertIn('> /dev/ttyS0', marker)
        self.assertEqual(subprocess.run(['sh', '-n'], input=marker, text=True).returncode, 0)


    def test_mini_debug_info_is_off_for_every_dex2oat(self):
        # installd adds --generate-mini-debug-info when this property is true,
        # and the thread that writes that info faults in 32-bit dex2oat on this
        # image, so every compile costs a crashed process and a retry.
        self.assertEqual(m.PROPERTIES['dalvik.vm.dex2oat-minidebuginfo'],'false')
        self.assertEqual(m.PROPERTIES['dalvik.vm.dex2oat-filter'], 'extract')
        self.assertEqual(m.PROPERTIES['dalvik.vm.image-dex2oat-filter'], 'extract')
        self.assertEqual(m.PROPERTIES['debug.generate-debug-info'],'false')

    def test_the_pid_watch_is_not_behind_the_crash_drain_gate(self):
        # The diary once skipped six ticks at a time, and the `continue` that
        # did it also skipped the system_server/zygote pid watch. A boot that
        # lost zygote between two of those ticks produced no death record.
        sh = _diag_shell()
        gate = sh.index('crash_tick=0')
        drain = sh.index('logcat -b crash -d -v brief 2>&1 > /data/nexus-crash.buf')
        close = sh.index('rm -f /data/nexus-fatal.new /data/nexus-fatal.sorted')
        watch = sh.index('NEXUS_ZYGOTE_DIED')
        self.assertLess(gate, drain)
        self.assertLess(close, watch, 'the pid watch must run on every tick')
        self.assertLess(close, sh.index('NEXUS_SS_ALIVE'))

    def test_boot_complete_home_trigger_is_bounded_and_records_result(self):
        self.assertIn(b'on property:sys.boot_completed=1', m.HOME_DIAG_RC)
        self.assertIn(b'start nexus-home-trigger', m.HOME_DIAG_RC)
        self.assertIn(b'timeout 15 am start --user 0', m.HOME_DIAG_SH)
        self.assertNotIn(b'am unlock-user', m.HOME_DIAG_SH)
        self.assertIn(b'NEXUS_USER_BEFORE_BEGIN', m.HOME_DIAG_SH)
        self.assertNotIn(b'am broadcast', m.HOME_DIAG_SH)
        self.assertIn(b'NEXUS_HOME_START_END rc=$?', m.HOME_DIAG_SH)
        self.assertIn(b'timeout 20 dumpsys SurfaceFlinger', m.HOME_DIAG_SH)
        self.assertIn(b'timeout 10 dmesg', m.HOME_DIAG_SH)
        self.assertIn(b'timeout 15 lshal', m.HOME_DIAG_SH)
        self.assertIn(b'init.svc.vendor.gralloc-2-0', m.HOME_DIAG_SH)
        self.assertIn(b'android.hardware.graphics.allocator@2.0-service', m.HOME_DIAG_SH)
        self.assertIn(b'NEXUS_ALLOCATOR_LSHAL_END rc=$rc', m.HOME_DIAG_SH)
        self.assertIn(b'init.svc.vendor.hwcomposer-2-1', m.HOME_DIAG_SH)
        self.assertIn(b'/proc/$pid/maps', m.HOME_DIAG_SH)
        self.assertIn(b'timeout 15 logcat -d', m.HOME_DIAG_SH)
        self.assertLess(m.HOME_DIAG_SH.index(b'NEXUS_COMPOSITION_BEGIN'), m.HOME_DIAG_SH.index(b'NEXUS_USER_BEFORE_BEGIN'))
        self.assertIn(b'debug.drm.mode.force', m.HOME_DIAG_SH)
        self.assertIn(b'/sys/kernel/debug/dri/0/state', m.HOME_DIAG_SH)
        self.assertIn(b'NEXUS_SF_DUMP_END rc=$?', m.HOME_DIAG_SH)
        self.assertIn(b'ro.build.display.id ro.product.brand ro.custom.version', m.HOME_DIAG_SH)
        self.assertIn(b'activity users', m.HOME_DIAG_SH)
        proc = subprocess.run(['sh', '-n'], input=m.HOME_DIAG_SH.decode(), text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_diagnostic_does_not_pin_system_server_to_one_cpu(self):
        sh = _diag_shell()
        self.assertIn('/data/nexus-drm-early.log', sh)
        self.assertIn('timeout 15 /vendor/bin/nexus-drm-probe', sh)
        self.assertIn('/sys/devices/system/cpu/online', sh)
        self.assertIn('echo "$online" > "$f"', sh)
        self.assertNotIn('taskset -a -p 0x2 "$sp"', sh)
        self.assertNotIn('echo 0-1 > "$f"', sh)
        proc = subprocess.run(['sh', '-n'], input=sh, text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_watchdog_main_capture_filters_system_log_and_searches_all_anrs(self):
        sh = _diag_shell()
        self.assertIn('logcat -b system -d -v brief -t 12000', sh)
        self.assertIn('NEXUS_WATCHDOG_MAIN', sh)
        self.assertIn('main (annotated )?stack trace:', sh)
        self.assertIn('for trace in $(ls -t /data/anr/anr_*', sh)
        self.assertIn('NEXUS_WATCHDOG_ANR_MAIN', sh)

    def test_post_boot_user_home_samples_are_bounded_and_observational(self):
        sh = _diag_shell()
        start = sh.index('NEXUS_HOME_READY >/dev/kmsg')
        end = sh.index('            continue', start)
        capture = sh[start:end]
        self.assertIn('for delay in 0 30', capture)
        self.assertIn('timeout 15 dumpsys $cmd', capture)
        self.assertIn('activity users', capture)
        self.assertIn('activity activities', capture)
        self.assertIn('window windows', capture)
        self.assertIn('ls -lZ /dev/dri /dev/graphics', capture)
        self.assertIn('resolve-activity --brief --user 0', capture)
        self.assertIn(') &', capture)
        self.assertNotIn('am unlock-user', capture)
        self.assertNotIn('am start', capture)
        proc = subprocess.run(['sh', '-n'], input=sh, text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_keyguard_is_disabled_by_property_not_by_patching_framework(self):
        # Part 2 of the mission: no lock screen, keyguard swipe, PIN/pattern or
        # biometric prompt. Every one of these is a property a framework class
        # already reads, so nothing is patched and nothing is invented.
        self.assertEqual(m.PROPERTIES['ro.lockscreen.disable.default'],'true')
        self.assertEqual(m.PROPERTIES['lockscreen.disabled'],'1')
        self.assertEqual(m.PROPERTIES['keyguard.no_require_sim'],'true')
        self.assertEqual(m.PROPERTIES['sys.lockscreen.disabled'], '1')
        self.assertEqual(m.PROPERTIES['ro.radio.noradio'], '1')
        self.assertEqual(m.PROPERTIES['ro.carrier'], 'wifi-only')
        self.assertEqual(m.PROPERTIES['ro.setupwizard.mode'],'DISABLED')
        self.assertEqual(m.PROPERTIES['ro.crypto.state'],'unencrypted')
        self.assertEqual(m.PROPERTIES['ro.crypto.type'],'none')
        self.assertNotIn('qemu.hw.mainkeys', m.PROPERTIES)
        self.assertIn('--set-property qemu.hw.mainkeys=1', Path('.github/workflows/android11-drm-vm-disk.yml').read_text())
        # Privileged-permission enforcement is downgraded to its log mode, so a
        # debloated priv-app or a removed permission XML cannot abort the
        # framework with System.exit().
        self.assertEqual(m.PROPERTIES['ro.control_privapp_permissions'],'log')
        # The Launcher is the thing being measured; it must not be removable.
        self.assertIn('Launcher3',m.KEPT_APPS)
        self.assertFalse(m.unwanted_app_dir('Launcher3.apk'))

    def test_the_power_hal_declaration_follows_its_binary(self):
        # Declared-but-unserved is the failure that stalls StartPowerManager, so
        # the declaration is only kept when init has something to start.
        man=(b'<manifest><hal format="hidl"><name>android.hardware.power</name>'
             b'<version>1.0</version></hal>'
             b'<hal format="hidl"><name>android.hardware.light</name></hal></manifest>')
        kept,dropped=m.drop_power_hal_if_binary_missing(man,True)
        self.assertEqual(dropped,[])
        self.assertIn(b'android.hardware.power',kept)
        kept,dropped=m.drop_power_hal_if_binary_missing(man,False)
        self.assertEqual(len(dropped),1)
        self.assertNotIn(b'android.hardware.power',kept)
        # The unrelated declaration survives either way.
        self.assertIn(b'android.hardware.light',kept)

    def test_the_power_hal_is_not_swept_away_with_the_waydroid_services(self):
        # PowerManagerService binds android.hardware.power@1.0::IPower/default
        # in startOtherServices. Every Waydroid HAL service is disabled by a
        # blanket sweep, which took the power HAL with it: the boot then sat in
        # StartPowerManager while hwservicemanager retried ctl.interface_start
        # forever. The composer and the power HAL are the two exceptions.
        rc = (b"service vendor.power /vendor/bin/hw/"
              b"android.hardware.power@1.0-service.waydroid\n    class hal\n"
              b"service vendor.light /vendor/bin/hw/"
              b"android.hardware.light@2.0-service.waydroid\n    class hal\n"
              b"service vendor.health /vendor/bin/hw/"
              b"android.hardware.health@2.0-service.waydroid\n    class hal\n"
              b"service vendor.hwcomposer-2-1 /vendor/bin/hw/hwcomposer.waydroid\n"
              b"    class hal\n")
        out,names = m.disable_waydroid_services(rc)
        # The power, health and light HALs all stay: BatteryService blocks on
        # IHealth from startCoreServices exactly as PowerManagerService blocks
        # on IPower, and LightsService is on the path to a lit display.
        self.assertEqual(names,[])
        rc2 = (b"service vendor.other /vendor/bin/hw/x.waydroid\n    class hal\n")
        _,others = m.disable_waydroid_services(rc2)
        self.assertEqual(others,['vendor.other'])
        body = out
        for hint in (b'power@1.0-service.waydroid', b'health@2.0-service.waydroid'):
            self.assertIn(hint, body)
        self.assertNotIn(b'disabled',body)
        self.assertGreaterEqual(m.KEPT_WAYDROID_SERVICES.count('vendor.hwcomposer-2-1'),1)

    def test_the_apk_list_keeps_contacts_provider(self):
        # TeleService is a headless backend now, not bloatware; the UI apps are.
        for name in ('Dialer','Camera2','Gallery2','Music','Calendar',
                     'Email','DeskClock','Contacts','Bluetooth','NfcNci','PrintSpooler'):
            self.assertTrue(m.unwanted_app_dir(name+'.apk'),name)
            self.assertTrue(m.unwanted_app_dir(name),name+' directory form')
        # ContactsProvider backs Google account sync and must survive.
        self.assertFalse(m.unwanted_app_dir('ContactsProvider.apk'))
        self.assertFalse(m.unwanted_app_dir('ContactsProvider'))
        # An app whose name merely starts with a removed one is not matched:
        # removal is by exact stem, not by prefix.
        for name in ('BluetoothMidiService.apk','WebView.apk','Launcher3.apk',
                     'Settings.apk','PermissionController.apk'):
            self.assertEqual(m.unwanted_app_dir(name), name=='BluetoothMidiService.apk')
        # Split APKs are matched by their base name.
        self.assertTrue(m.unwanted_app_dir('Camera2-split_config.en.apk'))

    def test_removal_lists_cover_every_named_app(self):
        # User-facing bloatware: every one of these must go.
        named=('InCallUI Dialer Messaging Stk CarrierDefaultApp SimAppDialog '
               'Camera2 Snap Aperture Gallery2 Music Eleven AudioFX Recorder FM2 '
               'PhotoTable BasicDreams LiveWallpapersPicker Calendar Etar Email '
               'ExactCalculator DeskClock Contacts Bluetooth BluetoothMidiService '
               'NfcNci BuiltInPrintService PrintSpooler PrintRecommendationService '
               'EmergencyInfo Tag').split()
        self.assertEqual(len(named),32)
        missing=[n for n in named if n not in m.UNWANTED_APPS]
        self.assertEqual(missing,[])
        self.assertNotIn('ContactsProvider',m.UNWANTED_APPS)

    def test_headless_telephony_backends_survive_while_their_ui_goes(self):
        # SystemServer binds TelecomLoaderService to com.android.server.telecom
        # during startOtherServices, and the phone services in TeleService are
        # resolved at boot, so those APKs stay even with no radio. Their UI
        # counterparts are removed, so no phone app reaches the Launcher.
        for backend in ('Telecom','TeleService','MmsService','BlockedNumberProvider',
                        'CarrierConfig','ContactsProvider'):
            self.assertIn(backend,m.KEPT_APPS)
            self.assertNotIn(backend,m.UNWANTED_APPS)
            self.assertFalse(m.unwanted_app_dir(backend+'.apk'),backend)
        for ui in ('Dialer','Messaging','InCallUI','Contacts','Stk','SimAppDialog'):
            self.assertTrue(m.unwanted_app_dir(ui+'.apk'),ui)
        # Nothing may appear in both lists.
        self.assertEqual(set(m.UNWANTED_APPS) & set(m.KEPT_APPS),set())

    def test_feature_and_app_discovery_reads_a_guest_image(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        if not debugfs or not mkfs: self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            for path in ('etc/permissions','app','priv-app','system/priv-app','vendor/app'): (tree/path).mkdir(parents=True)
            # Advertised-and-unservable, and advertised-and-served.
            (tree/'etc/permissions/android.hardware.camera.xml').write_text('<permissions/>')
            (tree/'etc/permissions/android.hardware.sensor.xml').write_text('<permissions/>')
            (tree/'etc/permissions/android.hardware.wifi.xml').write_text('<permissions/>')
            # An APK that goes and two that stay.
            (tree/'app/Camera2').mkdir();(tree/'app/Camera2/Camera2.apk').write_text('x')
            (tree/'vendor/app/Camera2').mkdir();(tree/'vendor/app/Camera2/Camera2.apk').write_text('x')
            (tree/'app/WebView').mkdir();(tree/'app/WebView/WebView.apk').write_text('x')
            (tree/'system/priv-app/ContactsProvider').mkdir()
            (tree/'system/priv-app/ContactsProvider/ContactsProvider.apk').write_text('x')
            image=root/'v.img';image.write_bytes(bytes(32*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(image)],check=True,capture_output=True)
            old=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old
            try:
                def debug(cmd,write=False):
                    p=subprocess.run([debugfs,*(['-w'] if write else []),'-R',cmd,str(image)],
                                     capture_output=True,text=True,check=True,stdin=subprocess.DEVNULL)
                    return p.stdout
                features,apps=m.find_removals(image,debug)
                self.assertEqual(sorted(features),['/etc/permissions/android.hardware.camera.xml',
                                                   '/etc/permissions/android.hardware.sensor.xml'])
                self.assertEqual(apps,['/app/Camera2', '/vendor/app/Camera2'])
                inventory = m._debloat.inventory_apps(image, debug)
                self.assertIn('Camera2', inventory['/vendor/app'])
                self.assertIn('WebView', inventory['/app'])
                # The wifi file and the two kept APKs are still there.
                self.assertEqual(m.kind(image,'/etc/permissions/android.hardware.wifi.xml'),'regular')
                self.assertEqual(m.kind(image,'/app/WebView'),'directory')
                self.assertEqual(m.kind(image,'/system/priv-app/ContactsProvider'),'directory')
            finally: os.environ['PATH']=old

    def test_stage_removes_unservable_features_and_apps_and_reports_them(self):
        debugfs=shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
        mkfs=shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
        binary=Path('/bin/true')
        if not debugfs or not mkfs or not binary.exists(): self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tree=root/'tree'
            for path in ('lib64/hw','etc/init','bin','etc/vintf','etc/permissions','app/Camera2',
                         'system/priv-app/ContactsProvider'):
                (tree/path).mkdir(parents=True)
            (tree/'build.prop').write_text('ro.hardware.hwcomposer=waydroid\n')
            (tree/'lib64/hw/hwcomposer.waydroid.so').write_bytes(binary.read_bytes())
            (tree/'bin/sh').write_bytes(binary.read_bytes())
            (tree/'etc/init/android.hardware.graphics.composer@2.1-service.rc').write_text('service dummy\n')
            (tree/'etc/init/android.hardware.graphics.allocator@2.0-service.rc').write_text(
                'service vendor.gralloc-2-0 /vendor/bin/hw/allocator\n'
                '    interface android.hardware.graphics.allocator@2.0::IAllocator default\n'
                '    interface android.hardware.graphics.allocator@2.0::IAllocator default\n')
            (tree/'etc/vintf/manifest.xml').write_text('<manifest><hal><name>vendor.waydroid.display</name></hal></manifest>\n')
            # One file each layer should keep and one each it should remove.
            (tree/'etc/permissions/android.hardware.wifi.xml').write_text('<permissions/>')
            (tree/'etc/permissions/android.hardware.camera.xml').write_text('<permissions/>')
            (tree/'app/Camera2/Camera2.apk').write_text('x')
            (tree/'system/priv-app/ContactsProvider/ContactsProvider.apk').write_text('x')
            source=root/'source.img';source.write_bytes(bytes(32*1024*1024))
            subprocess.run([mkfs,'-q','-F','-d',str(tree),str(source)],check=True,capture_output=True)
            for guest in ('/build.prop','/lib64/hw/hwcomposer.waydroid.so','/bin/sh',
                          '/etc/init/android.hardware.graphics.composer@2.1-service.rc',
                          '/etc/init/android.hardware.graphics.allocator@2.0-service.rc',
                          '/etc/vintf/manifest.xml','/etc/permissions/android.hardware.camera.xml',
                          '/etc/permissions/android.hardware.wifi.xml'):
                subprocess.run([debugfs,'-w','-R',f'ea_set {guest} security.selinux u:object_r:vendor_file:s0',str(source)],check=True,capture_output=True)
            composer=root/'hwcomposer.drm.so'; composer.write_bytes(binary.read_bytes())
            old_path=os.environ.get('PATH','')
            os.environ['PATH']=str(Path(debugfs).parent)+os.pathsep+old_path
            try:
                result=m.stage(source,composer,root/'derived.img',root/'manifest.json',
                               m.sha(source),m.sha(composer))
                out=root/'derived.img'
                self.assertEqual(result['removed_feature_xmls'],
                                 ['/etc/permissions/android.hardware.camera.xml'])
                self.assertEqual(result['removed_apps'],['/app/Camera2'])
                self.assertEqual(m.kind(out,'/etc/permissions/android.hardware.camera.xml'),'absent')
                self.assertEqual(m.kind(out,'/app/Camera2'),'absent')
                # What must survive did.
                self.assertEqual(m.kind(out,'/etc/permissions/android.hardware.wifi.xml'),'regular')
                self.assertEqual(m.kind(out,'/system/priv-app/ContactsProvider'),'directory')
                self.assertEqual(m.kind(out,'/system/priv-app/ContactsProvider/ContactsProvider.apk'),'regular')
            finally: os.environ['PATH']=old_path

    def test_requested_device_rules(self):
        self.assertIn(b'/dev/graphics/* 0660 system graphics',m.UEVENTD)
        self.assertIn(b'/dev/dri/* 0660 system graphics',m.UEVENTD)
        self.assertIn(b'/dev/dri/card0 0666 system graphics',m.UEVENTD)
        self.assertIn(b'/dev/dri/renderD128 0666 system graphics',m.UEVENTD)
        # Android 11 searches device permission rules in reverse order.
        self.assertLess(m.UEVENTD.index(b'/dev/dri/*'), m.UEVENTD.index(b'/dev/dri/card0'))
        self.assertLess(m.UEVENTD.index(b'/dev/dri/*'), m.UEVENTD.index(b'/dev/dri/renderD128'))
        self.assertIn(b'/dev/binder 0666 root root',m.UEVENTD)
        self.assertIn(b'/dev/input/* 0666 system input',m.UEVENTD)
        self.assertIn(b'grants every app access to raw input',m.UEVENTD)

    def test_sf_timeline_collector_is_removed(self):
        # The census (sampler T/Y rows over the whole run) replaces it; boot
        # 53269579210 showed it wrote only its BEGIN line.
        script = m.DIAG_SH.decode()
        self.assertNotIn('> /data/nexus-sf-timeline.log', script)
        self.assertNotIn('NEXUS_SF_TL_', script)

    def test_diag_script_has_no_extglob_inside_expansions(self):
        # Boot 53269579210: `${tline#*(}` is an extended-glob in mksh, the
        # device's /system/bin/sh. It left a quote open, DIAG_SH exited at the
        # diary loop, and init killed every collector the script had started.
        # dash and bash read the same text as a literal, so only mksh catches it.
        import re
        for name in ('DIAG_SH', 'PARSE_CHECK_SH', 'PERM_DUMP_SH'):
            text = getattr(m, name).decode()
            self.assertIsNone(re.search(r'\$\{[^}\n]*[*+?@!]\(', text), name)

    def test_parse_check_covers_every_staged_diagnostic_script(self):
        text = m.PARSE_CHECK_SH.decode()
        for path in ('/vendor/bin/nexus-graphics-diag.sh', '/vendor/bin/nexus-task-sampler.sh',
                     '/system/bin/nexus-sf-wait.sh'):
            self.assertIn(path, text)
        self.assertIn('/system/bin/sh -n', text)
        self.assertIn('/data/nexus-parse-check.log', text)
        self.assertIn("install(PARSE_CHECK_RC,'/etc/init/nexus-parse-check.rc'", (Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_drm_vendor.py').read_text())

    def test_perm_dump_is_two_snapshots_of_dri_and_clients(self):
        text = m.PERM_DUMP_SH.decode()
        self.assertEqual(text.count('NEXUS_PERM_DUMP n='), 2)
        self.assertEqual(text.count('ls -lZ /dev/dri'), 2)
        self.assertEqual(text.count('cat /sys/kernel/debug/dri/0/clients'), 2)
        # Fifteen lines: the two snapshots plus the debugfs mount rc and the
        # /sys/kernel/debug listing that settle whether the clients node is missing.
        self.assertLessEqual(text.count('\n'), 16)
        self.assertIn("install(PERM_DUMP_RC,'/etc/init/nexus-perm-dump.rc'", (Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_drm_vendor.py').read_text())

    def test_watchdog_trigger_loop_is_bounded_and_writes_liveness_to_data(self):
        script = m.DIAG_SH.decode()
        self.assertIn('timeout 10 logcat -b main -d -v epoch -t 2000', script)
        self.assertIn('logcat -b main -d -v epoch -t 2000', script)
        self.assertIn('NEXUS_WD_ALIVE tick=$tick', script)
        self.assertIn('>> /data/nexus-watchdog-trigger.log', script)

    def test_guard_lines_carry_boot_and_epoch_stamps_and_keep_errno(self):
        guard = Path(__file__).resolve().parents[1] / 'guest-os/tools/gralloc_master_guard.c'
        text = guard.read_text()
        self.assertIn('CLOCK_BOOTTIME', text)
        self.assertIn('t_boot=%ld.%03ld t_epoch=%ld.%03ld', text)
        self.assertIn('int saved = errno;', text)
        self.assertIn('errno = saved;', text)
        self.assertIn('#define LOG(...) guard_log(__VA_ARGS__)', text)

    def test_test_pattern_pid1_marks_one_second_timer_ticks(self):
        src = (Path(__file__).resolve().parents[1] / 'guest-os/tools/vm_test_pattern.c').read_text()
        self.assertIn('timer_ticks(20);', src)
        self.assertIn('timer_tick i=%d slept_ms=%ld', src)
        self.assertIn('mark("timer_ticks_done");', src)

class TaskSamplerAndConsoleTests(unittest.TestCase):
    """Pins the wedge-isolation contract: the sampler forks nothing and no
    background collector writes the console; the only console writes left are
    main-path stage markers and the lines the host harness gates on."""

    @classmethod
    def setUpClass(cls):
        cls.src = (Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_drm_vendor.py').read_text(encoding='utf-8')
        # The sampler is its own script (SAMPLER_SH), started by init at early-init.
        start = cls.src.index("SAMPLER_SH = b'''")
        end = cls.src.index("\n'''\n", start)
        cls.sampler = cls.src[start:end]

    def test_sampler_is_gated_on_the_harness_flag(self):
        self.assertIn('*nexus.task_sampler=1*)', self.sampler)
        self.assertIn('NEXUS_TASK_SAMPLER_SKIPPED flag_absent', self.sampler)

    def test_sampler_body_forks_nothing_and_writes_no_console(self):
        import re
        body = self.sampler
        self.assertNotIn('/dev/kmsg', body)
        self.assertIsNone(re.search(r'\$\((?!\()', body), 'command substitution forks')
        self.assertNotIn('`', body)
        for command in ('cat ', 'cut ', 'sed ', 'grep ', 'sleep ', 'date', 'wc ', 'tr ', 'awk ', 'timeout ', 'pidof ', 'logcat ', 'getprop ', 'tail ', 'head '):
            self.assertNotIn(command, body, f'sampler body uses {command!r}')
        # rm and mkfifo run once, before the loop, and only to create the FIFO.
        loop = body.index('while [ "$n" -lt 2000 ]')
        self.assertNotIn('rm ', body[loop:])
        self.assertNotIn('mkfifo', body[loop:])

    def test_fdmap_names_pid1_fds_once_at_setup_before_the_loop(self):
        # FDMAP is the only name for PID 1's fds (no readlink in sh). It is one
        # fork, before the loop; the loop itself stays fork-free.
        body = self.sampler
        self.assertIn('/proc/1/fd', body)
        self.assertIn('echo "FDMAP $u fd=$fdn target=$target"', body)
        self.assertLess(body.index('FDMAP $u'), body.index('while [ "$n" -lt 2000 ]'))
        self.assertNotIn('ls -l', body[body.index('while [ "$n" -lt 2000 ]'):])

    def test_sampler_reads_the_counters_the_inspector_parses(self):
        for token in ('echo "C $u $l"', 'echo "I $u $l"', 'echo "F $u"', 'echo "T $u $p $t $state $ut $stt $cpu $w $comm"', 'echo "SELF $self"', '/proc/stat', '/proc/interrupts', '/proc/[0-9]*/task/[0-9]*/stat', 'read -r junk <&9'):
            self.assertIn(token, self.sampler)
        self.assertIn('/data/nexus-task-sampler.log', self.src)

    def test_sampler_records_softirqs_pid1_state_and_r_task_syscalls(self):
        # Per-CPU softirq rows every sample (host computes deltas), PID 1 state,
        # wchan and syscall every sample, and the syscall of every R task.
        for token in ('echo \"S $u $l\"', '/proc/softirqs', 'echo \"P1 $u state=$p1state wchan=${p1wchan:--} sc=$p1sc\"',
                      '/proc/1/wchan', '/proc/1/syscall', '/proc/1/stat', '${s%/stat}/syscall', 'echo \"Y $u $p $t $sc $comm\"'):
            self.assertIn(token, self.sampler, token)
        # Each of those reads redirects stdin from its file after stderr is
        # discarded, so a missing file in the guest is silent.
        for token in ('read -r p1wchan 2>/dev/null < /proc/1/wchan', 'read -r p1sc 2>/dev/null < /proc/1/syscall',
                      'read -r sc 2>/dev/null < '):
            self.assertIn(token, self.sampler, token)

    def test_sampler_keeps_the_full_pid1_syscall_and_has_no_busy_wait(self):
        # The epoll arguments of PID 1 (/proc/1/syscall: number, arg0 = epfd,
        # arg3 = timeout) are the evidence for the epoll question, so the P1 line
        # must keep all of them. The previous build cut the line to its first
        # token, which discarded the arguments before they were ever written.
        self.assertNotIn('p1sc=${p1sc%% *}', self.sampler)
        self.assertIn('echo "P1 $u state=$p1state wchan=${p1wchan:--} sc=$p1sc"', self.sampler)
        # No busy wait: the delay is a ticker written once at setup, and the
        # loop blocks on the FIFO. The old spin read /proc/uptime for 2 s.
        self.assertNotIn('mode=spin', self.sampler)
        self.assertNotIn('while [ "$mode" = spin ]', self.sampler)
        self.assertIn('( while :; do echo t; "$sleeper" 2; done ) >&9', self.sampler)
        body = self.sampler
        loop = body.index('while [ "$n" -lt 2000 ]')
        self.assertLess(body.index('( while :; do'), loop, 'ticker must start before the loop')
        self.assertNotIn('"$sleeper"', body[loop:])
        self.assertIn('read -r junk <&9', body[loop:])

    def test_sampler_records_epoll_fdinfo_and_socket_names_for_pid1(self):
        # EPFD finds PID 1's epoll instances (tfd lines in fdinfo), E prints the
        # registered set every sample (fd, events mask, ino), FDI and EPFD run on
        # full snapshots, and NETU/NETL name the socket inodes once.
        for token in ('tfd:*)', '/proc/1/fdinfo/[0-9]*', 'echo "EPFD $u fds=${epfds# }"',
                      'echo "E $u fd=$e $l"', 'echo "FDI $u fd=$fd $l"', 'echo "NETU $u $l"',
                      '/proc/net/unix', '/proc/net/netlink', 'procs_running*', 'echo "F $u"'):
            self.assertIn(token, self.sampler, token)

    def test_sampler_task_scan_is_adaptive_and_not_every_sample(self):
        # The per-task scan is the expensive part (about 11 s per sample in the
        # saturated guest). It runs on full snapshots, when two or more tasks are
        # runnable, and on every fourth sample.
        self.assertIn('scan=0', self.sampler)
        self.assertIn('[ "$procs" -ge 2 ]', self.sampler)
        self.assertIn('[ $((n % 4)) -eq 0 ]', self.sampler)
        self.assertIn('if [ "$scan" = 1 ]; then', self.sampler)

    def test_kernel_artifact_ships_vmlinux_beside_system_map(self):
        wf = (Path(__file__).resolve().parents[1] / '.github/workflows/android11-vm-kernel.yml').read_text(encoding='utf-8')
        self.assertIn('cp vmlinux ../android-vm-kernel/vmlinux', wf)
        self.assertIn('cp System.map ../android-vm-kernel/System.map', wf)
        self.assertIn('sha256sum vmlinux >> SHA256SUMS.txt', wf)

    def test_sampler_body_is_valid_posix_shell(self):
        import shutil, subprocess, tempfile
        sh = shutil.which('dash') or shutil.which('sh')
        self.assertIsNotNone(sh)
        body = self.sampler.split("b'''", 1)[1]
        with tempfile.NamedTemporaryFile('w', suffix='.sh', delete=False) as f:
            f.write(body)
        try:
            result = subprocess.run([sh, '-n', f.name], capture_output=True, text=True)
        finally:
            os.unlink(f.name)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_sampler_arms_at_early_init_not_after_the_boot_id_check(self):
        # PID 1 start: the sampler is a separate service started by early-init, so
        # it cannot be gated on the boot-ID check or on post-fs-data.
        self.assertIn('on early-init\n    start nexus-task-sampler', self.src)
        self.assertIn('/etc/init/nexus-task-sampler.rc', self.src)
        self.assertIn('/bin/nexus-task-sampler.sh', self.src)
        # install('/bin/...') lands in /vendor/bin on the device (DIAG_RC does the same);
        # the service must exec that device path or init exits it with status 127.
        self.assertIn('service nexus-task-sampler /system/bin/sh /vendor/bin/nexus-task-sampler.sh', self.src)
        diag = self.src[self.src.index("DIAG_SH = b'''"):self.src.index("SAMPLER_SH = b'''")]
        self.assertNotIn('nexus-task-sampler.log', diag)
        self.assertNotIn('NEXUS_TASK_SAMPLER', diag)

    def test_sampler_buffers_until_data_is_mounted_then_migrates(self):
        self.assertIn('data_mounted()', self.sampler)
        self.assertIn('migrate_to_data', self.sampler)
        self.assertIn('/proc/mounts', self.sampler)
        self.assertIn('/data/nexus-task-sampler.log', self.sampler)

    def test_every_remaining_console_write_is_a_stage_marker_or_a_harness_gate(self):
        # Console = gated tokens and stage markers only (the 26). Diagnostic
        # dumps and waits (gralloc wait, RC_EARLY, launcher stream) are /data.
        allowed = ('NEXUS_BOOT_COMPLETED', 'NEXUS_USER0_UNLOCKED_STATE',
                   'NEXUS_LAUNCHER_INPUT_CAPTURE', 'NEXUS_EARLY_HOME_REQUESTS_DONE',
                   'RUN_ENDED_LAUNCHER_DISPLAYED', 'android_home_ready', 'NEXUS_DIAG_',
                   'NEXUS_HOME_READY', 'NEXUS_FRESH_BOOT_COMPLETED')
        lines = [l for l in self.src.split('\n') if '/dev/kmsg' in l]
        self.assertTrue(lines)
        stray = [l.strip()[:120] for l in lines if not any(t in l for t in allowed)]
        self.assertEqual(stray, [], 'collector console writes must go to /data')

    def test_no_token_the_harness_reads_from_the_console_moves_to_data(self):
        import re
        harness = (Path(__file__).resolve().parents[1] / 'tests/native_waydroid_vm_checkpoint.py').read_text(encoding='utf-8')
        gated = set(re.findall(r'NEXUS_[A-Z_0-9]+', harness)) - {
            # Environment and command-line names, not console markers.
            'NEXUS_ANDROID_RUN_SECONDS', 'NEXUS_COLLECT_DATA', 'NEXUS_COW_IN', 'NEXUS_CPUS', 'NEXUS_DISPLAY_PREACTIVATE',
            'NEXUS_DRM_MODE', 'NEXUS_DRM_OWNER_DIAGNOSTIC', 'NEXUS_FOCUS_DRAW_DIAGNOSTIC', 'NEXUS_FORCE_CLIENT_DIAGNOSTIC',
            'NEXUS_FORCE_FIRST_PRESENT', 'NEXUS_KEEP_COW', 'NEXUS_LIVE_SCANOUT_METRICS', 'NEXUS_LIVE_SCANOUT_OUTPUT',
            'NEXUS_LIVE_SCANOUT_REQUEST', 'NEXUS_LIVE_SCANOUT_STATUS', 'NEXUS_LIVE_SETTLE', 'NEXUS_LIVE_WINDOW',
            'NEXUS_NO_ANIMATION_DIAGNOSTIC', 'NEXUS_RAM_MIB', 'NEXUS_RETAIN_SCANOUT_DIAGNOSTIC', 'NEXUS_UNSAFE_DATA_MOUNT',
            'NEXUS_WATCHDOG_STACK_DIAGNOSTIC'}
        moved = [l.strip()[:140] for l in self.src.split('\n')
                 if 'nexus-collector-kmsg' in l and any(tok in l for tok in gated)]
        self.assertEqual(moved, [], 'a marker the harness gates on was moved off the console')
        self.assertIn('NEXUS_FRESH_BOOT_COMPLETED', gated)

    def test_converted_collector_writes_land_in_the_collector_kmsg_file(self):
        self.assertIn('>> /data/nexus-collector-kmsg.log', self.src)
        self.assertIn('NEXUS_WD_TICK', self.src)
        tick = [l for l in self.src.split('\n') if 'NEXUS_WD_TICK' in l and 'echo' in l]
        self.assertTrue(tick)
        self.assertTrue(all('/dev/kmsg' not in l for l in tick), tick)

if __name__=='__main__': unittest.main()
