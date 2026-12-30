"""Stop init from starting drmserver (service 'drm') in the Android guest.

drmserver is the Widevine/mediadrm daemon. The launcher and SurfaceFlinger
present through the DRM device directly and never call it, but in the boots
of this session it held 56-64% of the 4 vCPUs (NEXUS_PS samples), which
starved system_server until the Watchdog killed it.

The same fail-closed pattern as stage_no_bootanimation: exactly one standard
'drm' service definition must exist; it is renamed and marked disabled, and
the readback must show no live 'drm' service left. Static init inspection
does not cover APEX or dynamically imported init files.
"""
import argparse
import json
import re
from pathlib import Path

import patch_services_jar as ext4
import stage_reference_drm_handover as handover
import stage_no_bootanimation as nb

SERVICE_NAME = b'drm'
BINARY = b'/system/bin/drmserver'
SUPPRESSED = b'nexus-suppressed-drm'


def _matches(data):
    return [m for m in nb.SERVICE.finditer(data)
            if m.group(1) == SERVICE_NAME or m.group(2) == BINARY]


def already_suppressed(data):
    matches = _matches(data)
    return (len(matches) == 1 and matches[0].group(1) == SUPPRESSED and
            matches[0].group(2) == BINARY)


def disable(data):
    matches = _matches(data)
    if len(matches) != 1 or matches[0].group(1) != SERVICE_NAME or matches[0].group(2) != BINARY:
        raise ValueError('expected exactly one standard drm service')
    m = matches[0]
    header = m.group(0).replace(b'service drm ', b'service nexus-suppressed-drm ', 1)
    if header == m.group(0): raise ValueError('unexpected drm service formatting')
    tail = data[m.end():]
    end = re.search(rb'(?m)^(?:service|on|import)\s', tail)
    block_end = end.start() if end else len(tail)
    block = tail[:block_end]
    if not re.search(rb'(?m)^[ \t]+disabled[ \t]*$', block):
        header += b'    disabled\n'
    result = data[:m.start()] + header + block + tail[block_end:]
    if any(item.group(1) == SERVICE_NAME for item in nb.SERVICE.finditer(result)):
        raise ValueError('drm service remains registered')
    return result


def stage(system, vendor_image):
    service_paths, unique_inodes, all_paths = [], {}, []
    inspected = 0
    for image in (system, vendor_image):
        for path in nb.files(image):
            all_paths.append((image, path))
            inspected += 1
            data = nb.read(image, path)
            for m in nb.SERVICE.finditer(data):
                if m.group(1) == SERVICE_NAME or m.group(2) == BINARY:
                    stat = ext4._run_debugfs(image, 'stat ' + path)
                    inode = re.search(r'Inode:\s*(\d+)', stat)
                    if not inode: raise ValueError('cannot identify init inode: ' + path)
                    unique_inodes.setdefault((str(image), inode.group(1)), (image, path))
                    service_paths.append((image, path))
    if len(unique_inodes) != 1:
        raise ValueError('expected one drm service inode; found ' + str(service_paths))
    image, path = next(iter(unique_inodes.values()))
    original = nb.read(image, path)
    if already_suppressed(original):
        change = 'already suppressed; ' + path
    else:
        change = handover.replace(image, path, disable)
    for check_image, check_path in all_paths:
        if any(m.group(1) == SERVICE_NAME for m in nb.SERVICE.finditer(nb.read(check_image, check_path))):
            raise ValueError('drm service survived readback at ' + check_path)
    return {'init_files_inspected': inspected, 'service_paths_found': len(service_paths),
            'suppressed_service': change,
            'scope': 'static listed init paths; drmserver not started by the launcher path (unverified dynamically)'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--system', required=True, type=Path)
    p.add_argument('--vendor', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    a = p.parse_args()
    a.output.write_text(json.dumps(stage(a.system, a.vendor), indent=2, ensure_ascii=False) + '\n')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        detail = (type(error).__name__ + ': ' + str(error)).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
        print('::error::DRMSERVER_STAGE_FAILED=' + detail[:3000], flush=True)
        raise
