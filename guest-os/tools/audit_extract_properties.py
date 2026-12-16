"""Audit explicitly requested extract compiler settings in staged images."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import shutil
import tempfile
import stage_drm_vendor as vendor

EXPECTED = {key: 'extract' for key in (
    'pm.dexopt.boot', 'pm.dexopt.first-boot', 'pm.dexopt.install', 'pm.dexopt.bg-dexopt',
    'pm.dexopt.ab-ota', 'pm.dexopt.core-app', 'pm.dexopt.inactive', 'pm.dexopt.shared',
    'pm.dexopt.cmdline', 'dalvik.vm.systemservercompilerfilter', 'dalvik.vm.dex2oat-filter',
    'dalvik.vm.image-dex2oat-filter')}
EXPECTED.update({'dalvik.vm.dex2oat-flags': '--compiler-filter=extract',
                 'dalvik.vm.dex2oat-minidebuginfo': 'false',
                 'dalvik.vm.dex2oat-cpu-set': '0,1',
                 'dalvik.vm.boot-dex2oat-cpu-set': '0,1',
                 'dalvik.vm.image-dex2oat-cpu-set': '0,1'})


def check(text, require_jit=False, require_bg_disabled=False):
    expected_values = dict(EXPECTED)
    if require_jit:
        expected_values['dalvik.vm.usejit'] = 'true'
    if require_bg_disabled:
        expected_values.update({'pm.dexopt.disable_bg_dexopt': 'true',
                                'pm.dexopt.downgrade_after_inactive_days': '0'})
    values = {}
    for line in text.splitlines():
        m = re.fullmatch(r'\s*([A-Za-z0-9_.-]+)=(.*?)\s*', line)
        if m and m.group(1) in expected_values:
            if m.group(1) in values:
                raise ValueError('duplicate property ' + m.group(1))
            values[m.group(1)] = m.group(2)
    errors = {key: values.get(key) for key, expected in expected_values.items() if values.get(key) != expected}
    if errors:
        raise ValueError('wrong or missing compiler properties: ' + repr(errors))
    return values


def audit(image, candidates, require_jit=False, require_bg_disabled=False):
    resolved = vendor.resolve(image, candidates[0], candidates)
    if not resolved:
        raise ValueError('property file not found in ' + str(image))
    path = resolved[0]
    with tempfile.TemporaryDirectory(prefix='extract-properties-') as td:
        output = Path(td) / 'build.prop'
        proc = subprocess.run([shutil.which('debugfs') or '/usr/sbin/debugfs', '-R', f'dump {path} {output}', str(image)],
                              capture_output=True, text=True, timeout=120)
        if proc.returncode or not output.is_file():
            raise ValueError('cannot read staged properties: ' + (proc.stdout + proc.stderr))
        return {'file': path, 'values': check(output.read_text(), require_jit=require_jit, require_bg_disabled=require_bg_disabled),
                'scope': 'offline file values only; runtime effective values not established'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--system', required=True, type=Path)
    p.add_argument('--vendor', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--require-jit', action='store_true', help='also require a single explicit true JIT property')
    p.add_argument('--require-bg-disabled', action='store_true', help='audit opt-in background dexopt diagnostic properties')
    args = p.parse_args()
    result = {'system': audit(args.system, ('/system/build.prop', '/build.prop'), args.require_jit, args.require_bg_disabled),
              'vendor': audit(args.vendor, ('/vendor/build.prop', '/build.prop'), args.require_jit, args.require_bg_disabled)}
    args.output.write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        detail = (type(error).__name__ + ': ' + str(error)).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
        print('::error::EXTRACT_PROPERTIES_AUDIT_FAILED=' + detail[:3000], flush=True)
        raise
