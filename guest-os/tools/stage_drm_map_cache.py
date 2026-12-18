"""Stage the persistent DRM-mapping fix candidate into a disposable replay image.

Evidence basis: docs/phase3/boot-mapping-control-investigation.md records that
traced SurfaceFlinger threads faulted at addresses mapped from /dev/dri/card0
and successfully unmapped tens of milliseconds earlier, with the faulting PC
inside SwiftShader JIT code. This tool installs libnexus_drm_mapcache.so into
the system image, loads it into SurfaceFlinger via LD_PRELOAD, and starts a
bounded logcat collector for the shim's NexusMapCache tag in the vendor
graphics-diagnostic script. It changes SurfaceFlinger memory behavior and is a
disposable fix candidate, not a certification.
"""
import argparse
import hashlib
import re
import json
from pathlib import Path
import tempfile
import patch_services_jar as ext4
import stage_reference_drm_handover as handover

LIBRARY = '/system/lib64/libnexus_drm_mapcache.so'
PRELOAD_LIBRARY = b'/system/lib64/libnexus_drm_mapcache.so'
MINIMAL_TARGET = '/system/lib64/libnexus_mapcache_minimal.so'
MINIMAL_PRELOAD = b'/system/lib64/libnexus_mapcache_minimal.so'
MARKER = b'echo NEXUS_GRAPHICS_DIAG_BEGIN\n'
TAG = b'NEXUS_MAPCACHE_LOG_COLLECTOR_LAUNCH'
WORKER = (b'echo ' + TAG + b'\n'
          b'echo started > /data/nexus-worker-started.log 2>&1\n'
          b'( timeout 1600 logcat -b all -v epoch -f /data/nexus-mapcache.log '
          b'-r 256 -n 2 -s NexusMapCache:V \'*:S\' ) >/data/nexus-mapcache-status.log 2>&1 &\n'
          b'( timeout 900 sh -c \'timeout 60 sh -c "LD_PRELOAD=/system/lib64/libnexus_mapcache_minimal.so /system/bin/sh -c \'echo minimal-shell-ran\' > /data/nexus-minimal-ctor-test.log 2>&1"; '
          b'timeout 60 sh -c "LD_PRELOAD=/system/lib64/libnexus_drm_mapcache.so:/system/lib64/libnexus_mapcache_minimal.so /system/bin/sh -c \'echo both-shell-ran\' > /data/nexus-both-ctor-test.log 2>&1"; '
          b'LD_PRELOAD=/system/lib64/libnexus_drm_mapcache.so /system/bin/sh -c "echo shim-test-shell-ran" > /data/nexus-shim-ctor-test.log 2>&1; '
          b'i=0; while [ $i -lt 300 ]; do '
          b'sf=$(pidof surfaceflinger); if [ -n "$sf" ]; then '
          b'if [ ! -f /data/nexus-shim-file.log ]; then sha256sum /system/lib64/libnexus_drm_mapcache.so > /data/nexus-shim-file.log 2>&1; fi; '
          b'if [ ! -f /data/nexus-shim-ctor-test-late.log ]; then LD_PRELOAD=/system/lib64/libnexus_drm_mapcache.so /system/bin/sh -c "echo shim-test-shell-ran" > /data/nexus-shim-ctor-test-late.log 2>&1; fi; '
          b'cp /proc/$sf/maps /data/nexus-sf-full-maps.log 2>/dev/null; '
          b'cp /proc/$sf/status /data/nexus-sf-status.log 2>/dev/null; '
          b'grep -a "stack size" /proc/$sf/limits > /data/nexus-sf-limits.log 2>/dev/null; '
          b'tr "\\0" "\\n" </proc/$sf/environ | grep -a LD_PRELOAD > /data/nexus-sf-env.txt 2>/dev/null; '
          b'grep -a -A 14 "service surfaceflinger" /system/etc/init/surfaceflinger.rc > /data/nexus-sf-rc.log 2>/dev/null; '
          b'grep -a mapcache /proc/$sf/maps > /data/nexus-sf-shim-maps.log 2>/dev/null; '
          b'echo "probe $i pid=$sf alive=$(kill -0 $sf 2>/dev/null && echo yes || echo no)" >> /data/nexus-sf-env.log 2>/dev/null; fi; '
          b'i=$((i+1)); sleep 3; done\' ) >/dev/null 2>&1 &\n')


