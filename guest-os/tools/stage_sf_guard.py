"""Install an opt-in SurfaceFlinger master-drop diagnostic into a disposable image."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

DEBUGFS = shutil.which('debugfs') or '/usr/sbin/debugfs'


def inject(data):
    pattern = rb'(?m)^service[ \t]+surfaceflinger[ \t]+/system/bin/surfaceflinger[ \t]*$'
    matches = list(re.finditer(pattern, data))
    if len(matches) != 1 or b'LD_PRELOAD' in data:
        raise ValueError('unexpected surfaceflinger service or existing preload')
    i = matches[0].end()
    return data[:i] + b'\n    setenv LD_PRELOAD /system/lib64/libnexus_sf_guard.so\n    setenv NEXUS_DRM_TRACE_IOCTL 1' + data[i:]


def stage(image, guard, expected, manifest):
    image, guard = Path(image), Path(guard)
    if not image.is_file() or image.is_symlink() or not guard.is_file() or guard.is_symlink():
        raise ValueError('expected regular disposable image and guard')
    if hashlib.sha256(guard.read_bytes()).hexdigest() != expected:
        raise ValueError('guard fingerprint mismatch')
    with tempfile.TemporaryDirectory(prefix='nexus-sf-') as directory:
        tmp = Path(directory)
        def run(command, write=False):
            proc = subprocess.run([DEBUGFS, *(['-w'] if write else []), '-R', command, str(image)],
                                  capture_output=True, text=True, check=True, timeout=120)
            err = proc.stderr.lower()
            if write and any(x in err for x in ('error', 'not found', 'no such', 'failed')):
                raise ValueError(proc.stderr)
            return proc.stdout
        def exists(path):
            return 'Inode:' in run('stat ' + path)
        rc = next((p for p in ('/system/etc/init/surfaceflinger.rc', '/etc/init/surfaceflinger.rc') if exists(p)), None)
        libdir = next((p for p in ('/system/lib64', '/lib64') if exists(p)), None)
        if not rc or not libdir:
            raise ValueError('missing surfaceflinger rc or system library directory')
        lib = libdir + '/libnexus_sf_guard.so'
        if exists(lib):
            raise ValueError('guard already exists')
        original = tmp / 'original.rc'
        run(f'dump {rc} {original}')
        payload = inject(original.read_bytes())
        label = tmp / 'rc-label'
        run(f'ea_get -f {label} {rc} security.selinux')
        lib_label = tmp / 'lib-label'
        run(f'ea_get -f {lib_label} {libdir}/libc.so security.selinux')
        if not label.is_file() or not lib_label.is_file() or not label.stat().st_size or not lib_label.stat().st_size:
            raise ValueError('missing existing system labels')
        modified = tmp / 'modified.rc'; modified.write_bytes(payload)
        run('rm ' + rc, True)
        run(f'write {modified} {rc}', True)
        run(f'set_inode_field {rc} mode 0100644', True)
        run(f'ea_set -f {label} {rc} security.selinux', True)
        run(f'write {guard.resolve()} {lib}', True)
        run(f'set_inode_field {lib} mode 0100644', True)
        run(f'ea_set -f {lib_label} {lib} security.selinux', True)
        for guest, expected_bytes in ((rc, payload), (lib, guard.read_bytes())):
            check = tmp / ('check-' + str(len(expected_bytes)))
            run(f'dump {guest} {check}')
            if check.read_bytes() != expected_bytes:
                raise ValueError('image readback mismatch: ' + guest)
        Path(manifest).write_text(json.dumps({'rc': rc, 'library': lib, 'guard_sha256': expected,
                                              'scope': 'disposable diagnostic, not certification'}, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--guard', required=True)
    parser.add_argument('--guard-sha256', required=True)
    parser.add_argument('--manifest', required=True)
    args = parser.parse_args()
    stage(args.image, args.guard, args.guard_sha256, args.manifest)


if __name__ == '__main__':
    main()
