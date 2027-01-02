"""Opt-in interposition on disposable replay system image; never certifies."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import patch_services_jar as ext4
import stage_reference_drm_handover as handover

OLD = b'setenv LD_PRELOAD /system/lib64/libnexus_sf_guard.so'
NEW = OLD + b':/system/lib64/libnexus_unmap_caller.so'


def inject(data):
    if data.count(OLD) != 1 or NEW in data:
        raise ValueError('unexpected SurfaceFlinger preload')
    return data.replace(OLD, NEW, 1)


def stage(image, library, expected):
    if not library.is_file() or library.is_symlink() or hashlib.sha256(library.read_bytes()).hexdigest() != expected:
        raise ValueError('diagnostic library fingerprint mismatch')
    rc = next((p for p in ('/system/etc/init/surfaceflinger.rc', '/etc/init/surfaceflinger.rc') if ext4._kind(image, p) == 'regular'), None)
    libdir = next((p for p in ('/system/lib64', '/lib64') if ext4._kind(image, p) == 'directory'), None)
    if not rc or not libdir:
        raise ValueError('missing SurfaceFlinger service or library directory')
    target = libdir + '/libnexus_unmap_caller.so'
    if ext4._kind(image, target) != 'absent':
        raise ValueError('diagnostic library already installed')
    with tempfile.TemporaryDirectory(prefix='sf-unmap-') as td:
        label = Path(td) / 'label'; check = Path(td) / 'check'; checklabel = Path(td) / 'checklabel'
        ext4._run_debugfs(image, f'ea_get -f {label} {libdir}/libc.so security.selinux')
        if not label.is_file() or not label.read_bytes():
            raise ValueError('missing system library label')
        for cmd in (f'write {library.resolve()} {target}', f'set_inode_field {target} mode 0100644', f'ea_set -f {label} {target} security.selinux'):
            ext4._run_debugfs(image, cmd, True)
        ext4._run_debugfs(image, f'dump {target} {check}')
        ext4._run_debugfs(image, f'ea_get -f {checklabel} {target} security.selinux')
        if not check.is_file() or check.read_bytes() != library.read_bytes() or not checklabel.is_file() or checklabel.read_bytes() != label.read_bytes():
            raise ValueError('diagnostic library readback mismatch')
    updated = handover.replace(image, rc, inject)
    return {'library_sha256': expected, 'service': updated, 'scope': 'intrusive disposable interposition; incomplete symbol coverage; not a fix or certification'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--system', type=Path, required=True)
    p.add_argument('--library', type=Path, required=True)
    p.add_argument('--sha256', required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    a.output.write_text(json.dumps(stage(a.system, a.library, a.sha256), indent=2) + '\n')


if __name__ == '__main__':
    main()