def inject_preload(data):
    if PRELOAD_LIBRARY in data:
        raise ValueError('map cache preload already staged')
    marker = b'setenv LD_PRELOAD '
    if marker in data:
        line_start = data.index(marker)
        line_end = data.index(b'\n', line_start)
        line = data[line_start:line_end]
        return data[:line_end] + b':' + PRELOAD_LIBRARY + data[line_end:]
    service = b'service surfaceflinger /system/bin/surfaceflinger'
    if data.count(service) != 1:
        raise ValueError('unexpected surfaceflinger service definition')
    i = data.index(service) + len(service)
    # Fix candidate for the observed SIGSEGV mode: the kernel register dumps
    # show SurfaceFlinger's main thread faulting on stack spills just below
    # the mapped main-stack region while executing JIT-compiled SwiftShader
    # code, i.e. the 8 MiB default RLIMIT_STACK is exhausted. init accepts
    # 'rlimit stack <cur> <max>' per service; 64 MiB leaves headroom without
    # affecting other services. 'console' sends service stderr to the serial
    # console so a failed LD_PRELOAD link stays visible. Disposable only.
    staged = data[:i] + (b'\n    console\n    rlimit stack 67108864 67108864\n'
                         b'    setenv LD_PRELOAD ' + PRELOAD_LIBRARY + data[i:])
    # The recorder writes crash evidence to /dev/kmsg; /dev/kmsg is root:log
    # 0664, so the service needs the 'log' supplementary group. Scoped to the
    # SurfaceFlinger service block only.
    block_end = staged.find(b'\nservice ', i)
    if block_end < 0: block_end = len(staged)
    block = staged[i:block_end]
    group_match = re.search(rb'(?m)^[ \t]*group[ \t]+([^\n]*)$', block)
    if group_match:
        names = group_match.group(1).split()
        if b'log' not in names:
            new_line = b'group ' + b' '.join(names + [b'log']) + b'\n'
            block = block[:group_match.start()] + new_line + block[group_match.end():]
        updated_block = block
    else:
        raise ValueError('SurfaceFlinger service has no group line to extend for kmsg evidence')
    return staged[:i] + updated_block + staged[block_end:]


def inject_collector(data):
    if data.count(MARKER) != 1 or TAG in data:
        raise ValueError('graphics diagnostic script missing, ambiguous, or already modified')
    return data.replace(MARKER, MARKER + WORKER, 1)


def stage(system, vendor, library, expected, minimal_library, minimal_expected):
    if not library.is_file() or library.is_symlink() or hashlib.sha256(library.read_bytes()).hexdigest() != expected:
        raise ValueError('map cache library fingerprint mismatch')
    if not minimal_library.is_file() or minimal_library.is_symlink() or \
            hashlib.sha256(minimal_library.read_bytes()).hexdigest() != minimal_expected:
        raise ValueError('minimal discriminator library fingerprint mismatch')
    system, vendor = Path(system), Path(vendor)
    rc = next((p for p in ('/system/etc/init/surfaceflinger.rc', '/etc/init/surfaceflinger.rc')
               if ext4._kind(system, p) == 'regular'), None)
    libdir = next((p for p in ('/system/lib64', '/lib64') if ext4._kind(system, p) == 'directory'), None)
    if not rc or not libdir:
        raise ValueError('missing SurfaceFlinger service or system library directory')
    target = libdir + '/libnexus_drm_mapcache.so'
    minimal_target = libdir + '/libnexus_mapcache_minimal.so'
    if ext4._kind(system, target) != 'absent':
        raise ValueError('map cache library already installed')
    if ext4._kind(system, minimal_target) != 'absent':
        raise ValueError('minimal discriminator library already installed')
    with tempfile.TemporaryDirectory(prefix='drm-mapcache-') as td:
        label = Path(td) / 'label'; check = Path(td) / 'check'; checklabel = Path(td) / 'checklabel'
        ext4._run_debugfs(system, f'ea_get -f {label} {libdir}/libc.so security.selinux')
        if not label.is_file() or not label.read_bytes():
            raise ValueError('missing system library label')
        for cmd in (f'write {library.resolve()} {target}', f'set_inode_field {target} mode 0100644',
                    f'ea_set -f {label} {target} security.selinux',
                    f'write {minimal_library.resolve()} {minimal_target}', f'set_inode_field {minimal_target} mode 0100644',
                    f'ea_set -f {label} {minimal_target} security.selinux'):
            ext4._run_debugfs(system, cmd, True)
        ext4._run_debugfs(system, f'dump {target} {check}')
        ext4._run_debugfs(system, f'ea_get -f {checklabel} {target} security.selinux')
        if not check.is_file() or check.read_bytes() != library.read_bytes() or \
                not checklabel.is_file() or checklabel.read_bytes() != label.read_bytes():
            raise ValueError('map cache library readback mismatch')
        ext4._run_debugfs(system, f'dump {minimal_target} {check}')
        ext4._run_debugfs(system, f'ea_get -f {checklabel} {minimal_target} security.selinux')
        if not check.is_file() or check.read_bytes() != minimal_library.read_bytes() or \
                not checklabel.is_file() or checklabel.read_bytes() != label.read_bytes():
            raise ValueError('minimal discriminator library readback mismatch')
    updated_rc = handover.replace(system, rc, inject_preload)
    updated_worker = handover.replace(vendor, '/bin/nexus-graphics-diag.sh', inject_collector)
    return {'library_sha256': expected, 'minimal_library_sha256': minimal_expected,
            'surfaceflinger_service': updated_rc,
            'graphics_diagnostic': updated_worker,
            'scope': 'disposable persistent DRM-mapping fix candidate; not a certification'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--system', type=Path, required=True)
    p.add_argument('--vendor', type=Path, required=True)
    p.add_argument('--library', type=Path, required=True)
    p.add_argument('--sha256', required=True)
    p.add_argument('--minimal-library', type=Path, required=True)
    p.add_argument('--minimal-sha256', required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    a.output.write_text(json.dumps(stage(a.system, a.vendor, a.library, a.sha256,
                                         a.minimal_library, a.minimal_sha256), indent=2) + '\n')


if __name__ == '__main__':
    main()
