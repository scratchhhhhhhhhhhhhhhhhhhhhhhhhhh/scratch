"""Stage requested animation and lockscreen properties in diagnostic images.

Property readback is not proof Android consumes the properties or disables
Keyguard. Android's SettingsProvider animation scales are seeded separately.
"""
import argparse
import json
from pathlib import Path
import stage_drm_vendor as vendor
import stage_reference_drm_handover as handover

REQUESTED = {
    'persist.sys.animation_scale': '0',
    'persist.sys.window_animation_scale': '0',
    'persist.sys.transition_animation_scale': '0',
    'persist.sys.animator_duration_scale': '0',
    'ro.lockscreen.disable.default': 'true',
    'lockscreen.disabled': '1',
    'qemu.hw.mainkeys': '1',
}


def stage(system, vendor_image):
    result = []
    for image, candidates in ((system, ('/system/build.prop', '/build.prop')),
                              (vendor_image, ('/vendor/build.prop', '/build.prop'))):
        path = vendor.resolve(image, candidates[0], candidates)
        if not path: raise ValueError('missing property file: ' + str(image))
        change = handover.replace(image, path[0], lambda data: handover.rewrite_properties(data, REQUESTED))
        change['requested_values'] = REQUESTED
        result.append(change)
    return {'partitions': result, 'scope': 'offline property readback only; runtime consumption and keyguard state unverified'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--system', required=True, type=Path)
    p.add_argument('--vendor', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    a = p.parse_args()
    a.output.write_text(json.dumps(stage(a.system, a.vendor), indent=2) + '\n')

if __name__ == '__main__':
    try: main()
    except Exception as error:
        detail = (type(error).__name__ + ': ' + str(error)).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
        print('::error::REFERENCE_ANIMATION_FAILED=' + detail[:3000], flush=True)
        raise
