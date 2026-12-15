import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile
import zlib

TOOLS = Path(__file__).resolve().parents[1] / 'guest-os/tools'
spec = importlib.util.spec_from_file_location('services_jar_patch', TOOLS / 'patch_services_jar.py')
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import services_jar_fixture


def _find_code_offset(dex, descriptor, method_name):
    descriptor = descriptor.encode('ascii')
    _, types, class_defs_size, class_defs_off, target_methods = patch._load_dex(dex)
    target = None
    for key, indexes in target_methods.items():
        if key[0] == descriptor and key[1] == method_name.encode('ascii'):
            target = indexes[0]
            target_key = key
            break
    if target is None:
        raise AssertionError('target not found: ' + descriptor + ' ' + method_name)
    for class_def in patch._class_defs(dex, class_defs_size, class_defs_off):
        if types[class_def[0]] != descriptor:
            continue
        for method_idx, code_off in patch._class_methods(dex, class_def, class_defs_size,
                                                         class_defs_off):
            if method_idx == target:
                return code_off
    raise AssertionError('method code not found: ' + target_key[1])


class PatchTests(unittest.TestCase):
    def test_input_observer_smali_preserves_original_and_is_bounded(self):
        for kind, cls, sig, arg, marker in (
            ('policy', patch.INPUT_POLICY_CLASS, patch.INPUT_POLICY_SIGNATURE, 'p2', 'POLICY_KEY'),
            ('pointer', patch.INPUT_POINTER_CLASS, patch.INPUT_POINTER_SIGNATURE, 'p1', 'POINTER_TOUCH'),
        ):
            source = ('.class public ' + cls + '\n.super Ljava/lang/Object;\n'
                      + '.method public ' + sig + '\n    .locals 1\n'
                      + '    nop\n    return-void\n.end method\n')
            result = patch.patch_input_observer_smali(source, kind)
            self.assertIn('invoke-static/range {' + arg + ' .. ' + arg + '}', result)
            self.assertIn('    nop\n    return-void\n.end method', result)
            self.assertIn('type=' + marker, result)
            if kind == 'pointer':
                self.assertIn('getActionMasked()I', result)
                self.assertIn('instance-of', result)
            with self.assertRaises(ValueError):
                patch.patch_input_observer_smali(result, kind)
            with self.assertRaises(ValueError):
                patch.patch_input_observer_smali(source.replace(sig, 'unexpected()V'), kind)
            with self.assertRaises(ValueError):
                patch.patch_input_observer_smali(source.replace(cls, 'LWrong;'), kind)

    def test_input_audit_rejects_register_or_instruction_changes(self):
        source = ('.class public ' + patch.INPUT_POINTER_CLASS + '\n.super Ljava/lang/Object;\n'
                  + '.method public ' + patch.INPUT_POINTER_SIGNATURE + '\n    .locals 20\n'
                  + '    return-void\n.end method\n')
        changed = patch.patch_input_observer_smali(source, 'pointer')
        patch.audit_input_observer_smali(source, changed, 'pointer')
        with self.assertRaisesRegex(ValueError, 'register frame'):
            patch.audit_input_observer_smali(source, changed.replace('.locals 20', '.locals 21'), 'pointer')
        with self.assertRaisesRegex(ValueError, 'wrong argument'):
            patch.audit_input_observer_smali(source, changed.replace('{p1 .. p1}', '{p0 .. p0}'), 'pointer')
        with self.assertRaisesRegex(ValueError, 'instruction sequence'):
            patch.audit_input_observer_smali(source, changed.replace('    return-void\n.end method', '    nop\n    return-void\n.end method', 1), 'pointer')

    def test_input_observers_real_smali_roundtrip_when_tools_provided(self):
        tools = os.environ.get('NEXUS_SMALI_DIR')
        if not tools or not shutil.which('java'):
            self.skipTest('set NEXUS_SMALI_DIR and supply Java for pinned smali integration test')
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for kind, cls, sig, directive, body in (
                ('policy', patch.INPUT_POLICY_CLASS, patch.INPUT_POLICY_SIGNATURE,
                 '.registers 40', 'const-wide/16 v0, 0x0\n    return-wide v0'),
                ('pointer', patch.INPUT_POINTER_CLASS, patch.INPUT_POINTER_SIGNATURE,
                 '.locals 20', 'return-void'),
            ):
                path = root / 'src' / (cls[1:-1] + '.smali')
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('.class public ' + cls + '\n.super Ljava/lang/Object;\n'
                                + '.method public ' + sig + '\n    ' + directive + '\n    '
                                + body + '\n.end method\n')
            before = root / 'before.dex'
            subprocess.run(['java', '-jar', str(Path(tools) / 'smali-2.5.2.jar'),
                            'assemble', '--api', '30', '-o', str(before), str(root / 'src')], check=True)
            rebuilt = patch.reassemble_input_observers(before.read_bytes(), tools, ['policy', 'pointer'])
            self.assertNotEqual(before.read_bytes(), rebuilt)
            patch._load_dex(rebuilt, ())

    def test_patch_dex_rewrites_both_target_methods_and_fixes_integrity(self):
        original = services_jar_fixture.build_dex()
        patched, report = patch.patch_dex(original)
        self.assertEqual([item['method'] for item in report],
                         ['snapshotAndMonitorLegacyStorageAppOp', 'registerUserCallbacks'])
        # The DEX integrity fields are recomputed from the patched bytes.
        self.assertEqual(struct.unpack_from('<I', patched, 8)[0],
                         zlib.adler32(patched[12:]))
        self.assertEqual(patched[12:32], hashlib.sha1(patched[32:]).digest())
        for descriptor, method_name in ((
                'Lcom/android/server/StorageManagerService;',
                'snapshotAndMonitorLegacyStorageAppOp'),
                ('Lcom/android/server/rollback/RollbackManagerServiceImpl;',
                 'registerUserCallbacks')):
            code_off = _find_code_offset(patched, descriptor, method_name)
            self.assertEqual(patched[code_off:code_off + 8],
                             struct.pack('<HHHH', 1, 1, 0, 0))
            insns_off = code_off + 16
            # The whole instruction stream is gone except a leading return-void.
            self.assertEqual(patched[insns_off:insns_off + 2], b'\x0e\x00')
            self.assertTrue(all(byte == 0 for byte in patched[insns_off + 2:insns_off + 4]))

    def test_patch_preserves_code_item_try_layout_and_handler(self):
        # Two instructions and one try with one typed handler at address 1.
        code = (struct.pack('<HHHHII', 2, 1, 0, 1, 0, 2)
                + b'\x12\x00\x0d\x01' + struct.pack('<IHH', 0, 2, 1)
                + b'\x01\x01\x00\x01')
        data = b'\x00' * 4 + code + b'next-code-item'
        result, report = patch._patch_code(data, 4)
        self.assertEqual(result[4:20], data[4:20])
        self.assertEqual(result[20:24], b'\x0e\x00\x0d\x01')
        self.assertEqual(result[24:], data[24:])
        self.assertEqual(report['tries_size'], 1)

    def test_wallpaper_patch_only_removes_unused_bind_in_initializer(self):
        data = bytearray(128)
        code = 48
        struct.pack_into('<HHHHII', data, code, 6, 1, 5, 0, 0, 5)
        start = code + 16
        # const, invoke-direct method 7, return-void
        data[start:start + 10] = b'\x12\x00\x70\x10\x07\x00\x00\x00\x0e\x00'
        keys = patch._target_keys((patch.WALLPAPER_INIT, patch.WALLPAPER_BIND))
        parsed = (0, [keys[0][0]], 1, 0, {keys[0]: [3], keys[1]: [7]})
        with mock.patch.object(patch, '_load_dex', return_value=parsed), \
             mock.patch.object(patch, '_class_defs', return_value=[(0,)]), \
             mock.patch.object(patch, '_class_methods', return_value=[(3, code)]):
            result, report = patch.patch_wallpaper_fallback(bytes(data))
            self.assertEqual(result[start:start + 2], data[start:start + 2])
            self.assertEqual(result[start + 2:start + 8], bytes(6))
            self.assertEqual(result[start + 8:start + 10], b'\x0e\x00')
            self.assertEqual(report[0]['operation'], 'nop_unused_fallback_bind')
            self.assertEqual(result[12:32], hashlib.sha1(result[32:]).digest())
            data[start + 8] = 0x0a  # consumed boolean return is unsafe to remove
            with self.assertRaisesRegex(ValueError, 'consumed'):
                patch.patch_wallpaper_fallback(bytes(data))

    def test_network_disconnect_patch_matches_only_audited_body(self):
        data = bytearray(128)
        code = 48
        struct.pack_into('<HHHHII', data, code, 4, 2, 3, 0, 0, 10)
        data[code + 16:code + 36] = patch.NETWORK_DISCONNECT_INSTRUCTIONS
        key = patch._target_keys((patch.NETWORK_DISCONNECT_TARGET,))[0]
        parsed = (0, [key[0]], 1, 0, {key: [3]})
        with mock.patch.object(patch, '_load_dex', return_value=parsed), \
             mock.patch.object(patch, '_class_defs', return_value=[(0,)]), \
             mock.patch.object(patch, '_class_methods', return_value=[(3, code)]):
            result, report = patch.patch_network_disconnect(bytes(data))
            self.assertEqual(result[code + 16:code + 36], b'\x0e\x00' + bytes(18))
            self.assertEqual(report[0]['operation'], 'diagnostic_suppress_network_disconnect_fatal')
            self.assertEqual(result[12:32], hashlib.sha1(result[32:]).digest())
            data[code + 19] ^= 1
            with self.assertRaisesRegex(ValueError, 'differs from audited guest'):
                patch.patch_network_disconnect(bytes(data))

    def test_watchdog_patch_changes_only_two_timeout_literals(self):
        data = bytearray(160)
        offsets = (48, 88)
        for code, register in zip(offsets, (5, 0)):
            struct.pack_into('<HHHHII', data, code, 8, 1, 3, 0, 0, 4)
            data[code + 16:code + 24] = bytes((0x17, register)) + struct.pack('<i', 60000) + b'\x0e\x00'
        keys = patch._target_keys(patch.WATCHDOG_TARGETS)
        parsed = (0, [keys[0][0]], 1, 0, {keys[0]: [3], keys[1]: [7]})
        with mock.patch.object(patch, '_load_dex', return_value=parsed), \
             mock.patch.object(patch, '_class_defs', return_value=[(0,)]), \
             mock.patch.object(patch, '_class_methods', return_value=[(3, offsets[0]), (7, offsets[1])]):
            result, report = patch.patch_watchdog_timeout(bytes(data))
            self.assertEqual(len(report), 2)
            for code in offsets:
                self.assertEqual(struct.unpack_from('<i', result, code + 18)[0], 300000)
                self.assertEqual(result[code + 16:code + 18], data[code + 16:code + 18])
                self.assertEqual(result[code + 22:code + 24], b'\x0e\x00')
            self.assertEqual(result[12:32], hashlib.sha1(result[32:]).digest())
            struct.pack_into('<i', data, offsets[1] + 18, 59999)
            with self.assertRaisesRegex(ValueError, 'expected one'):
                patch.patch_watchdog_timeout(bytes(data))

    def test_handler_checker_rewrites_audited_comparisons_in_place(self):
        code = 48
        data = bytearray(160)
        original = patch.HANDLER_CHECKER_ORIGINAL
        struct.pack_into('<HHHHII', data, code, 7, 1, 0, 0, 0, len(original) // 2)
        data[code + 16:code + 16 + len(original)] = original
        key = patch._target_keys((patch.HANDLER_CHECKER_TARGET,))[0]
        parsed = (0, [key[0]], 1, 0, {key: [3]})
        with mock.patch.object(patch, '_load_dex', return_value=parsed), \
             mock.patch.object(patch, '_class_defs', return_value=[(0,)]), \
             mock.patch.object(patch, '_class_methods', return_value=[(3, code)]):
            result, report = patch.patch_handler_checker_timeout(bytes(data))
            self.assertEqual(result[code + 16:code + 16 + len(original)], patch.HANDLER_CHECKER_REPLACEMENT)
            self.assertEqual(len(original), len(patch.HANDLER_CHECKER_REPLACEMENT))
            self.assertEqual(report[0]['overdue_ms'], 300000)
            self.assertEqual(report[0]['half_ms'], 150000)
            self.assertEqual(result[12:32], hashlib.sha1(result[32:]).digest())
            data[code + 20] ^= 1
            with self.assertRaisesRegex(ValueError, 'differs from audited guest'):
                patch.patch_handler_checker_timeout(bytes(data))

    def test_overdue_patch_consumes_only_audited_alignment_padding(self):
        code = 48
        data = bytearray(160)
        original = patch.HANDLER_OVERDUE_ORIGINAL
        struct.pack_into('<HHHHII', data, code, 7, 1, 0, 0, 0, 21)
        data[code + 16:code + 16 + len(original)] = original
        key = patch._target_keys((patch.HANDLER_OVERDUE_TARGET,))[0]
        parsed = (0, [key[0]], 1, 0, {key: [3]})
        with mock.patch.object(patch, '_load_dex', return_value=parsed), \
             mock.patch.object(patch, '_class_defs', return_value=[(0,)]), \
             mock.patch.object(patch, '_class_methods', return_value=[(3, code)]):
            result, report = patch.patch_handler_overdue_timeout(bytes(data))
            self.assertEqual(result[code + 16:code + 16 + 44], patch.HANDLER_OVERDUE_REPLACEMENT)
            self.assertEqual(struct.unpack_from('<I', result, code + 12)[0], 22)
            self.assertEqual(report[0]['overdue_ms'], 300000)
            self.assertFalse(report[0]['stored_wait_max_changed'])
            self.assertEqual(result[12:32], hashlib.sha1(result[32:]).digest())
            data[code + 16 + len(original)] = 1
            with self.assertRaisesRegex(ValueError, 'alignment differs'):
                patch.patch_handler_overdue_timeout(bytes(data))

    def test_handler_constructor_insert_is_scoped_and_fail_closed(self):
        header = patch.HANDLER_CONSTRUCTOR_DECL
        store = '    iput-wide p4, p0, Lcom/android/server/Watchdog$HandlerChecker;->mWaitMax:J'
        text = header + '\n    .registers 6\n' + store + '\n    return-void\n.end method\n'
        result = patch.patch_handler_constructor_smali(text)
        self.assertIn('    const-wide/32 p4, 0x493e0\n' + store, result)
        self.assertEqual(result.count('const-wide/32'), 1)
        with self.assertRaisesRegex(ValueError, 'store missing or ambiguous'):
            patch.patch_handler_constructor_smali(text.replace(store, store + '\n' + store))
        with self.assertRaisesRegex(ValueError, 'constructor missing or ambiguous'):
            patch.patch_handler_constructor_smali(text + text)

    def test_direct_and_virtual_method_indexes_are_independent(self):
        # one direct method idx 3 and one virtual method idx 2
        data = bytes([0, 0, 1, 1, 3, 0, 16, 2, 0, 32])
        cls = (0, 0, 0, 0, 0, 0, 1, 0)
        self.assertEqual(list(patch._class_methods(b'X' + data, cls, 0, 0)),
                         [(3, 16), (2, 32)])

    def test_patch_jar_replaces_only_dex_and_keeps_other_entries(self):
        jar = services_jar_fixture.build_services_jar()
        patched, report = patch.patch_jar(jar)
        self.assertEqual(len(report), 2)
        with zipfile.ZipFile(io.BytesIO(patched)) as source:
            self.assertIn('META-INF/MANIFEST.MF', source.namelist())
            self.assertEqual(source.read('META-INF/MANIFEST.MF'), b'Manifest-Version: 1.0\n')
            self.assertIn('classes.dex', source.namelist())
            patched_dex = source.read('classes.dex')
        self.assertNotEqual(patched_dex, services_jar_fixture.build_dex())

    def test_multidex_jar_skips_an_unrelated_first_dex(self):
        original = services_jar_fixture.build_dex()
        unrelated = original
        for text in ('Lcom/android/server/StorageManagerService;',
                     'snapshotAndMonitorLegacyStorageAppOp',
                     'Lcom/android/server/rollback/RollbackManagerServiceImpl;',
                     'registerUserCallbacks'):
            raw = text.encode('ascii')
            unrelated = unrelated.replace(raw, b'A' * len(raw))
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as jar:
            for name, payload in (('classes.dex', unrelated),
                                  ('classes2.dex', original)):
                info = zipfile.ZipInfo(name, date_time=(2021, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                jar.writestr(info, payload)
        patched, report = patch.patch_jar(buffer.getvalue())
        self.assertEqual(len(report), 2)
        with zipfile.ZipFile(io.BytesIO(patched)) as source:
            self.assertEqual(source.read('classes.dex'), unrelated)
            self.assertIn('classes2.dex', source.namelist())

    def test_validate_detects_missing_systemserver_and_bad_checksum(self):
        dex = services_jar_fixture.build_dex()
        patch.validate_jar(services_jar_fixture.build_services_jar())
        def jar_for(name, content, compression=zipfile.ZIP_DEFLATED):
            out = io.BytesIO()
            with zipfile.ZipFile(out, 'w', compression=compression) as jar:
                jar.writestr(name, content)
            return out.getvalue()
        with self.assertRaisesRegex(ValueError, 'missing root'):
            patch.validate_jar(jar_for('nested/classes.dex', dex))
        bad = dex.replace(b'Lcom/android/server/SystemServer;', b'Xcom/android/server/SystemServer;')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            patch.validate_jar(jar_for('classes.dex', bad))
        with self.assertRaisesRegex(ValueError, 'not defined'):
            patch.validate_jar(jar_for('classes.dex', patch._fix_dex_checksum(bad)))

    def test_stored_dex_is_aligned_after_repack(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as jar:
            jar.writestr('x', b'odd')
            jar.writestr('classes.dex', services_jar_fixture.build_dex())
        patched, _ = patch.patch_jar(out.getvalue())
        self.assertEqual(patch.validate_jar(patched)['system_server'], 'classes.dex')

    def test_a_jar_without_the_target_methods_is_refused(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as jar:
            jar.writestr('classes.dex', b'not a dex')
        with self.assertRaises(ValueError):
            patch.patch_jar(buffer.getvalue())


class InstallTests(unittest.TestCase):
    def test_services_jar_is_written_and_label_survives(self):
        debugfs = shutil.which('debugfs') or ('/usr/sbin/debugfs'
                                              if Path('/usr/sbin/debugfs').exists() else None)
        mkfs = shutil.which('mkfs.ext4') or shutil.which('mke2fs') or ('/usr/sbin/mke2fs'
                                              if Path('/usr/sbin/mke2fs').exists() else None)
        if not debugfs or not mkfs:
            self.skipTest('ext4 tooling unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = root / 'tree'
            (tree / 'system/framework').mkdir(parents=True)
            (tree / 'system/framework/services.jar').write_bytes(
                services_jar_fixture.build_services_jar())
            image = root / 'system.img'
            image.write_bytes(bytes(32 * 1024 * 1024))
            subprocess.run([mkfs, '-q', '-F', '-d', str(tree), str(image)],
                           check=True, capture_output=True)
            subprocess.run([debugfs, '-w', '-R',
                            'ea_set /system/framework/services.jar security.selinux '
                            'u:object_r:system_file:s0', str(image)],
                           check=True, capture_output=True)
            with tempfile.TemporaryDirectory() as scratch:
                result = patch.install_on_image(image, scratch)
            self.assertEqual(result['target'], '/system/framework/services.jar')
            self.assertEqual(len(result['patched']), 2)
            dumped = root / 'readback.jar'
            subprocess.run([debugfs, '-R',
                            'dump /system/framework/services.jar ' + str(dumped),
                            str(image)], check=True, capture_output=True)
            expected, _ = patch.patch_jar(services_jar_fixture.build_services_jar())
            self.assertEqual(dumped.read_bytes(), expected)
            label = root / 'label'
            subprocess.run([debugfs, '-R',
                            'ea_get -f ' + str(label) + ' /system/framework/services.jar '
                            'security.selinux', str(image)], check=True, capture_output=True)
            self.assertEqual(label.read_bytes().rstrip(b'\x00'), b'u:object_r:system_file:s0')


if __name__ == '__main__':
    unittest.main()
