"""Suppress the init bootanim service in disposable diagnostic partitions.

Renaming and disabling the single known service prevents ordinary class starts
and SurfaceFling's explicit 'bootanim' init start from resolving to it. Static
init-file inspection does not establish that no other process directly executes
the binary, nor does it cover init definitions in APEX or dynamic partitions.
"""
import argparse
import json
from pathlib import Path
import re
import tempfile

import patch_services_jar as ext4
import stage_drm_vendor as vendor
import stage_reference_drm_handover as handover

PROPERTIES = {
    'debug.sf.nobootanimation': '1', 'ro.bootanim.disable': '1',
    'persist.sys.animation_scale': '0', 'persist.sys.window_animation_scale': '0',
    'persist.sys.transition_animation_scale': '0', 'persist.sys.animator_duration_scale': '0',
    'qemu.hw.mainkeys': '1', 'ro.lockscreen.disable.default': 'true',
    'ro.build.display.id': 'Nexus OS 1.0', 'ro.product.brand': 'Nexus',
    'ro.product.model': 'Nexus Player',
    'ro.custom.version': 'Nexus OS 1.0 · Based on Android 11 (API 30) · Open-source licenses',
}
CRYPTO_PROPERTIES = {'ro.crypto.state': 'unencrypted', 'ro.crypto.type': 'none'}
SERVICE = re.compile(rb'(?m)^service[ \t]+(\S+)[ \t]+([^\s#]+)[^\r\n]*(?:\r?\n|$)')
ROOTS = ('/system/etc/init', '/system/etc/init/hw', '/etc/init', '/etc/init/hw',
         '/system_ext/etc/init', '/product/etc/init', '/vendor/etc/init', '/vendor/etc/init/hw')


def already_suppressed(data):
    matches = [m for m in SERVICE.finditer(data) if m.group(1) == b'bootanim' or m.group(2) == b'/system/bin/bootanimation']
    return (len(matches) == 1 and matches[0].group(1) == b'nexus-suppressed-bootanim' and
            matches[0].group(2) == b'/system/bin/bootanimation')


def disable(data):
    matches = [m for m in SERVICE.finditer(data) if m.group(1) == b'bootanim' or m.group(2) == b'/system/bin/bootanimation']
    if len(matches) != 1 or matches[0].group(1) != b'bootanim' or matches[0].group(2) != b'/system/bin/bootanimation':
        raise ValueError('expected exactly one standard bootanim service')
    m = matches[0]
    header = m.group(0).replace(b'service bootanim ', b'service nexus-suppressed-bootanim ', 1)
    if header == m.group(0): raise ValueError('unexpected bootanim service formatting')
    tail = data[m.end():]
    end = re.search(rb'(?m)^(?:service|on|import)\s', tail)
    block_end = end.start() if end else len(tail)
    block = tail[:block_end]
    if not re.search(rb'(?m)^[ \t]+disabled[ \t]*$', block):
        header += b'    disabled\n'
    result = data[:m.start()] + header + block + tail[block_end:]
    if any(item.group(1) == b'bootanim' for item in SERVICE.finditer(result)):
        raise ValueError('bootanim service remains registered')
    return result


def files(image):
    candidates = {'/init.rc', '/system/init.rc', '/vendor/init.rc'}
    for directory in ROOTS:
        if ext4._kind(image, directory) != 'directory': continue
        listing = ext4._run_debugfs(image, 'ls -p ' + directory)
        for line in listing.splitlines():
            entry = vendor.parse_ls_p(line)
            if entry and entry[1].endswith('.rc') and '/' not in entry[1]:
                candidates.add(directory + '/' + entry[1])
    out = []
    for path in sorted(candidates):
        kind = ext4._kind(image, path)
        if kind == 'absent': continue
        resolved = vendor.resolve(image, path, (path,))
        if not resolved:
            raise ValueError('cannot inspect init path: ' + path)
        if resolved[0] not in out: out.append(resolved[0])
    return out


def read(image, path):
    with tempfile.TemporaryDirectory(prefix='init-audit-') as td:
        output = Path(td) / 'rc'
        ext4._run_debugfs(image, f'dump {path} {output}')
        if not output.is_file(): raise ValueError('cannot read init file: ' + path)
        return output.read_bytes()


def stage(system, vendor_image, fresh_unencrypted_diagnostic=False):
    images = (system, vendor_image)
    service_paths = []
    all_paths = []
    unique_inodes = {}
    inspected = 0
    for image in images:
        for path in files(image):
            all_paths.append((image, path))
            inspected += 1
            data = read(image, path)
            for m in SERVICE.finditer(data):
                if m.group(1) == b'bootanim' or m.group(2) == b'/system/bin/bootanimation':
                    stat = ext4._run_debugfs(image, 'stat ' + path)
                    inode = re.search(r'Inode:\s*(\d+)', stat)
                    if not inode: raise ValueError('cannot identify init inode: ' + path)
                    unique_inodes.setdefault((str(image), inode.group(1)), (image, path))
                    service_paths.append((image, path))
    if len(unique_inodes) != 1:
        raise ValueError('expected one bootanimation service inode; found ' + str(service_paths))
    image, path = next(iter(unique_inodes.values()))
    original = read(image, path)
    if already_suppressed(original):
        # The extracted lineage partitions already carry this suppression from
        # an earlier staging pass; re-renaming is impossible, so record and
        # keep the file unchanged. Anything other than the standard or the
        # known-suppressed form still fails closed above.
        service_change = 'already suppressed; ' + path + ' retains nexus-suppressed-bootanim unchanged'
    else:
        service_change = handover.replace(image, path, disable)
    # Inode equality may also be a hard link, not a directory alias. Recheck
    # every original path so a second live bootanim declaration cannot survive.
    for check_image, check_path in all_paths:
        if any(m.group(1) == b'bootanim' for m in SERVICE.finditer(read(check_image, check_path))):
            raise ValueError('bootanim service survived readback at ' + check_path)
    properties = []
    for image, candidates in ((system, ('/system/build.prop', '/build.prop')),
                              (vendor_image, ('/vendor/build.prop', '/build.prop'))):
        found = vendor.resolve(image, candidates[0], candidates)
        if not found: raise ValueError('property file missing')
        values = {**PROPERTIES, **(CRYPTO_PROPERTIES if fresh_unencrypted_diagnostic else {})}
        properties.append(handover.replace(image, found[0], lambda data: handover.rewrite_properties(data, values)))
    return {'init_files_inspected': inspected, 'service_paths_found': len(service_paths),
            'service_definitions_found': len(unique_inodes), 'fresh_unencrypted_diagnostic': fresh_unencrypted_diagnostic,
            'suppressed_service': service_change, 'properties': properties,
            'scope': 'static listed init paths and offline property readback; bootanimation execution and dynamic init imports unverified'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--system', required=True, type=Path)
    p.add_argument('--vendor', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--fresh-unencrypted-diagnostic', action='store_true')
    a = p.parse_args()
    a.output.write_text(json.dumps(stage(a.system, a.vendor, a.fresh_unencrypted_diagnostic), indent=2, ensure_ascii=False) + '\n')

if __name__ == '__main__':
    try: main()
    except Exception as error:
        detail = (type(error).__name__ + ': ' + str(error)).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
        print('::error::BOOTANIMATION_STAGE_FAILED=' + detail[:3000], flush=True)
        raise
