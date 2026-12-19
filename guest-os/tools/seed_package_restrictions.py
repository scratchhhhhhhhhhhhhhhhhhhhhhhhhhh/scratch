"""Seed requested package states on a fresh disposable diagnostic data image.

The package names are from a pinned guest snapshot, not an exhaustive APK scan.
Default state is invented for this experiment and may change package behavior.
Android can ignore entries absent from packages.xml and can rewrite this file.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile
import xml.etree.ElementTree as ET

import audit_permission_replay as replay
import patch_services_jar as ext4

DEST = '/data/system/users/0/package-restrictions.xml'
LABEL = b'u:object_r:system_data_file:s0\x00'
NAME = re.compile(r'[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*\Z')


def render(names):
    names = list(names)
    if not names or len(set(names)) != len(names) or any(not NAME.fullmatch(n) for n in names):
        raise ValueError('invalid or duplicate captured package name')
    root = ET.Element('package-restrictions')
    for name in sorted(names):
        # AOSP Android 11 Settings.java uses "inst", not "installed".
        ET.SubElement(root, 'pkg', {'name': name, 'enabled': '0', 'inst': 'true', 'stopped': 'false'})
    return ET.tostring(root, encoding='utf-8', xml_declaration=True) + b'\n'


def install(image, names):
    image = Path(image)
    if image.is_symlink() or not image.is_file():
        raise ValueError('data image must be a regular file')
    for path in (DEST, DEST.replace('.xml', '-backup.xml'), DEST + '.bak', DEST + '.new'):
        if ext4._kind(image, path) != 'absent':
            raise ValueError('refuse to overwrite existing state: ' + path)
    if ext4._kind(image, '/data/system/users/0') != 'directory':
        raise ValueError('fresh user-0 directory missing')
    data = render(names)
    with tempfile.TemporaryDirectory(prefix='package-restrictions-') as td:
        tmp = Path(td)
        payload, label, check, checklabel = (tmp / name for name in ('seed.xml', 'label', 'read.xml', 'read.label'))
        payload.write_bytes(data)
        label.write_bytes(LABEL)
        for command in (f'write {payload} {DEST}', f'set_inode_field {DEST} uid 1000',
                        f'set_inode_field {DEST} gid 1000', f'set_inode_field {DEST} mode 0100600',
                        f'ea_set -f {label} {DEST} security.selinux'):
            ext4._run_debugfs(image, command, True)
        ext4._run_debugfs(image, f'dump {DEST} {check}')
        ext4._run_debugfs(image, f'ea_get -f {checklabel} {DEST} security.selinux')
        stat = ext4._run_debugfs(image, 'stat ' + DEST)
        if (ext4._kind(image, DEST) != 'regular' or not check.is_file() or check.read_bytes() != data or
                not checklabel.is_file() or checklabel.read_bytes() != LABEL or
                not re.search(r'Mode:\s*0?600\b', stat) or not re.search(r'User:\s*1000\b', stat) or
                not re.search(r'Group:\s*1000\b', stat)):
            raise ValueError('package restrictions readback or metadata mismatch')
    return {'path': DEST, 'sha256': hashlib.sha256(data).hexdigest(), 'package_count': len(names),
            'owner': '1000:1000', 'mode': '0600', 'security.selinux': LABEL.rstrip(b'\x00').decode(),
            'scope': 'invented default state for captured package names on fresh disposable data; not an exhaustive APK inventory; runtime acceptance and write suppression unverified'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--snapshot', type=Path, required=True)
    p.add_argument('--image', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    captured = replay.prepare(a.snapshot)
    result = install(a.image, list(captured['packages']))
    result['package_settings_sha256'] = captured['package_settings_sha256']
    a.output.write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    main()
