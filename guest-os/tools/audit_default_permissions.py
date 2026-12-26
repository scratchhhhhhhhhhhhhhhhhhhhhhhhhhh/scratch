"""Read-only audit of Android default-permissions XML in a staged system image.

Entries name Android packages, not APK directory names. This audit does not
infer that a package is absent from a debloat stem or change any grants.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import debloat
import patch_services_jar as services

DIRECTORIES = ('/system/etc/default-permissions', '/etc/default-permissions',
               '/system_ext/etc/default-permissions', '/product/etc/default-permissions')


def inspect_xml(data):
    root = ET.fromstring(data)
    if root.tag != 'exceptions':
        raise ValueError('default permissions root must be <exceptions>')
    entries = []
    for item in root:
        if item.tag != 'exception' or not item.get('package'):
            raise ValueError('invalid exception element')
        perms = []
        for perm in item:
            if perm.tag != 'permission' or not perm.get('name'):
                raise ValueError('invalid permission element for ' + item.get('package'))
            for attr in ('fixed', 'whitelisted'):
                if perm.get(attr) is not None and perm.get(attr) not in ('true', 'false'):
                    raise ValueError('invalid ' + attr + ' boolean')
            perms.append({'name': perm.get('name'), 'fixed': perm.get('fixed'),
                          'whitelisted': perm.get('whitelisted')})
        entries.append({'package': item.get('package'), 'permissions': perms})
    return entries


def audit(image):
    result = {'directories': {}, 'files': [],
              'scope': 'system-image XML syntax and listed identities only; installation and runtime grant policy unverified'}
    image = Path(image)
    def debug(cmd):
        return services._run_debugfs(image, cmd)
    with tempfile.TemporaryDirectory(prefix='default-permissions-') as tmp:
        output = Path(tmp) / 'permissions.xml'
        for directory in DIRECTORIES:
            kind = debloat.kind(debug, directory)
            result['directories'][directory] = kind
            if kind != 'directory':
                continue
            for name in debloat.list_dir(image, directory, debug):
                if not name.endswith('.xml'):
                    continue
                if not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
                    raise ValueError('unsafe permission filename')
                path = directory + '/' + name
                if debloat.kind(debug, path) != 'regular':
                    raise ValueError('default-permissions XML is not regular: ' + path)
                output.unlink(missing_ok=True)
                services._run_debugfs(image, f'dump {path} {output}')
                if not output.is_file() or not 0 < output.stat().st_size <= 4 * 1024 * 1024:
                    raise ValueError('unreadable/oversized permission XML: ' + path)
                data = output.read_bytes()
                result['files'].append({'path': path, 'sha256': hashlib.sha256(data).hexdigest(),
                                        'exceptions': inspect_xml(data)})
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--image', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    args.output.write_text(json.dumps(audit(args.image), indent=2) + '\n')


if __name__ == '__main__':
    main()
