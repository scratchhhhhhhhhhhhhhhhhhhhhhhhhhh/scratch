import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('install_branding', ROOT / 'guest-os/tools/install_branding.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def tooling():
    debugfs = shutil.which('debugfs') or ('/usr/sbin/debugfs' if Path('/usr/sbin/debugfs').exists() else None)
    mkfs = shutil.which('mkfs.ext4') or ('/usr/sbin/mkfs.ext4' if Path('/usr/sbin/mkfs.ext4').exists() else None)
    return (debugfs, mkfs) if debugfs and mkfs else (None, None)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.overlay = self.root / 'overlay'
        self.overlay.mkdir()
        self.brand = {'installed': False, 'boot_verified': False, 'files': {}}

    def tearDown(self):
        self.temp.cleanup()

    def add(self, relative, data):
        path = self.overlay / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.brand['files'][relative] = {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}

    def test_wallpaper_path_is_hash_checked_and_allowlisted(self):
        self.add('system/build.prop', b'ro.build.display.id=EMU_BRAND OS 1.0\n')
        self.add('system/etc/default_wallpaper.png', b'fixture-png')
        result = m.plan_files('system', self.overlay, self.brand)
        self.assertTrue(any(row[0] == 'system/etc/default_wallpaper.png' for row in result))
        (self.overlay / 'system/etc/default_wallpaper.png').write_bytes(b'tampered')
        with self.assertRaises(ValueError):
            m.plan_files('system', self.overlay, self.brand)

    def test_set_property_overrides_are_allow_listed_and_applied(self):
        self.assertEqual(m.parse_overrides(['ro.zygote=zygote64']), {'ro.zygote': 'zygote64'})
        # A 32-bit-free ABI list is the supported way to ask for one runtime, and
        # only that key may be emptied.
        self.assertEqual(m.parse_overrides(['ro.product.cpu.abilist32=',
                                            'ro.product.cpu.abilist=x86_64']),
                         {'ro.product.cpu.abilist32': '', 'ro.product.cpu.abilist': 'x86_64'})
        for bad in (['ro.dalvik.vm.native.bridge=1'], ['ro.zygote'], ['ro.zygote='],
                    ['ro.product.cpu.abilist='], ['ro.zygote=a', 'ro.zygote=b']):
            with self.assertRaises(ValueError):
                m.parse_overrides(bad)
        # An existing line is replaced in place; a new one is appended.
        self.assertEqual(m.apply_overrides(b'a=1\nro.zygote=zygote64_32\n', {'ro.zygote': 'zygote64'}),
                         b'a=1\nro.zygote=zygote64\n')
        self.assertEqual(m.apply_overrides(b'a=1\n', {'ro.zygote': 'zygote64'}),
                         b'a=1\nro.zygote=zygote64\n')

    def test_selects_declared_system_files_only(self):
        self.add('system/build.prop', b'ro.build.display.id=EMU_BRAND OS 1.0\n')
        self.add('system/build.prop.orig', b'ignored\n')
        selected = m.plan_files('system', self.overlay, self.brand)
        self.assertEqual([targets for _, targets, _, _ in selected],
                         [('/system/build.prop', '/build.prop')])
        self.assertEqual(selected[0][2], 0o600)

    def test_refuses_undeclared_missing_or_tampered_overlay(self):
        with self.assertRaises(ValueError):
            m.plan_files('system', self.overlay, self.brand)
        self.add('system/build.prop', b'a=b\n')
        self.brand['files']['system/media/bootanimation.zip'] = {'sha256': '0' * 64, 'bytes': 0}
        with self.assertRaises(ValueError):
            m.plan_files('system', self.overlay, self.brand)
        self.brand['files'].pop('system/media/bootanimation.zip')
        (self.overlay / 'system/build.prop').write_bytes(b'a=c\n')
        with self.assertRaises(ValueError):
            m.plan_files('system', self.overlay, self.brand)
        with self.assertRaises(ValueError):
            m.plan_files('data', self.overlay, self.brand)

    def test_properties_rejects_duplicates_and_nul(self):
        self.assertEqual(m.properties(b'# c\nro.a=1\n')['ro.a'], '1')
        with self.assertRaises(ValueError):
            m.properties(b'ro.a=1\nro.a=2\n')
        with self.assertRaises(ValueError):
            m.properties(b'ro.a=1\0')


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.debugfs, self.mkfs = tooling()
        if not self.debugfs:
            self.skipTest('ext4 tooling unavailable')
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_installs_into_derived_copy_preserving_labels_owner_and_mode(self):
        tree = self.root / 'tree'
        (tree / 'media').mkdir(parents=True)
        (tree / 'build.prop').write_text('ro.build.display.id=upstream\nro.build.version.sdk=30\n')
        (tree / 'media/bootanimation.zip').write_bytes(b'PK\x03\x04original')
        source = self.root / 'system.img'
        source.write_bytes(bytes(16 * 1024 * 1024))
        subprocess.run([self.mkfs, '-q', '-F', '-d', str(tree), str(source)], check=True, capture_output=True)
        for guest, label in (('/build.prop', 'u:object_r:system_file:s0'),
                             ('/media/bootanimation.zip', 'u:object_r:system_file:s0'),
                             ('/media', 'u:object_r:system_file:s0')):
            subprocess.run([self.debugfs, '-w', '-R', f'ea_set {guest} security.selinux {label}', str(source)],
                           check=True, capture_output=True)
        subprocess.run([self.debugfs, '-w', '-R', 'set_inode_field /build.prop uid 1000', str(source)],
                       check=True, capture_output=True)
        subprocess.run([self.debugfs, '-w', '-R', 'set_inode_field /build.prop gid 1000', str(source)],
                       check=True, capture_output=True)
        overlay = self.root / 'overlay'
        (overlay / 'system/media').mkdir(parents=True)
        prop = b'ro.build.display.id=EMU_BRAND OS 1.0\nro.build.version.sdk=30\n'
        (overlay / 'system/build.prop').write_bytes(prop)
        (overlay / 'system/media/bootanimation.zip').write_bytes(b'PK\x03\x04branded')
        brand = {'installed': False, 'boot_verified': False, 'files': {
            'system/build.prop': {'sha256': hashlib.sha256(prop).hexdigest(), 'bytes': len(prop)},
            'system/media/bootanimation.zip': {'sha256': hashlib.sha256(b'PK\x03\x04branded').hexdigest(),
                                               'bytes': 12}}}
        manifest = self.root / 'brand.json'
        manifest.write_text(json.dumps(brand))
        before = m.sha(source)
        env = os.environ.get('PATH', '')
        os.environ['PATH'] = str(Path(self.debugfs).parent) + os.pathsep + str(Path(self.mkfs).parent) + os.pathsep + env
        try:
            result = m.install(source, self.root / 'derived.img', overlay, manifest, 'system',
                               'EMU_BRAND OS 1.0')
            self.assertTrue(all(f['target'] == '/build.prop' or f['target'] == '/media/bootanimation.zip'
                                for f in result['files']))
            self.assertEqual(m.sha(source), before)
            self.assertEqual(result['source_sha256'], before)
            self.assertNotEqual(result['derived_sha256'], before)
            self.assertFalse(result['boot_verified'])
            self.assertEqual(len(result['files']), 2)
            dump = self.root / 'prop.out'
            subprocess.run([self.debugfs, '-R', f'dump /build.prop {dump}', str(self.root / 'derived.img')],
                           check=True, capture_output=True)
            self.assertEqual(dump.read_bytes(), prop)
            stat = subprocess.run([self.debugfs, '-R', 'stat /build.prop', str(self.root / 'derived.img')],
                                  check=True, capture_output=True, text=True).stdout
            self.assertIn('Mode:  0600', stat)
            self.assertIn('User:  1000', stat)
            self.assertIn('Group:  1000', stat)
            label = self.root / 'label.out'
            subprocess.run([self.debugfs, '-R', f'ea_get -f {label} /media/bootanimation.zip security.selinux',
                            str(self.root / 'derived.img')], check=True, capture_output=True)
            self.assertEqual(label.read_bytes(), b'u:object_r:system_file:s0')
            with self.assertRaises(ValueError):
                m.install(source, self.root / 'bad.img', overlay, manifest, 'system', 'not the brand')
            self.assertFalse((self.root / 'bad.img').exists())
            with self.assertRaises(FileExistsError):
                m.install(source, self.root / 'derived.img', overlay, manifest, 'system')
        finally:
            os.environ['PATH'] = env

    def test_creates_missing_media_directory_with_inherited_label_only(self):
        tree = self.root / 'tree'
        tree.mkdir()
        (tree / 'build.prop').write_text('ro.build.display.id=upstream\n')
        source = self.root / 'system.img'
        source.write_bytes(bytes(16 * 1024 * 1024))
        subprocess.run([self.mkfs, '-q', '-F', '-d', str(tree), str(source)], check=True, capture_output=True)
        subprocess.run([self.debugfs, '-w', '-R', 'ea_set / security.selinux u:object_r:rootfs:s0',
                        str(source)], check=True, capture_output=True)
        subprocess.run([self.debugfs, '-w', '-R', 'ea_set /build.prop security.selinux u:object_r:system_file:s0',
                        str(source)], check=True, capture_output=True)
        overlay = self.root / 'overlay'
        (overlay / 'system/media').mkdir(parents=True)
        prop = b'ro.build.display.id=EMU_BRAND OS 1.0\n'
        (overlay / 'system/build.prop').write_bytes(prop)
        (overlay / 'system/media/bootanimation.zip').write_bytes(b'PK\x03\x04new')
        brand = {'installed': False, 'boot_verified': False, 'files': {
            'system/build.prop': {'sha256': hashlib.sha256(prop).hexdigest(), 'bytes': len(prop)},
            'system/media/bootanimation.zip': {'sha256': hashlib.sha256(b'PK\x03\x04new').hexdigest(), 'bytes': 8}}}
        manifest = self.root / 'brand.json'
        manifest.write_text(json.dumps(brand))
        old_path = os.environ.get('PATH', '')
        os.environ['PATH'] = str(Path(self.debugfs).parent) + os.pathsep + str(Path(self.mkfs).parent) + os.pathsep + old_path
        try:
            result = m.install(source, self.root / 'derived.img', overlay, manifest, 'system')
            self.assertEqual(result['created_directories'], ['/media'])
            slot = self.root / 'boot.out'
            subprocess.run([self.debugfs, '-R', f'dump /media/bootanimation.zip {slot}',
                            str(self.root / 'derived.img')], check=True, capture_output=True)
            self.assertEqual(slot.read_bytes(), b'PK\x03\x04new')
            label = self.root / 'media.label'
            subprocess.run([self.debugfs, '-R', f'ea_get -f {label} /media security.selinux',
                            str(self.root / 'derived.img')], check=True, capture_output=True)
            self.assertEqual(label.read_bytes(), b'u:object_r:rootfs:s0')
            saved = dict(m.INSTALL)
            try:
                m.INSTALL['system'] = tuple(saved['system']) + (
                    ('system/build.prop', ('/etc/evil.conf',), 0o644, ('',)),)
                with self.assertRaises(ValueError):
                    m.install(source, self.root / 'second.img', overlay, manifest, 'system')
                self.assertFalse((self.root / 'second.img').exists())
            finally:
                m.INSTALL.clear(); m.INSTALL.update(saved)
        finally:
            os.environ['PATH'] = old_path

    def test_android_rooted_system_keeps_system_prefixed_paths(self):
        tree = self.root / 'tree'
        (tree / 'system/etc').mkdir(parents=True)
        (tree / 'system/media').mkdir()
        (tree / 'system/build.prop').write_text('ro.build.display.id=upstream\n')
        (tree / 'system/media/bootanimation.zip').write_bytes(b'PK\x03\x04old')
        source = self.root / 'system.img'
        source.write_bytes(bytes(16 * 1024 * 1024))
        subprocess.run([self.mkfs, '-q', '-F', '-d', str(tree), str(source)], check=True, capture_output=True)
        for guest in ('/', '/system', '/system/build.prop', '/system/media', '/system/media/bootanimation.zip'):
            subprocess.run([self.debugfs, '-w', '-R', f'ea_set {guest} security.selinux u:object_r:system_file:s0',
                            str(source)], check=True, capture_output=True)
        overlay = self.root / 'overlay'
        (overlay / 'system/media').mkdir(parents=True)
        prop = b'ro.build.display.id=EMU_BRAND OS 1.0\n'
        (overlay / 'system/build.prop').write_bytes(prop)
        (overlay / 'system/media/bootanimation.zip').write_bytes(b'PK\x03\x04branded')
        brand = {'installed': False, 'boot_verified': False, 'files': {
            'system/build.prop': {'sha256': hashlib.sha256(prop).hexdigest(), 'bytes': len(prop)},
            'system/media/bootanimation.zip': {'sha256': hashlib.sha256(b'PK\x03\x04branded').hexdigest(),
                                               'bytes': 13}}}
        manifest = self.root / 'brand.json'
        manifest.write_text(json.dumps(brand))
        old_path = os.environ.get('PATH', '')
        os.environ['PATH'] = str(Path(self.debugfs).parent) + os.pathsep + str(Path(self.mkfs).parent) + os.pathsep + old_path
        try:
            result = m.install(source, self.root / 'derived.img', overlay, manifest, 'system',
                               'EMU_BRAND OS 1.0')
            targets = {f['overlay']: f['target'] for f in result['files']}
            self.assertEqual(targets['system/build.prop'], '/system/build.prop')
            self.assertEqual(targets['system/media/bootanimation.zip'], '/system/media/bootanimation.zip')
            self.assertEqual(result['created_directories'], [])
            dump = self.root / 'prop.out'
            subprocess.run([self.debugfs, '-R', f'dump /system/build.prop {dump}',
                            str(self.root / 'derived.img')], check=True, capture_output=True)
            self.assertEqual(dump.read_bytes(), prop)
            stat = subprocess.run([self.debugfs, '-R', 'stat /system/build.prop',
                                   str(self.root / 'derived.img')], check=True, capture_output=True, text=True).stdout
            self.assertIn('Mode:  0600', stat)
        finally:
            os.environ['PATH'] = old_path

    def test_installs_wallpaper_into_existing_etc_with_label(self):
        tree = self.root / 'tree'
        (tree / 'etc').mkdir(parents=True)
        (tree / 'build.prop').write_text('ro.build.display.id=upstream\n')
        source = self.root / 'system.img'
        source.write_bytes(bytes(16 * 1024 * 1024))
        subprocess.run([self.mkfs, '-q', '-F', '-d', str(tree), str(source)], check=True, capture_output=True)
        for path in ('/build.prop', '/etc'):
            subprocess.run([self.debugfs, '-w', '-R', f'ea_set {path} security.selinux u:object_r:system_file:s0', str(source)], check=True, capture_output=True)
        overlay = self.root / 'overlay'
        (overlay / 'system/etc').mkdir(parents=True)
        prop = b'ro.build.display.id=EMU_BRAND OS 1.0\nro.config.wallpaper=/system/etc/default_wallpaper.png\n'
        image = b'\x89PNG\r\n\x1a\nfixture'
        (overlay / 'system/build.prop').write_bytes(prop)
        (overlay / 'system/etc/default_wallpaper.png').write_bytes(image)
        brand = {'installed': False, 'boot_verified': False, 'files': {
            name: {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}
            for name, data in [('system/build.prop', prop), ('system/etc/default_wallpaper.png', image)]}}
        manifest = self.root / 'brand.json'
        manifest.write_text(json.dumps(brand))
        result = m.install(source, self.root / 'derived.img', overlay, manifest, 'system')
        self.assertEqual({f['overlay']: f['target'] for f in result['files']}['system/etc/default_wallpaper.png'], '/etc/default_wallpaper.png')
        dumped = self.root / 'wallpaper.out'
        subprocess.run([self.debugfs, '-R', f'dump /etc/default_wallpaper.png {dumped}', str(self.root / 'derived.img')], check=True, capture_output=True)
        self.assertEqual(dumped.read_bytes(), image)
        label = self.root / 'wallpaper.label'
        subprocess.run([self.debugfs, '-R', f'ea_get -f {label} /etc/default_wallpaper.png security.selinux', str(self.root / 'derived.img')], check=True, capture_output=True)
        self.assertEqual(label.read_bytes(), b'u:object_r:system_file:s0')
        self.assertFalse(result['boot_verified'])

    def test_refuses_manifest_claiming_install(self):
        manifest = self.root / 'brand.json'
        manifest.write_text(json.dumps({'installed': True, 'boot_verified': True, 'files': {}}))
        source = self.root / 'system.img'
        source.write_bytes(b'x')
        with self.assertRaises(ValueError):
            m.install(source, self.root / 'out.img', self.root, manifest, 'system')
        self.assertFalse((self.root / 'out.img').exists())


if __name__ == '__main__':
    unittest.main()
