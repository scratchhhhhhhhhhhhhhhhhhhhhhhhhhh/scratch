import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('graphics', Path(__file__).resolve().parents[1] / 'guest-os/tools/inspect_graphics_snapshot.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class GraphicsSnapshotTests(unittest.TestCase):
    def test_hwc_focus_dump_is_phase_scoped(self):
        text = ('NEXUS_FOCUS_PHASE before uptime=1\nNEXUS_SF_DUMP_BEGIN phase=before\n'
                '-- drm_hwcomposer --\nStats: 4 frames presented\n-- next section --\nsecret\n'
                'NEXUS_SF_DUMP_END rc=0 phase=before\nNEXUS_FOCUS_PHASE after uptime=2\n'
                'NEXUS_SF_DUMP_BEGIN phase=after\n-- drm_hwcomposer --\nStats: 7 frames presented\n'
                'GraphicBufferAllocator buffers:\nNEXUS_SF_DUMP_END rc=0 phase=after\n')
        before = module.focus_hwc_dump(text, 'before')
        after = module.focus_hwc_dump(text, 'after')
        self.assertIn('4 frames presented', before)
        self.assertNotIn('7 frames presented', before)
        self.assertIn('7 frames presented', after)
        self.assertNotIn('secret', before)
        self.assertIn('unknown', module.focus_hwc_dump('', 'after'))

    def test_focus_and_window_samples_require_matching_boot_ids(self):
        boot = '12345678-1234-1234-1234-123456789abc'
        other = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
        text = 'NEXUS_FOCUS_DRAW_BEGIN boot_id=' + boot + ' uptime=12\n'
        accepted, status = module.boot_scoped_sample(text, boot, 'NEXUS_FOCUS_DRAW_BEGIN')
        self.assertEqual(accepted, text)
        self.assertIn('corroborate', status)
        self.assertEqual(module.boot_scoped_sample(text, other, 'NEXUS_FOCUS_DRAW_BEGIN')[0], '')
        self.assertEqual(module.boot_scoped_sample(text, '', 'NEXUS_FOCUS_DRAW_BEGIN')[0], '')
        self.assertEqual(module.boot_scoped_sample('old content', boot, 'NEXUS_FOCUS_DRAW_BEGIN')[0], '')
        monitor = 'NEXUS_POSTBOOT_BEGIN boot_id=' + boot + ' uptime=3\n'
        self.assertEqual(module.boot_scoped_sample(monitor, boot, 'NEXUS_POSTBOOT_BEGIN')[0], monitor)
        self.assertEqual(module.boot_scoped_sample(monitor, other, 'NEXUS_POSTBOOT_BEGIN')[0], '')
        window = 'NEXUS_USER_HOME_SAMPLE boot_id=' + boot + ' delay=0\n'
        self.assertEqual(module.boot_scoped_sample(window, boot, 'NEXUS_USER_HOME_SAMPLE')[0], window)

    def test_animation_excerpt_preserves_write_and_readback(self):
        text = ('NEXUS_ANIMATION_BEGIN setting=window_animation_scale uptime=1\n'
                'NEXUS_ANIMATION_BEFORE\n1.0\nNEXUS_ANIMATION_BEFORE_RC 0\n'
                'NEXUS_ANIMATION_PUT_RC 124\nNEXUS_ANIMATION_AFTER\n1.0\n'
                'NEXUS_ANIMATION_AFTER_RC 0\nNEXUS_ANIMATION_END setting=window_animation_scale uptime=20\n')
        result = module.animation_excerpt(text)
        self.assertIn('NEXUS_ANIMATION_PUT_RC 124', result)
        self.assertIn('1.0', result)
        self.assertIn('not captured', module.animation_excerpt(''))

    def test_focus_commands_and_temporal_layers_are_separated(self):
        text = ('NEXUS_FOCUS_PHASE before uptime=1\nNEXUS_SF_DUMP_BEGIN\n'
                '+ BufferLayer (FallbackHome)\n  activeBuffer=before\nNEXUS_SF_DUMP_END rc=0\n'
                'NEXUS_FOCUS_COMMAND_BEGIN explicit_launcher\nError: denied\n'
                'NEXUS_FOCUS_COMMAND_END explicit_launcher rc=1\n'
                'NEXUS_FOCUS_PHASE after uptime=2\nNEXUS_SF_DUMP_BEGIN\n'
                '+ BufferLayer (FallbackHome)\n  activeBuffer=after\nNEXUS_SF_DUMP_END rc=0\n'
                'NEXUS_FOCUS_DRAW_END uptime=3\n')
        self.assertIn('Error: denied', module.focus_command_excerpt(text))
        self.assertIn('rc=1', module.focus_command_excerpt(text))
        self.assertNotIn('activeBuffer=after', module.focus_phase(text, 'before'))
        self.assertNotIn('activeBuffer=before', module.focus_phase(text, 'after'))
        self.assertEqual(module.focus_phase(text, 'missing'), '')

    def test_display_power_extracts_state_beyond_long_display_header(self):
        line = 'DisplayDeviceInfo{"Built-in Screen", ' + 'x' * 600 + ', state ON, powerMode=2}'
        result = module.display_power_excerpt('NEXUS_CLOCK_SERVICE_END display rc=0\n' + line + '\nmWakefulness=Awake\n')
        self.assertIn('state ON', result)
        self.assertIn('powerMode=2', result)
        self.assertIn('mWakefulness=Awake', result)
        self.assertIn('rc=0', result)
        self.assertNotIn('mAmbientLux', module.display_power_excerpt('mAmbientLuxState=0.39'))
        self.assertIn('not captured', module.display_power_excerpt(''))

    def test_clock_sample_keeps_status_despite_noisy_logcat(self):
        text = ('NEXUS_CLOCK_SF_BEGIN --dispsync\nperiod=16666666\n'
                'NEXUS_CLOCK_SF_END --dispsync rc=0\n'
                'NEXUS_CLOCK_SERVICE_END display rc=124\nNEXUS_CLOCK_LOG_BEGIN\n' +
                'vsync event\n' * 300 + 'NEXUS_CLOCK_LOG_END rc=0\n')
        out = module.display_clock_excerpt(text)
        self.assertIn('period=16666666', out)
        self.assertIn('display rc=124', out)
        self.assertIn('NEXUS_CLOCK_LOG_END rc=0', out)
        self.assertIn('logcat not captured', module.display_clock_excerpt(''))

    def test_launcher_window_fields_are_not_borrowed(self):
        text = ('NEXUS_DUMPSYS_BEGIN window windows\n'
                '  Window #0 Window{a u0 com.android.launcher3/.uioverrides.QuickstepLauncher}:\n'
                '    mHasSurface=false\n    mDrawState=DRAW_PENDING\n'
                '  Window #1 Window{b u0 other}:\n    mHasSurface=true mDrawState=HAS_DRAWN\n'
                'NEXUS_DUMPSYS_END window windows rc=0\n')
        result = module.launcher_window_excerpt(text)
        self.assertIn('mHasSurface=false', result)
        self.assertIn('DRAW_PENDING', result)
        self.assertNotIn('HAS_DRAWN', result)
        self.assertIn('rc=0', result)

    def test_traversal_logs_do_not_fabricate_vsync(self):
        self.assertIn('no matching', module.traversal_log('ordinary event'))
        self.assertIn('doFrame', module.traversal_log('Choreographer: doFrame'))

    def test_sf_selection_is_restricted_to_recorded_dump(self):
        text = ('powerMode=OFF outside dump\nNEXUS_SF_DUMP_BEGIN\n'
                'Display device powerMode=ON\nImageWallpaper alpha=1.0\n'
                'activeBuffer=23\nNEXUS_SF_DUMP_END rc=0\nQuickstepLauncher outside dump\n')
        out = module.sf_dump(text)
        self.assertIn('powerMode=ON', out)
        self.assertIn('ImageWallpaper', out)
        self.assertIn('activeBuffer=23', out)
        self.assertNotIn('powerMode=OFF', out)
        self.assertNotIn('outside dump', out)
        self.assertEqual(module.sf_dump('none'), 'SurfaceFlinger dump not captured')

    def test_layer_context_does_not_borrow_next_layers_buffer(self):
        text = ('NEXUS_SF_DUMP_BEGIN\n+ BufferLayer (QuickstepLauncher)\n'
                '  activeBuffer=none\n+ BufferLayer (OtherApp)\n  activeBuffer=999\n'
                'NEXUS_SF_DUMP_END rc=0\n')
        out = module.sf_dump(text)
        self.assertIn('activeBuffer=none', out)
        self.assertNotIn('activeBuffer=999', out)

    def test_target_buffer_cannot_be_taken_from_another_layer(self):
        text = ('NEXUS_SF_DUMP_BEGIN\n+ BufferLayer (QuickstepLauncher#0)\n'
                '  layerStack=0 color=(1,1,1,1)\n  unrelated\n  unrelated\n  unrelated\n'
                '  activeBuffer=[1024x768:RGBA_8888]\n+ BufferLayer (Other#0)\n'
                '  activeBuffer=[10x10:RGBA_8888]\nNEXUS_SF_DUMP_END rc=0\n')
        out = module.target_layers(text)
        self.assertIn('activeBuffer=[1024x768', out)
        self.assertNotIn('10x10', out)
        self.assertEqual(module.target_layers(''), 'SurfaceFlinger dump not captured')

    def test_target_prioritizes_buffer_layer_over_container(self):
        text = ('NEXUS_SF_DUMP_BEGIN\n+ ContainerLayer (QuickstepLauncher)\n'
                + '  color=x\n' * 1000 + '+ BufferQueueLayer (QuickstepLauncher)\n'
                '  activeBuffer=123\nNEXUS_SF_DUMP_END rc=0\n')
        out = module.target_layers(text, limit=500)
        self.assertTrue(out.startswith('+ BufferQueueLayer'))
        self.assertIn('activeBuffer=123', out)
        self.assertLess(out.index('BufferQueueLayer'), out.index('ContainerLayer'))

    def test_raw_screenshot_metrics_are_separate_from_scanout(self):
        import struct
        data = struct.pack('<4I', 2, 1, 1, 0) + bytes([255, 0, 0, 255, 0, 0, 0, 0])
        facts = module.screencap_facts(data)
        self.assertTrue(facts['valid'])
        self.assertEqual(facts['nonblack_pixels'], 1)
        self.assertEqual(facts['pixels'], 2)
        self.assertAlmostEqual(facts['mean_rgb_fraction'], 1 / 6)
        self.assertIn('not individual layers or DRM scanout', facts['scope'])
        self.assertFalse(module.screencap_facts(data[:-1])['valid'])
        self.assertFalse(module.screencap_facts(struct.pack('<4I', 2, 1, 4, 0) + bytes(8))['valid'])
        self.assertFalse(module.screencap_facts(b'')['valid'])

    def test_render_log_does_not_claim_success_when_empty(self):
        self.assertIn('no matching', module.render_log_excerpt(''))
        self.assertIn('EGL error', module.render_log_excerpt('RenderEngine: EGL error'))
        self.assertIn('no matching', module.render_log_excerpt('LineageGlobalActionsService'))

    def test_force_client_evidence_is_not_assumed(self):
        text = ('NEXUS_FORCE_CLIENT_BEGIN uptime=100\nNEXUS_FORCE_CLIENT_CALL_RC 0\n'
                'NEXUS_FORCE_CLIENT_SF_BEGIN\n  h/w composer disabled\n'
                'usesClientComposition=true usesDeviceComposition=false\n'
                'NEXUS_FORCE_CLIENT_SF_END rc=0\n')
        result = module.force_client_excerpt(text)
        self.assertIn('CALL_RC 0', result)
        self.assertIn('h/w composer disabled', result)
        self.assertIn('usesClientComposition=true', result)
        self.assertIn('SF_END rc=0', result)
        self.assertIn('no forced-client', module.force_client_excerpt(''))

    def test_component_filter_keeps_only_the_requested_layer(self):
        text = ('NEXUS_SF_DUMP_BEGIN\n+ BufferQueueLayer (ImageWallpaper#0)\n'
                '  activeBuffer=wallpaper\n+ BufferQueueLayer (QuickstepLauncher#0)\n'
                '  activeBuffer=launcher\nNEXUS_SF_DUMP_END rc=0\n')
        wallpaper = module.target_layers(text, target_pattern=r'ImageWallpaper')
        launcher = module.target_layers(text, target_pattern=r'QuickstepLauncher')
        self.assertIn('activeBuffer=wallpaper', wallpaper)
        self.assertNotIn('launcher', wallpaper)
        self.assertIn('activeBuffer=launcher', launcher)
        self.assertNotIn('wallpaper', launcher)

    def test_layer_hierarchy_preserves_dump_order_and_does_not_infer_occlusion(self):
        text = ('+ ColorLayer (outside)\nNEXUS_SF_DUMP_BEGIN\n'
                '+ BufferQueueLayer (ImageWallpaper#0)\n layerStack=0, z=0, color=(1,1,1,1)\n'
                '+ ColorLayer (black overlay)\n layerStack=0, z=5, color=(0,0,0,1)\n'
                'NEXUS_SF_DUMP_END rc=0\n+ DimLayer (outside)\n')
        result = module.layer_hierarchy(text)
        self.assertLess(result.index('ImageWallpaper'), result.index('black overlay'))
        self.assertIn('z=5', result)
        self.assertNotIn('outside', result)
        self.assertNotIn('occluded', result)

    def test_hwc_table_confined_to_recorded_dump(self):
        text = ('outside DEVICE\nNEXUS_SF_DUMP_BEGIN\n'
                ' usesClientComposition=false usesDeviceComposition=true\n'
                ' com.android.systemui.ImageWallpaper#0\n'
                ' rel 0 | 2013 | DEVICE | 0 | 0 0 1024 768\n'
                'NEXUS_SF_DUMP_END rc=0\noutside CLIENT\n')
        result = module.hwc_table(text)
        self.assertIn('ImageWallpaper', result)
        self.assertIn('DEVICE', result)
        self.assertNotIn('outside', result)

    def test_window_blocks_do_not_borrow_other_draw_state(self):
        text = ('Window #0 Window{a QuickstepLauncher}:\n  mHasSurface=false\n'
                '  mDrawState=NO_SURFACE\nWindow #1 Window{b OtherApp}:\n'
                '  mDrawState=HAS_DRAWN\n')
        out = module.window_excerpt(text)
        self.assertIn('NO_SURFACE', out)
        self.assertNotIn('HAS_DRAWN', out)

    def test_last_window_does_not_borrow_subsequent_command_fields(self):
        text = ('Window #0 Window{a QuickstepLauncher}:\n  mHasSurface=false\n'
                'NEXUS_DUMPSYS_END window windows rc=0\n'
                'NEXUS_FOCUS_WALLPAPER_BEGIN window displays uptime=3\n'
                '  mHasSurface=true\n  mDrawState=HAS_DRAWN\n')
        out = module.window_excerpt(text)
        self.assertIn('mHasSurface=false', out)
        self.assertNotIn('mHasSurface=true', out)
        self.assertNotIn('HAS_DRAWN', out)

    def test_focus_wallpaper_preserves_timeouts_and_fields(self):
        text = ('NEXUS_FOCUS_WALLPAPER_BEGIN window transitions uptime=12\n'
                'mAppTransitionState=APP_STATE_RUNNING\n'
                'NEXUS_FOCUS_WALLPAPER_END window transitions rc=124 uptime=17\n'
                'mWallpaperTarget=QuickstepLauncher\ncanReceiveKeys=false\n'
                'ImageWallpaper process\n')
        out = module.focus_wallpaper_excerpt(text)
        for expected in ('APP_STATE_RUNNING', 'rc=124', 'mWallpaperTarget=',
                         'canReceiveKeys=false', 'ImageWallpaper'):
            self.assertIn(expected, out)
        self.assertEqual(module.focus_wallpaper_excerpt(''), 'no matching records in captured sample')

    def test_window_sample_does_not_infer_desktop(self):
        text = ('mCurrentFocus=null\nWindow #1 Window{1 com.android.launcher3/QuickstepLauncher}:\n'
                '  mHasSurface=true\n  mDrawState=HAS_DRAWN\n')
        out = module.window_excerpt(text)
        self.assertIn('mHasSurface=true', out)
        self.assertIn('HAS_DRAWN', out)
        self.assertNotIn('verified', out)


if __name__ == '__main__':
    unittest.main()
