"""The observe window must not mistake a path for a boot milestone.

Run 47689615502 reported `launcher: 164.1` and closed the window while the
guest was still inside its package scan. The token it matched was the bare
string `Launcher`, and the serial log contains
`/system/product/overlay/IconPackSamLauncher changed; collecting certs`. The
probe therefore needs two things this test pins down:

* a Home token that only the framework's own Home start can produce, and
* token matching that accepts the several spellings a milestone can take
  without falling back to a substring broad enough to match a file path.

The `advance` table is read out of the checkpoint module by parsing it, because
the module touches ctypes.windll at import time and cannot be imported on a
non-Windows host.
"""
import ast
import pathlib
import unittest

CHECKPOINT = pathlib.Path(__file__).with_name('native_waydroid_vm_checkpoint.py')

class HostTimeoutTests(unittest.TestCase):
    def test_handoff_deadline_includes_engine_budget_and_headroom(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('checkpoint', CHECKPOINT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.subprocess_timeout('mount', '600'), 230)
        self.assertEqual(module.subprocess_timeout('handoff', '600'), 720)
        self.assertEqual(module.subprocess_timeout('handoff', '900'), 1020)
        self.assertEqual(module.subprocess_timeout('handoff', '50'), 720)
        self.assertEqual(module.subprocess_timeout('handoff', 'bad'), 720)
        self.assertEqual(module.subprocess_timeout('handoff', '9999'), 3720)
        self.assertEqual(module.subprocess_timeout('handoff', '+900'), 1020)
        self.assertEqual(module.subprocess_timeout('handoff', '000000000000000000000900'), 1020)
        self.assertEqual(module.subprocess_timeout('handoff', '18446744073709551616'), 720)
        with self.assertRaises(ValueError):
            module.subprocess_timeout('other', '600')


class FreshBootTests(unittest.TestCase):
    def test_completion_marker_must_match_latest_boot_id_and_order(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('checkpoint', CHECKPOINT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        one = '11111111-1111-1111-1111-111111111111'
        two = '22222222-2222-2222-2222-222222222222'
        start = 'NEXUS_DIAG_BOOT_ID=' + one + '\n'
        done = 'NEXUS_FRESH_BOOT_COMPLETED boot_id=' + one + ' sys.boot_completed=1 system_server=123\n'
        self.assertTrue(module.fresh_boot_completed(start + done))
        self.assertFalse(module.fresh_boot_completed(done + start))
        self.assertTrue(module.fresh_boot_completed(start + '[NEXUS_BOOT_COMPLETED]'))
        self.assertFalse(module.fresh_boot_completed('[NEXUS_BOOT_COMPLETED]' + start))
        self.assertFalse(module.fresh_boot_completed(start + '[NEXUS_BOOT_COMPLETED]\nNEXUS_DIAG_BOOT_ID=' + two + '\n'))
        self.assertFalse(module.fresh_boot_completed(start + done + 'NEXUS_DIAG_BOOT_ID=' + two + '\n'))
        self.assertFalse(module.fresh_boot_completed(start + 'sys.boot_completed=1\n'))
        self.assertFalse(module.fresh_boot_completed(start + done.replace('system_server=123', 'system_server=')))
        self.assertIn('fresh_boot_completed(text) and', CHECKPOINT.read_text())


    def test_user_unlock_observation_is_boot_scoped_and_not_broadcast(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('checkpoint', CHECKPOINT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        one = '11111111-1111-1111-1111-111111111111'
        two = '22222222-2222-2222-2222-222222222222'
        start = 'NEXUS_DIAG_BOOT_ID=' + one + '\n'
        unlocked = 'NEXUS_USER0_UNLOCKED_STATE boot_id=' + one + ' uptime=90.5 system_server=123\n'
        self.assertEqual(module.fresh_user0_unlocked_uptime(start + unlocked), 90.5)
        self.assertIsNone(module.fresh_user0_unlocked_uptime(unlocked + start))
        self.assertIsNone(module.fresh_user0_unlocked_uptime(start + unlocked.replace(one, two)))
        self.assertIsNone(module.fresh_user0_unlocked_uptime(start + unlocked + 'NEXUS_DIAG_BOOT_ID=' + two + '\n'))
        self.assertIsNone(module.fresh_user0_unlocked_uptime(start + unlocked.replace('system_server=123', 'system_server=0')))
        self.assertIsNone(module.fresh_user0_unlocked_uptime(start + 'ACTION_USER_UNLOCKED\n'))

    def test_home_request_marker_is_boot_scoped_and_requires_completion(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('checkpoint', CHECKPOINT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        one = '11111111-1111-1111-1111-111111111111'
        two = '22222222-2222-2222-2222-222222222222'
        start = 'NEXUS_DIAG_BOOT_ID=' + one + '\n'
        done = 'NEXUS_FRESH_BOOT_COMPLETED boot_id=' + one + ' sys.boot_completed=1 system_server=123\n'
        home = 'NEXUS_EARLY_HOME_REQUESTS_DONE boot_id=' + one + ' home_rc=0\n'
        self.assertTrue(module.fresh_home_requests_done(start + home + done))
        self.assertFalse(module.fresh_home_requests_done(start + home))
        self.assertFalse(module.fresh_home_requests_done(start + done + home.replace(one, two)))
        self.assertFalse(module.fresh_home_requests_done(start + done + home + 'NEXUS_DIAG_BOOT_ID=' + two + '\n'))
        self.assertFalse(module.fresh_home_requests_done(start + done + home.replace('home_rc=0', 'home_rc=')))



class WarmOverlayTests(unittest.TestCase):
    def test_requested_cow_requires_verified_file_and_never_falls_back(self):
        import hashlib
        import importlib.util
        import tempfile
        spec = importlib.util.spec_from_file_location('checkpoint', CHECKPOINT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            source, target = root / 'input.cow', root / 'copy.cow'
            with self.assertRaises(ValueError): module.copy_requested_cow(source, target)
            source.write_bytes(b'diagnostic overlay')
            checksum = root / 'input.cow.sha256'
            checksum.write_text('0' * 64)
            with self.assertRaises(ValueError): module.copy_requested_cow(source, target)
            self.assertFalse(target.exists())
            expected = hashlib.sha256(source.read_bytes()).hexdigest()
            checksum.write_text(expected)
            self.assertEqual(module.copy_requested_cow(source, target), expected)
            self.assertEqual(target.read_bytes(), source.read_bytes())
            with self.assertRaises(FileExistsError): module.copy_requested_cow(source, target)

    def test_keep_overlay_does_not_extend_the_standard_deadline(self):
        workflow = (CHECKPOINT.parent.parent / '.github/workflows/android11-vm-apic.yml').read_text()
        self.assertIn('keep_overlay:', workflow)
        self.assertIn("NEXUS_ANDROID_RUN_SECONDS: ${{ inputs.run_seconds || '600' }}", workflow)
        self.assertIn('non-certifying warm diagnostic', workflow)
        self.assertIn('resume-overlay/waydroid-handoff.cow', workflow)
        source = CHECKPOINT.read_text()
        self.assertIn("command[1]='probe-android-observe-open'", source)
        engine = (CHECKPOINT.parent.parent / 'rust/nexus-engine/src/main.rs').read_text()
        self.assertIn('plan.android_observe=matches!(command,"probe-android-observe-create"|"probe-android-observe-open")', engine)
        self.assertNotIn('continue-on-error: true', workflow)


class FocusDrawDiagnosticTests(unittest.TestCase):
    def test_guest_focus_intervention_is_marked_noncertifying(self):
        source = CHECKPOINT.read_text()
        self.assertIn("nexus.focus_draw_diagnostic=1", source)
        self.assertIn('Focus and draw diagnostic cannot certify a release', source)
        self.assertIn("focus_draw not in ('0', '1')", source)
        self.assertIn("no_animation == '1' and focus_draw != '1'", source)
        self.assertIn('nexus.no_animation_diagnostic=1', source)


class ClientCompositionDiagnosticTests(unittest.TestCase):
    def test_opt_in_is_validated_and_non_certifying(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('checkpoint', CHECKPOINT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.client_composition_mode('0'), '')
        self.assertEqual(module.client_composition_mode('1'), ' nexus.force_client_diagnostic=1')
        with self.assertRaises(ValueError):
            module.client_composition_mode('true')
        source = CHECKPOINT.read_text()
        self.assertIn('command[4] += force_client', source)
        self.assertIn('Forced client composition diagnostic cannot certify a release', source)
        self.assertIn("'force_client_diagnostic':bool(force_client)", source)
        self.assertEqual(module.drm_owner_mode('0'), '')
        self.assertEqual(module.drm_owner_mode('1'), ' nexus.drm_owner_diagnostic=1')
        with self.assertRaises(ValueError): module.drm_owner_mode('true')
        self.assertIn('command[4] += drm_owner', source)
        self.assertIn('DRM ownership diagnostic cannot certify a release', source)
        self.assertEqual(module.display_preactivate_mode('0'), '')
        self.assertEqual(module.display_preactivate_mode('1'), ' nexus.display_preactivate=1')
        with self.assertRaises(ValueError): module.display_preactivate_mode('true')
        self.assertIn('command[4] += display_preactivate', source)
        self.assertIn('Display pre-activation diagnostic cannot certify a release', source)
        self.assertIn("'display_preactivate_diagnostic':bool(display_preactivate)", source)



class GuestInputProbeTests(unittest.TestCase):
    def test_probe_waits_for_guest_capture_and_uses_homepage_key(self):
        source=CHECKPOINT.read_text()
        self.assertIn('NEXUS_LAUNCHER_INPUT_CAPTURE_READY', source)
        self.assertIn('NEXUS_LAUNCHER_INPUT_CAPTURE_DONE', source)
        self.assertIn('time.monotonic()-home_requests_done_at >= 6', source)
        self.assertIn('capture_ready_at is not None and not facts[', source)
        self.assertNotIn("if 'NEXUS_INPUT_CAPTURE_READY' in text", source)
        self.assertIn('0xac, 0x000F0001', source)
        self.assertIn('post_boot_tap_sent', source)
        self.assertNotIn('guest_input_verified=true', source)



def _advance_table():
    tree = ast.parse(CHECKPOINT.read_text())
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        if any(isinstance(key, ast.Constant) and key.value == 'surfaceflinger'
               for key in node.keys):
            return {key.value: value for key, value in zip(node.keys, node.values)}
    raise AssertionError('advance table not found')


def _tokens(entry):
    """The literal strings a table entry can match, as the runtime reads them."""
    if isinstance(entry, ast.Tuple):
        return tuple(each.value for each in entry.elts)
    return (entry.value,)


class HomeMilestoneTests(unittest.TestCase):
    # The line that produced the false positive: an overlay directory under
    # /system/product/overlay, logged while the package scan collects certs.
    SCAN_LINES = (
        'I/PackageManager(  410): /system/product/overlay/IconPackSamLauncher '
        'changed; collecting certs',
        # The launcher's own package name appears in package-scan output too,
        # so a bare package name is not evidence of Home either.
        'D/PackageManager: scanPackage: com.android.launcher3',
    )

    def test_handoff_requests_the_engine_display_mode(self):
        tree = ast.parse(CHECKPOINT.read_text())
        assignments = [node for node in tree.body if isinstance(node, ast.Assign)
                       and any(isinstance(t, ast.Name) and t.id == 'HANDOFF_DRM_MODE'
                               for t in node.targets)]
        self.assertEqual(ast.literal_eval(assignments[0].value), 'video=Virtual-1:800x600@60 drm.modeset=1 virtio-gpu.modeset=1')
        framebuffer = (CHECKPOINT.parent.parent / 'rust/nexus-engine/src/framebuffer.rs').read_text()
        self.assertIn('pub const WIDTH:usize=800;', framebuffer)
        self.assertIn('pub const HEIGHT:usize=600;', framebuffer)
        # The mode request must be added only in the GPU-enabled handoff stage.
        command = next(node for node in ast.walk(tree) if isinstance(node, ast.IfExp)
                       and isinstance(node.body, ast.BinOp)
                       and isinstance(node.body.right, ast.Name)
                       and node.body.right.id == 'HANDOFF_DRM_MODE')
        self.assertEqual(ast.unparse(command.test), "stage == 'handoff'")
        self.assertEqual(ast.literal_eval(command.orelse), '')
        # The opt-in is appended to the command-line argument, never the
        # preceding log path, and only inside the GPU handoff branch.
        found = False
        for node in ast.walk(tree):
            if not isinstance(node, ast.If) or ast.unparse(node.test) != "stage == 'handoff'":
                continue
            found |= any(isinstance(item, ast.AugAssign) and
                         ast.unparse(item.target) == 'command[4]' and
                         ast.unparse(item.value) == 'unsafe_mount' for item in node.body)
        self.assertTrue(found)

    def test_home_tokens_do_not_match_scan_output(self):
        launcher = _tokens(_advance_table()['launcher'])
        for each in launcher:
            # Only the framework's activity-start wording may match, and it is
            # not a plain substring of scan output.
            self.assertIn('com.android.launcher3', each)
            # Every accepted form names a component or a user id after the
            # package name; no scan line has either.
            self.assertIn('com.android.launcher3/', each)
            for line in self.SCAN_LINES:
                self.assertNotIn(each, line)

    def test_home_requires_the_framework_saying_it_started_home(self):
        launcher = _tokens(_advance_table()['launcher'])
        self.assertTrue(any('Displayed com.android.launcher3/' in each for each in launcher))
        # A process start is the other half: `Displayed` follows it, and a
        # guest whose Home is still starting is reported honestly as not Home.
        self.assertTrue(any(each.startswith(':com.android.launcher3/')
                            for each in launcher))

    def test_boot_milestones_are_framework_lines_only(self):
        table = _advance_table()
        # `Making services ready` introduces systemReady and cannot be a path.
        self.assertEqual(_tokens(table['system_ready']), ('Making services ready',))
        # Phase 1000 is the last boot phase, immediately before Home.
        self.assertEqual(_tokens(table['boot_phase_1000_reached']), ('Starting phase 1000',))
        # Only the property write is proof the boot completed.
        self.assertEqual(_tokens(table['boot_completed']), ('NEXUS_FRESH_BOOT_COMPLETED boot_id=',))

    def test_home_tokens_do_match_the_framework_starting_home(self):
        launcher = _tokens(_advance_table()['launcher'])
        real = ('I/ActivityManager( 1196): Start proc 1893:com.android.launcher3/u0a12 '
                'for activity com.android.launcher3/.uioverrides.QuickstepLauncher',
                'I/ActivityTaskManager: Displayed com.android.launcher3/'
                '.uioverrides.QuickstepLauncher: +1s234ms')
        for line in real:
            self.assertTrue(any(each in line for each in launcher), line)


class LauncherScanoutStopTests(unittest.TestCase):
    def test_stop_requires_both_the_launcher_line_and_a_qualifying_frame(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('checkpoint', CHECKPOINT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertFalse(module.launcher_scanout_stop_ready({}, False))
        self.assertFalse(module.launcher_scanout_stop_ready({'launcher': 413.0}, False))
        self.assertFalse(module.launcher_scanout_stop_ready({}, True))
        self.assertTrue(module.launcher_scanout_stop_ready({'launcher': 413.0}, True))


if __name__ == '__main__':
    unittest.main()
