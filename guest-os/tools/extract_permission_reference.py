"""Extract hash-pinned reference partitions for disposable permission replay."""
import argparse
import json
from pathlib import Path
import audit_permission_replay as replay

EXPECTED = {'system': 'da6eb1a79f6e3d89a0773d525c563d845208d8545407bd80c59d0f3206b98ce7',
            'vendor': '0f21929851d3848262ef519d590737004b56c0747b9cc874c08f8feb4b323823'}


def extract(zlag, layout, system_out, vendor_out):
    doc = json.loads(Path(layout).read_text())
    actual = {p['name']: p['source_sha256'] for p in doc['partitions']}
    if any(actual.get(name) != digest for name, digest in EXPECTED.items()):
        raise ValueError('reference disk manifest does not match pinned diagnostic partitions')
    for name, output in (('system', system_out), ('vendor', vendor_out)):
        actual_sha = replay.extract_partition(zlag, layout, Path(output), name)
        if actual_sha != EXPECTED[name]:
            raise ValueError('reference ' + name + ' partition hash mismatch')
    return {'reference_disk_run': '49545320113', 'reference_boot_run': '49546448053',
            'system_sha256': EXPECTED['system'], 'vendor_sha256': EXPECTED['vendor'],
            'scope': 'exact offline partition bytes; not runtime, security or boot certification'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--zlag', type=Path, required=True)
    p.add_argument('--layout', type=Path, required=True)
    p.add_argument('--system-out', type=Path, required=True)
    p.add_argument('--vendor-out', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    args.output.write_text(json.dumps(extract(args.zlag, args.layout, args.system_out, args.vendor_out), indent=2) + '\n')


if __name__ == '__main__':
    try: main()
    except Exception as error:
        detail = (type(error).__name__ + ': ' + str(error)).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
        print('::error::PERMISSION_REFERENCE_EXTRACTION_FAILED=' + detail[:3000], flush=True)
        raise
