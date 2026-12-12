"""Patch one audited SurfaceFlinger allocation request in a disposable image.

This changes the requested buffer format, not the FourCC of existing memory.
The renderer, allocator, HWC, and scanout still must demonstrate compatibility.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

EXPECTED_SHA256 = '1249402252903fa106603b2d45efab6c3cfcba2742f075742d2b4cf0707ffa7e'
# x86_64: native_window perform operation 9 (SET_BUFFERS_FORMAT), format 1.
# Keep the neighboring virtual-call sequence so other constant 1s cannot match.
OLD = bytes.fromhex('48 89 df be 09 00 00 00 ba 01 00 00 00 31 c0 ff 93 98 00 00 00')
NEW = bytes.fromhex('48 89 df be 09 00 00 00 ba 05 00 00 00 31 c0 ff 93 98 00 00 00')


def patch(data, expected=EXPECTED_SHA256):
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('unrecognized SurfaceFlinger ELF hash')
    if data.count(OLD) != 1:
        raise ValueError('client format instruction is missing or ambiguous')
    return data.replace(OLD, NEW, 1)


def stage(image, manifest):
    image = Path(image)
    if not image.is_file() or image.is_symlink():
        raise ValueError('expected disposable regular image')
    def run(cmd, write=False):
        result = subprocess.run(['debugfs', *(['-w'] if write else []), '-R', cmd, str(image)],
                                capture_output=True, text=True, check=True, timeout=120)
        if write and any(x in (result.stdout + result.stderr).lower() for x in ('error', 'not found', 'no such', 'failed')):
            raise ValueError(result.stderr)
        return result.stdout
    with tempfile.TemporaryDirectory(prefix='sf-bgra-') as d:
        root = Path(d)
        guest = next((p for p in ('/system/lib64/libsurfaceflinger.so', '/lib64/libsurfaceflinger.so')
                      if 'Inode:' in run('stat ' + p)), None)
        if not guest:
            raise ValueError('SurfaceFlinger library missing')
        orig, modified, check, label, check_label = [root / x for x in ('original', 'modified', 'check', 'label', 'check-label')]
        run(f'dump {guest} {orig}')
        raw = orig.read_bytes()
        payload = patch(raw)
        run(f'ea_get -f {label} {guest} security.selinux')
        if not label.is_file() or not label.stat().st_size:
            raise ValueError('SurfaceFlinger SELinux label missing')
        modified.write_bytes(payload)
        run('rm ' + guest, True)
        run(f'write {modified} {guest}', True)
        run(f'set_inode_field {guest} mode 0100644', True)
        run(f'ea_set -f {label} {guest} security.selinux', True)
        run(f'dump {guest} {check}')
        run(f'ea_get -f {check_label} {guest} security.selinux')
        if check.read_bytes() != payload or label.read_bytes() != check_label.read_bytes():
            raise ValueError('library or SELinux label readback mismatch')
        Path(manifest).write_text(json.dumps({'library': guest, 'before': EXPECTED_SHA256,
            'after': hashlib.sha256(payload).hexdigest(), 'offset': raw.index(OLD) + 9,
            'from_hal_format': 1, 'to_hal_format': 5,
            'scope': 'disposable diagnostic, allocation request only; rendering and color unverified'}, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--manifest', required=True)
    args = parser.parse_args()
    stage(args.image, args.manifest)


if __name__ == '__main__':
    main()
