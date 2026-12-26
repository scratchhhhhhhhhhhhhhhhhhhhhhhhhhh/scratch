"""Summarize guest-generated Android runtime-permission state, without editing it.

This is a structural offline inspection; it does not establish that a guest
accepted the file, that default grants completed, or that copying it is safe.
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

CORE = ('com.android.launcher3', 'com.android.systemui', 'com.android.settings',
        'com.android.providers.settings', 'com.android.wallpaper',
        'org.calyxos.backup.contacts')


def summarize(data):
    root = ET.fromstring(data)
    if root.tag != 'runtime-permissions':
        raise ValueError('not a runtime-permissions document')
    version = root.get('version')
    if version is not None and not re.fullmatch(r'-?\d+', version):
        raise ValueError('invalid permission version')
    packages, shared = {}, {}
    for element in root:
        if element.tag not in ('package', 'shared-user'):
            raise ValueError('unexpected runtime-permission element: ' + element.tag)
        name = element.get('name')
        if not name:
            raise ValueError('missing package or shared-user name')
        group = packages if element.tag == 'package' else shared
        if name in group:
            raise ValueError('duplicate package or shared-user name: ' + name)
        permissions = []
        for item in element:
            if item.tag != 'permission' or not item.get('name'):
                raise ValueError('invalid permission entry in ' + name)
            if item.get('granted') not in ('true', 'false'):
                raise ValueError('invalid granted value in ' + name)
            flags = item.get('flags')
            if not flags or not re.fullmatch(r'[0-9a-fA-F]+', flags):
                raise ValueError('invalid permission flags in ' + name)
            permissions.append({'name': item.get('name'), 'granted': item.get('granted'), 'flags': flags})
        group[name] = permissions
    return {'version': version, 'fingerprint': root.get('fingerprint'),
            'package_count': len(packages), 'shared_user_count': len(shared),
            'package_permission_count': sum(map(len, packages.values())),
            'shared_permission_count': sum(map(len, shared.values())),
            'core_packages': {name: packages.get(name) for name in CORE},
            'shared_user_names': sorted(shared),
            'sha256': hashlib.sha256(data).hexdigest(),
            'scope': 'offline parse only; not proof default policy completed or that replay is safe'}


def inspect(snapshot):
    with tempfile.TemporaryDirectory(prefix='runtime-permissions-') as td:
        tmp = Path(td)
        image, output = tmp / 'data.img', tmp / 'runtime-permissions.xml'
        with gzip.open(snapshot, 'rb') as source, image.open('wb') as dest:
            shutil.copyfileobj(source, dest)
        check = subprocess.run(['e2fsck', '-E', 'journal_only', '-y', str(image)],
                               capture_output=True, text=True, timeout=300)
        if check.returncode not in (0, 1):
            raise ValueError('journal replay failed: ' + check.stderr[-1000:])
        # Android 11 permission APEX persists the live state in device-encrypted
        # APEX data. The system/users path is the legacy migration fallback.
        for guest in ('/data/misc_de/0/apexdata/com.android.permission/runtime-permissions.xml',
                      '/misc_de/0/apexdata/com.android.permission/runtime-permissions.xml',
                      '/data/system/users/0/runtime-permissions.xml',
                      '/system/users/0/runtime-permissions.xml'):
            output.unlink(missing_ok=True)
            subprocess.run(['debugfs', '-R', f'dump {guest} {output}', str(image)],
                           capture_output=True, text=True, timeout=120)
            if output.is_file() and output.stat().st_size:
                if output.stat().st_size > 32 * 1024 * 1024:
                    raise ValueError('runtime-permissions file too large')
                result = summarize(output.read_bytes())
                result['guest_path'] = guest
                result['file_metadata'] = {}
                for metadata_path in ('/misc_de', '/misc_de/0', '/misc_de/0/apexdata',
                                      '/misc_de/0/apexdata/com.android.permission', guest):
                    stat = subprocess.run(['debugfs', '-R', 'stat ' + metadata_path, str(image)],
                                          capture_output=True, text=True, timeout=120).stdout
                    m = re.search(r'Type:\s*(\w+).*?Mode:\s*([0-7]+).*?User:\s*(\d+).*?Group:\s*(\d+)', stat, re.S)
                    label = tmp / 'label'
                    label.unlink(missing_ok=True)
                    attr_result = subprocess.run(['debugfs', '-R', f'ea_get -f {label} {metadata_path} security.selinux', str(image)],
                                                 capture_output=True, text=True, timeout=120)
                    attr_list = subprocess.run(['debugfs', '-R', 'ea_list ' + metadata_path, str(image)],
                                               capture_output=True, text=True, timeout=120)
                    result['file_metadata'][metadata_path] = {
                        'xattr_list': attr_list.stdout.strip()[:600],
                        'selinux_probe': (attr_result.stdout + attr_result.stderr).strip()[-400:],
                        'type': m.group(1) if m else None, 'mode': m.group(2) if m else None,
                        'uid': int(m.group(3)) if m else None, 'gid': int(m.group(4)) if m else None,
                        'selinux': label.read_bytes().rstrip(b'\x00').decode('utf-8', 'replace') if label.is_file() and label.stat().st_size else None}
                result['package_settings'] = 'not captured'
                for package_path in ('/data/system/packages.xml', '/system/packages.xml'):
                    package_file = tmp / 'packages.xml'
                    package_file.unlink(missing_ok=True)
                    subprocess.run(['debugfs', '-R', f'dump {package_path} {package_file}', str(image)],
                                   capture_output=True, text=True, timeout=120)
                    if package_file.is_file() and 0 < package_file.stat().st_size <= 32 * 1024 * 1024:
                        root = ET.parse(package_file).getroot()
                        if root.tag != 'packages':
                            raise ValueError('unexpected package settings root')
                        found = {p.get('name'): {'codePath': p.get('codePath'),
                                                  'sharedUserId': p.get('sharedUserId')}
                                 for p in root.findall('package') if p.get('name') in CORE}
                        package_nodes = root.findall('package')
                        shared_nodes = root.findall('shared-user')
                        perm_root = ET.fromstring(output.read_bytes())
                        package_names = {p.get('name') for p in package_nodes}
                        shared_names = {p.get('name') for p in shared_nodes}
                        xml_packages = {p.get('name') for p in perm_root if p.tag == 'package'}
                        xml_shared = {p.get('name') for p in perm_root if p.tag == 'shared-user'}
                        codepaths = [p.get('codePath', '') for p in package_nodes]
                        path_roots = {}
                        for path in codepaths:
                            prefix = '/' + '/'.join(path.lstrip('/').split('/')[:2]) if path else '<missing>'
                            path_roots[prefix] = path_roots.get(prefix, 0) + 1
                        result['package_settings'] = {'file': package_path,
                            'queried': {name: found.get(name) for name in CORE},
                            'package_count': len(package_nodes), 'shared_user_count': len(shared_nodes),
                            'runtime_packages_missing': sorted(xml_packages - package_names),
                            'runtime_shared_users_missing': sorted(xml_shared - shared_names),
                            'data_package_codepaths': [p for p in codepaths if p.startswith('/data/')],
                            'updated_system_packages': len(root.findall('updated-package')),
                            'codepath_roots': path_roots,
                            'missing_codepath_count': sum(not p for p in codepaths)}
                        break
                return result
        return {'status': 'not captured', 'scope': 'offline snapshot; absence is inconclusive'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    args = parser.parse_args()
    print('::notice::RUNTIME_PERMISSIONS_SUMMARY=' + json.dumps(inspect(args.snapshot)), flush=True)


if __name__ == '__main__':
    main()
