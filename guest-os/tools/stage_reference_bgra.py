"""Request BGRA buffers on a pinned disposable system; no color proof implied."""
import argparse
import json
from pathlib import Path
import stage_drm_vendor as vendor
import stage_reference_drm_handover as handover
import stage_sf_bgra_client as bgra


def stage(image, output):
    paths = ('/system/build.prop', '/build.prop')
    resolved = vendor.resolve(image, paths[0], paths)
    if not resolved: raise ValueError('system property file missing')
    entry = {'ro.surface_flinger.default_composition_pixel_format': '5'}
    prop = handover.replace(image, resolved[0], lambda data: handover.rewrite_properties(data, entry))
    bgra.stage(image, output)
    report = json.loads(Path(output).read_text())
    report['property_change'] = prop
    Path(output).write_text(json.dumps(report, indent=2) + '\n')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--image', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    stage(a.image, a.output)

if __name__ == '__main__':
    try: main()
    except Exception as error:
        detail = (type(error).__name__ + ': ' + str(error)).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
        print('::error::REFERENCE_BGRA_FAILED=' + detail[:3000], flush=True)
        raise
