"""Stage one validated, captured runtime policy on fresh disposable data.

The legacy path consumes <item> children, not the permission APEX's
<permission> children. This diagnostic copies the full captured policy and
converts only those tag names; it does not invent, grant or revoke permissions.
A matching fingerprint may suppress the user-wide default-permission upgrade.
This is not a compatibility, security, ART or boot certification.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET

import audit_default_permissions
import audit_permission_replay as replay
import inspect_runtime_permissions as inspection
import patch_services_jar as services

SNAPSHOT_SHA = 'c59f86c6e35ba32aa08da2812b16c4be36370d18f5411546d1aa1ee302615b7a'
FINGERPRINT = 'Sat Sep  2 13:18:01 CST 2023?pc_version=300000000'
VERSION = '8'
DEST = '/data/system/users/0/runtime-permissions.xml'
LABEL = b'u:object_r:system_data_file:s0\x00'


def validate_runtime(data):
    result = inspection.summarize(data)
    if (result['sha256'] != SNAPSHOT_SHA or result['version'] != VERSION or
            result['fingerprint'] != FINGERPRINT or result['package_count'] != 121 or
            result['shared_user_count'] != 9):
        raise ValueError('captured permission state does not match pinned guest evidence')
    return result


def legacy_convert(data):
    validate_runtime(data)
    root = ET.fromstring(data)
    # Strict allowlists avoid silently changing metadata unknown to this reader.
    if set(root.attrib) != {'version', 'fingerprint'}:
        raise ValueError('unexpected runtime permission root attributes')
    for group in root:
        if group.tag not in ('package', 'shared-user') or set(group.attrib) != {'name'}:
            raise ValueError('unexpected permission group attributes')
        for item in group:
            if item.tag != 'permission' or set(item.attrib) != {'name', 'granted', 'flags'} or len(item):
                raise ValueError('unexpected permission entry attributes')
            item.tag = 'item'
    result = ET.tostring(root, encoding='utf-8', xml_declaration=True) + b'\n'
    check = ET.fromstring(result)
    for group in check:
        for item in group:
            if item.tag != 'item':
                raise ValueError('legacy permission serialization failed')
            item.tag = 'permission'
    original = ET.fromstring(data)
    # Structural equality includes group/item order and all attribute values.
    def structure(node):
        return (node.tag, dict(node.attrib), [structure(child) for child in node])
    if structure(check) != structure(original):
        raise ValueError('legacy policy does not round-trip to captured state')
    return result


def read_snapshot(snapshot):
    with tempfile.TemporaryDirectory(prefix='captured-runtime-state-') as td:
        tmp = Path(td)
        img, xml = tmp / 'data.img', tmp / 'runtime.xml'
        with gzip.open(snapshot, 'rb') as src, img.open('wb') as out:
            shutil.copyfileobj(src, out)
        check = subprocess.run(['e2fsck', '-E', 'journal_only', '-y', str(img)],
                               capture_output=True, text=True, timeout=300)
        if check.returncode not in (0, 1):
            raise ValueError('snapshot journal replay failed')
        replay.dump(img, '/misc_de/0/apexdata/com.android.permission/runtime-permissions.xml', xml)
        return xml.read_bytes()


def validate_default_xml(image, captured):
    report = audit_default_permissions.audit(image)
    packages = set(captured['packages'])
    entries = [entry['package'] for file in report['files'] for entry in file['exceptions']]
    missing = sorted(set(entries) - packages)
    if missing:
        raise ValueError('default permission references absent captured package: ' + ', '.join(missing))
    return {'directories': report['directories'], 'xml_files': len(report['files']),
            'exception_entries': len(entries), 'absent_packages': missing,
            'scope': 'system-image default-permission XML syntax and captured package names; runtime parser unverified'}


def install(image, payload):
    image = Path(image)
    if image.is_symlink() or not image.is_file():
        raise ValueError('data image must be a regular file')
    root = ET.fromstring(payload)
    if root.tag != 'runtime-permissions' or root.get('version') != VERSION or root.get('fingerprint') != FINGERPRINT:
        raise ValueError('invalid legacy policy')
    for guest in (DEST, DEST + '.bak', DEST + '.new',
                  '/data/misc_de/0/apexdata/com.android.permission/runtime-permissions.xml'):
        if services._kind(image, guest) != 'absent':
            raise ValueError('refuse to overwrite existing permission state: ' + guest)
    directory = '/data/system/users/0'
    if services._kind(image, directory) != 'directory':
        raise ValueError('fresh user-0 system directory missing')
    with tempfile.TemporaryDirectory(prefix='runtime-seed-') as td:
        tmp = Path(td)
        file, label = tmp / 'policy.xml', tmp / 'label'
        file.write_bytes(payload)
        label.write_bytes(LABEL)
        for command in (f'write {file} {DEST}', f'set_inode_field {DEST} uid 1000',
                        f'set_inode_field {DEST} gid 1000', f'set_inode_field {DEST} mode 0100600',
                        f'ea_set -f {label} {DEST} security.selinux'):
            services._run_debugfs(image, command, True)
        read, readlabel = tmp / 'readback.xml', tmp / 'readback.label'
        services._run_debugfs(image, f'dump {DEST} {read}')
        services._run_debugfs(image, f'ea_get -f {readlabel} {DEST} security.selinux')
        stat = services._run_debugfs(image, 'stat ' + DEST)
        if (not read.is_file() or read.read_bytes() != payload or not readlabel.is_file() or
                readlabel.read_bytes() != LABEL or not re.search(r'Mode:\s*0?600\b', stat) or
                not re.search(r'User:\s*1000\b', stat) or not re.search(r'Group:\s*1000\b', stat)):
            raise ValueError('permission seed or inode metadata readback failed')
    return {'path': DEST, 'sha256': hashlib.sha256(payload).hexdigest(),
            'owner': '1000:1000', 'mode': '0600', 'security.selinux': LABEL.rstrip(b'\x00').decode(),
            'source_sha256': SNAPSHOT_SHA, 'package_entries': 121, 'shared_user_entries': 9,
            'version': VERSION, 'extended_fingerprint': FINGERPRINT,
            'scope': 'diagnostic offline legacy seed; global permission upgrade may be skipped; runtime acceptance unverified'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--snapshot', type=Path, required=True)
    p.add_argument('--system', type=Path, required=True)
    p.add_argument('--image', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    captured = replay.prepare(args.snapshot)
    policy = validate_default_xml(args.system, captured)
    seed = install(args.image, legacy_convert(read_snapshot(args.snapshot)))
    args.output.write_text(json.dumps({'seed': seed, 'default_permissions': policy}, indent=2) + '\n')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        detail = (type(error).__name__ + ': ' + str(error)).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
        print('::error::CAPTURED_PERMISSION_SEED_FAILED=' + detail[:3000], flush=True)
        raise
