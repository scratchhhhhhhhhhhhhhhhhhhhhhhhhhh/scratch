"""Apply a narrowly scoped, non-certifying DRM handover to pinned partitions.

The reference hashes are checked before this tool runs. This changes only
property files and the allocator/composer preload configuration. Runtime DRM
master ownership, connector binding, pixel format and presentation remain gates.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile

import patch_services_jar as ext4
import stage_drm_vendor as vendor
import stage_sf_guard

DISPLAY = {'ro.hardware.hwcomposer': 'drm', 'ro.hardware.gralloc': 'gbm',
           'debug.sf.enable_hwc_vds': '0', 'debug.sf.hw': '1', 'ro.sf.lcd_density': '160',
           'dalvik.vm.usejit': 'true', 'ro.sensor.orientation': '0',
           'config.override_forced_orient': 'true',
           'pm.dexopt.downgrade_after_inactive_days': '0',
           'pm.dexopt.disable_bg_dexopt': 'true'}


def rewrite_properties(data, expected=DISPLAY):
    text = data.decode('utf-8')
    lines = text.splitlines()
    seen = set()
    output = []
    for line in lines:
        match = re.fullmatch(r'\s*([\w.-]+)\s*=.*', line)
        if match and match.group(1) in expected:
            key = match.group(1)
            if key in seen:
                raise ValueError('duplicate display property: ' + key)
            seen.add(key)
            output.append(key + '=' + expected[key])
        else:
            output.append(line)
    output.extend(key + '=' + value for key, value in expected.items() if key not in seen)
    return ('\n'.join(output) + '\n').encode()


def replace(image, guest, transform):
    if ext4._kind(image, guest) != 'regular':
        raise ValueError('expected regular file: ' + guest)
    with tempfile.TemporaryDirectory(prefix='drm-handover-') as td:
        d = Path(td); old, label, new, read, label_check = (d / n for n in ('old','label','new','read','label-check'))
        stat = ext4._run_debugfs(image, 'stat ' + guest)
        def field(pattern):
            m = re.search(pattern, stat)
            if not m: raise ValueError('cannot inspect inode metadata: ' + guest)
            return m.group(1)
        mode = field(r'Mode:\s*([0-7]+)\b'); uid = field(r'User:\s*(\d+)\b'); gid = field(r'Group:\s*(\d+)\b')
        attrs = ext4._run_debugfs(image, 'ea_list ' + guest)
        names = re.findall(r'^\s+([\w.]+)\s+\(\d+\)', attrs, re.M)
        if names not in ([], ['security.selinux']):
            raise ValueError('unexpected xattrs on ' + guest + ': ' + repr(names))
        ext4._run_debugfs(image, f'dump {guest} {old}')
        if names:
            ext4._run_debugfs(image, f'ea_get -f {label} {guest} security.selinux')
        if not old.is_file() or (names and (not label.is_file() or not label.read_bytes())):
            raise ValueError('cannot read original file or label: ' + guest)
        before = old.read_bytes(); after = transform(before); new.write_bytes(after)
        commands = [f'rm {guest}', f'write {new} {guest}', f'set_inode_field {guest} mode 0100{mode[-3:]}',
                    f'set_inode_field {guest} uid {uid}', f'set_inode_field {guest} gid {gid}']
        if names: commands.append(f'ea_set -f {label} {guest} security.selinux')
        for cmd in commands:
            ext4._run_debugfs(image, cmd, True)
        ext4._run_debugfs(image, f'dump {guest} {read}')
        if names: ext4._run_debugfs(image, f'ea_get -f {label_check} {guest} security.selinux')
        check_attrs = ext4._run_debugfs(image, 'ea_list ' + guest)
        check_names = re.findall(r'^\s+([\w.]+)\s+\(\d+\)', check_attrs, re.M)
        check = ext4._run_debugfs(image, 'stat ' + guest)
        if (ext4._kind(image, guest) != 'regular' or not read.is_file() or read.read_bytes() != after or check_names != names or
                (names and (not label_check.is_file() or label_check.read_bytes() != label.read_bytes())) or
                not re.search(r'Mode:\s*0?' + mode.lstrip('0') + r'\b', check) or
                not re.search(r'User:\s*' + uid + r'\b', check) or
                not re.search(r'Group:\s*' + gid + r'\b', check)):
            raise ValueError('readback failed: ' + guest)
        return {'path': guest, 'before_sha256': hashlib.sha256(before).hexdigest(),
                'after_sha256': hashlib.sha256(after).hexdigest(), 'mode': mode, 'uid': uid, 'gid': gid}


def install_guard(image, guard):
    target = '/lib64/libnexus_gralloc_guard.so'
    if ext4._kind(image, target) != 'absent': raise ValueError('vendor guard already exists')
    with tempfile.TemporaryDirectory(prefix='vendor-guard-') as td:
        d = Path(td); label, check, checklabel = (d / n for n in ('label','check','checklabel'))
        ext4._run_debugfs(image, f'ea_get -f {label} /lib64/hw/hwcomposer.drm.so security.selinux')
        if not label.is_file() or not label.read_bytes(): raise ValueError('missing HAL label')
        for cmd in (f'write {guard.resolve()} {target}', f'set_inode_field {target} mode 0100644',
                    f'ea_set -f {label} {target} security.selinux'):
            ext4._run_debugfs(image, cmd, True)
        ext4._run_debugfs(image, f'dump {target} {check}')
        ext4._run_debugfs(image, f'ea_get -f {checklabel} {target} security.selinux')
        if not check.is_file() or check.read_bytes() != guard.read_bytes() or not checklabel.is_file() or checklabel.read_bytes() != label.read_bytes():
            raise ValueError('vendor guard readback mismatch')
    return {'path': target, 'sha256': hashlib.sha256(guard.read_bytes()).hexdigest()}


def stage(system, vendor_image, guard, expected, sf_manifest):
    if not guard.is_file() or guard.is_symlink() or hashlib.sha256(guard.read_bytes()).hexdigest() != expected:
        raise ValueError('guard hash mismatch')
    properties = []
    for image, paths in ((system, ('/system/build.prop', '/build.prop')),
                         (vendor_image, ('/vendor/build.prop', '/build.prop'))):
        resolved = vendor.resolve(image, paths[0], paths)
        if not resolved: raise ValueError('display properties file missing')
        properties.append(replace(image, resolved[0], rewrite_properties))
    stage_sf_guard.stage(system, guard, expected, sf_manifest)
    changes = [replace(vendor_image, '/etc/init/android.hardware.graphics.composer@2.1-service.rc', vendor.inject_composer_trace),
               replace(vendor_image, '/etc/init/android.hardware.graphics.allocator@2.0-service.rc', vendor.inject_allocator_guard),
               install_guard(vendor_image, guard)]
    return {'properties': properties, 'vendor_changes': changes,
            'scope': 'offline diagnostic handover; actual master ownership, format and presentation unverified'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('system', 'vendor', 'guard', 'guard-sha256', 'sf-manifest', 'output'):
        p.add_argument('--' + name, required=True)
    a = p.parse_args()
    result = stage(Path(a.system), Path(a.vendor), Path(a.guard), a.guard_sha256, a.sf_manifest)
    Path(a.output).write_text(json.dumps(result, indent=2) + '\n')

if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        detail = (type(error).__name__ + ': ' + str(error)).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
        print('::error::REFERENCE_DRM_HANDOVER_FAILED=' + detail[:3000], flush=True)
        raise
