"""Give a 64-bit-only Android image the zygote service init will look for.

Some x86_64 VM images ship only `init.zygote64_32.rc`, which defines
`zygote_secondary` but no plain `zygote` service. Once the runtime ABI list is
reduced to x86_64, init derives `ro.zygote=zygote64` and imports
`init.zygote64.rc` -- a file the image does not have -- so the `zygote-start`
action finds no service and `system_server` is never started.

This tool does not invent a service definition. It reads the image's own dual
runtime file, removes the `zygote_secondary` service and its socket, and
installs the remainder as `init.zygote64.rc` with the same owner, mode and
SELinux label the platform uses for init scripts. Every fact in the written file
therefore comes from the image. It still proves nothing about runtime behaviour.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile
import xml.etree.ElementTree as ET

DEBUGFS = shutil.which('debugfs') or '/usr/sbin/debugfs'
# The service rewriter is shared with the vendor staging step so both images
# follow one rule about which container services may not start.
_SIBLING = Path(__file__).resolve().parent / 'stage_drm_vendor.py'
_spec = importlib.util.spec_from_file_location('stage_drm_vendor_shared', _SIBLING)
_shared = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_shared)
disable_waydroid_services = _shared.disable_waydroid_services
# Layers 2 and 3 of the debloat share one definition between the two images.
_DEBLOAT = Path(__file__).resolve().parent / 'debloat.py'
_dspec = importlib.util.spec_from_file_location('nexus_debloat_shared', _DEBLOAT)
_debloat = importlib.util.module_from_spec(_dspec)
_dspec.loader.exec_module(_debloat)
# The Android system server boots from services.jar; the two self-deadlock
# methods are patched in place on this disposable image.
_PATCH = Path(__file__).resolve().parent / 'patch_services_jar.py'
_pspec = importlib.util.spec_from_file_location('nexus_services_patch', _PATCH)
_services_patch = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(_services_patch)

# The source file init imports when ro.zygote is zygote64_32, in probe order.
SOURCES = ('/system/etc/init/hw/init.zygote64_32.rc', '/etc/init/hw/init.zygote64_32.rc')
# The file init imports when ro.zygote is zygote64.
TARGETS = {'/system/etc/init/hw/init.zygote64_32.rc': '/system/etc/init/hw/init.zygote64.rc',
           '/etc/init/hw/init.zygote64_32.rc': '/etc/init/hw/init.zygote64.rc'}

ZYGOTE32_ONLY = re.compile(rb'^[ \t]*service\s+zygote_secondary\b[^\n]*\n(?:[ \t]+[^\n]*\n)*', re.M)
ZYGOTE32_SOCKET = re.compile(rb'^[ \t]*socket\s+zygote_secondary\b[^\n]*\n', re.M)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def split_zygote64_rc(data):
    """Return the 64-bit-only form of an init.zygote64_32.rc.

    Only the `zygote_secondary` service block and its socket line are removed.
    The result must still define `zygote` on app_process64, must not mention the
    32-bit runtime, and must not leave one of the 64-bit service's arguments on
    a line of its own -- init would silently fold it into the next command.
    """
    if re.search(rb'^[ \t]*service\s+zygote64\b', data, re.M):
        raise ValueError('source already defines a zygote64 service')
    body = ZYGOTE32_SOCKET.sub(b'', ZYGOTE32_ONLY.sub(b'', data))
    if b'app_process64' not in body:
        raise ValueError('source does not define zygote on app_process64')
    if re.search(rb'^[ \t]*service\s+zygote\b', body, re.M) is None:
        raise ValueError('64-bit-only rewrite lost the zygote service')
    if b'app_process32' in body or b'zygote_secondary' in body:
        raise ValueError('64-bit-only rewrite still references the 32-bit runtime')
    previous = b''
    for line in body.splitlines():
        if line.strip().startswith(b'-') and not previous.rstrip().endswith(b'\\'):
            raise ValueError('zygote service argument without a line continuation: ' +
                             line.decode('utf-8', 'replace'))
        previous = line
    return body


# An Android property file is read as `key=value` lines; anything else is a
# comment. A key that is already present is replaced in place so the file keeps
# its original order and no duplicate definition is introduced.
# Keys use the platform's own property grammar: letters, digits, '.', '_' and
# '-' (for example pm.dexopt.first-boot and dalvik.vm.dex2oat-filter).
_PROPERTY_LINE = re.compile(r'^([A-Za-z0-9_.-]+)=(.*)$')


def write_properties(image, settings):
    """Apply `key=value` settings to the image's own property file.

    The target is whichever of the platform's property paths the image really
    has, resolved through one in-image symlink, in the order init reads them;
    `/build.prop` on these images is the compatibility symlink. Returns the list
    of applied settings so the manifest can record them, and refuses a setting
    whose value did not survive a readback.
    """
    wanted = {}
    for item in settings:
        if '=' not in item:
            raise ValueError('property must be key=value: ' + item)
        key, value = item.split('=', 1)
        if not key or _PROPERTY_LINE.match(key + '=x') is None:
            raise ValueError('invalid property key: ' + key)
        if value != value.strip() or '\n' in value:
            raise ValueError('invalid property value: ' + value)
        if key in _shared.REMOVED_CONFIG_PROPERTIES:
            raise ValueError('removed diagnostic property requested: ' + key)
        wanted[key] = value

    def run(command, write=False):
        proc = subprocess.run([DEBUGFS, *(['-w'] if write else []), '-R', command,
                               str(image)], capture_output=True, text=True,
                              timeout=300, stdin=subprocess.DEVNULL)
        if write and proc.returncode != 0:
            raise ValueError(f'debugfs failed for {command!r}: ' +
                             (proc.stdout + proc.stderr).strip())
        text = proc.stdout
        if any(token in text.lower() for token in
               ('filesystem full', 'not enough space', 'allocation failed')):
            raise ValueError(f'debugfs failed for {command!r}: ' + text.strip())
        return text

    def kind_path(path):
        text = run('stat ' + path)
        if 'Inode:' not in text:
            return 'absent'
        match = re.search(r'Type:\s*(\w+)', text)
        return match.group(1) if match else 'other'

    target = None
    for candidate in ('/build.prop', '/system/build.prop', '/vendor/build.prop'):
        found = kind_path(candidate)
        if found == 'regular':
            target = candidate
            break
        if found == 'symlink':
            match = re.search(r'Fast link dest:\s*"([^"]+)"', run('stat ' + candidate))
            dest = match.group(1) if match else ''
            if not dest.startswith('/'):
                dest = str(Path(candidate).parent / dest)
            if kind_path(dest) == 'regular':
                target = dest
                break
    if target is None:
        raise ValueError('no property file at /build.prop, /system/build.prop or /vendor/build.prop')

    with tempfile.TemporaryDirectory() as scratch:
        scratch = Path(scratch)
        original = scratch / 'original.prop'
        run(f'dump {target} {original}')
        if not original.is_file() or not original.read_bytes():
            raise ValueError('cannot read property file: ' + target)
        lines = _shared.strip_disabled_properties(original.read_text(encoding='utf-8').splitlines())
        seen = set()
        result = []
        for line in lines:
            match = _PROPERTY_LINE.match(line.strip())
            if match and match.group(1) in wanted:
                key = match.group(1)
                if key in seen:
                    raise ValueError('duplicate property in image: ' + key)
                seen.add(key)
                result.append(f'{key}={wanted[key]}')
            else:
                result.append(line)
        for key, value in wanted.items():
            if key not in seen:
                result.append(f'{key}={value}')
        payload = ('\n'.join(result) + '\n').encode('utf-8')
        staged = scratch / 'updated.prop'
        staged.write_bytes(payload)
        run(f'rm {target}', True)
        run(f'write {staged} {target}', True)
        check = scratch / 'readback.prop'
        run(f'dump {target} {check}')
        if check.read_bytes() != payload:
            raise ValueError('property readback differs: ' + target)

    applied = []
    for key, value in wanted.items():
        applied.append(f'{key}={value}')
    return applied


def audit_networkstack(image, run, kind, scratch):
    """Inventory the APK and applicable privapp XML, without claiming runtime grants."""
    apk = next((p for p in ('/system/priv-app/NetworkStack/NetworkStack.apk',
                            '/priv-app/NetworkStack/NetworkStack.apk')
                if kind(p) == 'regular'), None)
    report = {'apk': None, 'permission_xml': [], 'requested_xml_present': False,
              'scope': 'offline inventory only; process health and permission grants unverified'}
    if apk:
        target = scratch / 'audit-networkstack.apk'
        run(f'dump {apk} {target}')
        if not target.is_file() or not target.stat().st_size:
            raise ValueError('cannot read NetworkStack APK: ' + apk)
        with zipfile.ZipFile(target) as archive:
            if 'AndroidManifest.xml' not in archive.namelist():
                raise ValueError('NetworkStack APK has no root AndroidManifest.xml')
            bad = archive.testzip()
            if bad:
                raise ValueError('NetworkStack APK CRC mismatch: ' + bad)
        report['apk'] = {'path': apk, 'sha256': sha(target), 'bytes': target.stat().st_size}
    permission_dirs = ('/system/etc/permissions', '/etc/permissions',
                       '/system_ext/etc/permissions', '/product/etc/permissions')
    for directory in permission_dirs:
        for name in _debloat.list_dir(image, directory, run):
            if not name.startswith('privapp-permissions') or not name.endswith('.xml'):
                continue
            path = directory + '/' + name
            if kind(path) != 'regular':
                continue
            target = scratch / 'audit-networkstack-permissions.xml'
            target.unlink(missing_ok=True)
            run(f'dump {path} {target}')
            if not target.is_file() or target.stat().st_size > 2 * 1024 * 1024:
                raise ValueError('unreadable/oversized privapp XML: ' + path)
            if path == '/system/etc/permissions/privapp-permissions-networkstack.xml':
                report['requested_xml_present'] = True
            try:
                root = ET.fromstring(target.read_bytes())
            except ET.ParseError as error:
                raise ValueError('invalid privapp XML: ' + path) from error
            names = sorted({item.get('name') for group in root.iter('privapp-permissions')
                            if group.get('package') == 'com.android.networkstack'
                            for item in group if item.tag == 'permission' and item.get('name')})
            if names:
                report['permission_xml'].append({'path': path, 'sha256': sha(target),
                                                 'permissions': names})
    return report



def compiler_filter_properties(properties, diagnostic_extract_filter=False,
                               diagnostic_speed_profile_filter=False):
    """Keep the normal verify safeguard; experiments require explicit opt-in."""
    if diagnostic_extract_filter and diagnostic_speed_profile_filter:
        raise ValueError('compiler filter experiments are mutually exclusive')
    desired = ('speed-profile' if diagnostic_speed_profile_filter else
               'extract' if diagnostic_extract_filter else 'verify')
    setting = 'dalvik.vm.systemservercompilerfilter=' + desired
    if any(item.startswith('dalvik.vm.systemservercompilerfilter=') and item != setting
           for item in properties):
        raise ValueError('systemserver compiler filter must be ' + desired)
    if setting not in properties:
        properties.append(setting)
    return properties


def stage(source, output, manifest, source_hash, set_properties=None, dexdump=None,
          diagnostic_wallpaper_bypass=False, require_networkstack=False,
          diagnostic_watchdog_timeout=False, diagnostic_network_disconnect=False,
          diagnostic_extract_filter=False, diagnostic_smali_dir=None,
          diagnostic_speed_profile_filter=False):
    """Add the derived init.zygote64.rc to a copy of the system image.

    `set_properties` are `key=value` strings written into the image's own
    property file. Two settings that system_server reads -- the codec gate and
    the emulator navigation-bar override -- live on the system partition, and
    the vendor staging step only writes the vendor file, so they are applied
    here instead of being assumed global. The two services.jar methods that
    trigger the framework's in-process self-deadlock are also rewritten here.
    """
    source, output, manifest = Path(source), Path(output), Path(manifest)
    if source.is_symlink() or not source.is_file():
        raise ValueError('source must be a regular image file, not a symlink')
    if len({source.resolve(), output.resolve(), manifest.resolve()}) != 3:
        raise ValueError('inputs and outputs must be distinct')
    if sha(source) != source_hash:
        raise ValueError('source fingerprint mismatch')

    def on(image):
        """Return debug/kind helpers bound to one image."""
        def run(command, write=False):
            proc = subprocess.run([DEBUGFS, *(['-w'] if write else []), '-R', command,
                                   str(image)], capture_output=True, text=True,
                                  timeout=300, stdin=subprocess.DEVNULL)
            if write and proc.returncode != 0:
                raise ValueError(f'debugfs failed for {command!r}: ' +
                                 (proc.stdout + proc.stderr).strip())
            text = proc.stdout
            if any(token in text.lower() for token in
                   ('filesystem full', 'not enough space', 'allocation failed')):
                raise ValueError(f'debugfs failed for {command!r}: ' + text.strip())
            return text

        def kind(path):
            text = run('stat ' + path)
            if 'Inode:' not in text:
                return 'absent'
            match = re.search(r'Type:\s*(\w+)', text)
            return match.group(1) if match else 'other'

        return run, kind

    with source.open('rb') as src, output.open('xb') as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    with tempfile.TemporaryDirectory(prefix='nexus-zygote-') as directory:
        tmp = Path(directory)
        run, kind = on(output)
        source_rc = next((path for path in SOURCES if kind(path) == 'regular'), None)
        if source_rc is None:
            raise ValueError('image has no init.zygote64_32.rc to derive from')
        target = TARGETS[source_rc]
        if kind(target) != 'absent':
            raise ValueError('init.zygote64.rc already exists; nothing to derive')
        staged = tmp / 'source.rc'
        run(f'dump {source_rc} {staged}')
        if not staged.is_file() or not staged.read_bytes().strip():
            raise ValueError('cannot read ' + source_rc)
        payload = split_zygote64_rc(staged.read_bytes())
        # The label comes from the source script itself, so the new file lands
        # under the policy init already expects for that directory.
        label = tmp / 'label'
        run(f'ea_get -f {label} {source_rc} security.selinux')
        if not label.is_file() or not label.read_bytes():
            raise ValueError('missing SELinux label on ' + source_rc)
        payload_file = tmp / 'zygote64.rc'
        payload_file.write_bytes(payload)

        def install(guest):
            write, stat_kind = on(output)
            if stat_kind(guest) != 'absent':
                raise ValueError('refusing to overwrite: ' + guest)
            write(f'write {payload_file} {guest}', True)
            write(f'set_inode_field {guest} mode 0100644', True)
            write(f'ea_set -f {label} {guest} security.selinux', True)
            check = tmp / 'check'
            write(f'dump {guest} {check}')
            if check.read_bytes() != payload:
                raise ValueError('readback differs: ' + guest)
            got = tmp / 'got-label'
            write(f'ea_get -f {got} {guest} security.selinux')
            if got.read_bytes() != label.read_bytes():
                raise ValueError('SELinux label readback differs: ' + guest)
            if not re.search(r'Mode:\s*0?644\b', write('stat ' + guest)):
                raise ValueError('mode mismatch: ' + guest)

        disabled = []
        install(target)

        # Waydroid's container HALs are not all in init.waydroid.rc: the task HAL
        # has its own script under /system/etc/init and exits 1 immediately on
        # this image, so init restarts it without end and zygote/system_server
        # never get the vCPUs. Every init directory on this image is scanned and
        # each script that starts such a service has it marked `disabled`: the
        # definition is kept, only the start is suppressed.
        def list_scripts(directory):
            names = []
            for line in run('ls -p ' + directory).splitlines():
                if not line.endswith('/'):
                    continue
                fields = line.split('/')
                mode = next((f for f in fields if 5 <= len(f) <= 7
                             and set(f) <= set('01234567')), None)
                name = next((f for f in fields if f.endswith('.rc')), None)
                if mode is None or name is None:
                    continue
                found = {'10': 'regular', '12': 'symlink'}.get(mode.zfill(6)[:2])
                if found is None:
                    continue
                names.append((directory.rstrip('/') + '/' + name, found))
            return names

        def rewrite(script, rewritten):
            label_file = tmp / 'scan-label'
            if label_file.exists():
                label_file.unlink()
            run(f'ea_get -f {label_file} {script} security.selinux')
            if not label_file.is_file() or not label_file.read_bytes():
                raise ValueError('missing SELinux label on ' + script)
            payload = tmp / 'scan-payload'
            payload.write_bytes(rewritten)
            for command in (f'rm {script}', f'write {payload} {script}',
                            f'set_inode_field {script} mode 0100644',
                            f'ea_set -f {label_file} {script} security.selinux'):
                run(command, True)
            check = tmp / 'scan-check'
            if check.exists():
                check.unlink()
            run(f'dump {script} {check}')
            if check.read_bytes() != rewritten:
                raise ValueError('readback differs: ' + script)

        scanned = []
        for directory in ('/system/etc/init', '/vendor/etc/init', '/vendor/etc/init/hw'):
            if kind(directory) != 'directory':
                continue
            for listing_path, entry in list_scripts(directory):
                scanned.append(listing_path)
                script = listing_path
                if entry == 'symlink':
                    match = re.search(r'Fast link dest:\s*"([^"]+)"', run('stat ' + script))
                    if not match or kind(match.group(1)) != 'regular':
                        continue
                    script = match.group(1)
                staged_rc = tmp / 'scan.rc'
                if staged_rc.exists():
                    staged_rc.unlink()
                run(f'dump {script} {staged_rc}')
                if not staged_rc.is_file():
                    continue
                rewritten, names = disable_waydroid_services(staged_rc.read_bytes())
                if not names:
                    continue
                rewrite(script, rewritten)
                disabled.extend(names)

        # Layers 2 and 3: the system image is where the feature XMLs and nearly
        # all of the APKs live, so the debloat runs here as well as on vendor.
        # A removal is only reported once the path is really gone.
        def probe(command, write=False):
            return run(command, write)
        features, apps = _debloat.find_removals(output, probe)
        removed_features, removed_apps = [], []
        for path in features:
            if _debloat.remove_tree(output, path, probe):
                removed_features.append(path)
        for path in apps:
            if _debloat.remove_tree(output, path, probe):
                removed_apps.append(path)
        for path in removed_features + removed_apps:
            if kind(path) != 'absent':
                raise ValueError('removal did not take effect: ' + path)
        # The two in-process binder calls above block SystemServer on the
        # main thread. Patch them after the debloat so the manifest reports
        # one image that has been through every offline edit.
        app_inventory = _debloat.inventory_apps(output, probe)
        network_audit = audit_networkstack(output, run, kind, tmp)
        if require_networkstack and not network_audit['apk']:
            raise ValueError('NetworkStack APK is missing from system image')
        services_patched = _services_patch.install_on_image(
            output, tmp, wallpaper_fallback=diagnostic_wallpaper_bypass,
            watchdog_timeout=diagnostic_watchdog_timeout,
            network_disconnect=diagnostic_network_disconnect, smali_dir=diagnostic_smali_dir)
        jar_readback = tmp / 'services-readback.jar'
        services_patched['validation'] = _services_patch.validate_jar(
            jar_readback.read_bytes(), dexdump=dexdump)
        zipinfo = shutil.which('zipinfo')
        if zipinfo:
            listing = subprocess.run([zipinfo, '-l', str(jar_readback)],
                                     capture_output=True, text=True, timeout=300)
            if listing.returncode:
                raise ValueError('zipinfo cannot read services.jar: ' + listing.stderr)
            services_patched['zipinfo_listing'] = listing.stdout
        # Check both common mount layouts. Never silently delete directories.
        removed_oat = []
        for directory in ('/system/framework/oat/x86_64', '/framework/oat/x86_64'):
            for suffix in ('odex', 'vdex', 'art'):
                path = f'{directory}/services.{suffix}'
                existing = kind(path)
                if existing == 'absent':
                    continue
                if existing not in ('regular', 'symlink'):
                    raise ValueError('unexpected services preopt type: ' + path)
                run('rm ' + path, True)
                if kind(path) != 'absent':
                    raise ValueError('services preopt removal failed: ' + path)
                removed_oat.append(path)
        services_patched['removed_preopt'] = removed_oat
    properties = list(set_properties or [])
    compiler_filter_properties(properties, diagnostic_extract_filter, diagnostic_speed_profile_filter)
    for key, value in (('ro.crypto.state', 'unencrypted'), ('ro.crypto.type', 'none'),
                       ('vold.has_adoptable', '0'),
                       ('ro.tether.denied', 'true'),
                       ('net.tethering.noprovider', 'true'),
                       ('config.disable_tethering', 'true'),
                       ('tether_dun_required', '0')):
        if any(item.startswith(key + '=') and item != key + '=' + value for item in properties):
            raise ValueError('diagnostic image requires ' + key + '=' + value)
        if key + '=' + value not in properties:
            properties.append(key + '=' + value)
    applied_properties = write_properties(output, properties)
    result = {'schema': 1, 'source_sha256': source_hash, 'derived_sha256': sha(output),
              'set_properties': applied_properties, 'diagnostic_extract_filter': diagnostic_extract_filter,
              'diagnostic_speed_profile_filter': diagnostic_speed_profile_filter,
              'services_jar': services_patched,
              'removed_feature_xmls': removed_features, 'removed_apps': removed_apps,
              'app_inventory_after_debloat': app_inventory,
              'networkstack_audit': network_audit,
              'source_rc': source_rc, 'created': target,
              'created_sha256': hashlib.sha256(payload).hexdigest(),
              'mode': '0o644', 'disabled_services': disabled,
              'scanned_init_scripts': scanned,
              'scope': 'offline filesystem edit; runtime zygote/SystemServer behaviour '
                       'is not established by this file'}
    with manifest.open('x') as f:
        json.dump(result, f, indent=2)
        f.write('\n')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('source', 'output', 'manifest', 'source-sha256'):
        parser.add_argument('--' + flag, required=True)
    parser.add_argument('--set-property', action='append', default=[], metavar='KEY=VALUE',
                        help='write KEY=VALUE into the image property file (repeatable)')
    parser.add_argument('--dexdump', help='independent Android dexdump executable')
    parser.add_argument('--diagnostic-wallpaper-bypass', action='store_true',
                        help='experimental: skip early fallback wallpaper bind only')
    parser.add_argument('--diagnostic-watchdog-timeout', action='store_true',
                        help='experimental: set inlined and handler checker watchdog timeouts to 300 seconds')
    parser.add_argument('--diagnostic-smali-dir', help='Pinned smali tools for diagnostic HandlerChecker field rebuild')
    parser.add_argument('--diagnostic-network-disconnect', action='store_true',
                        help='experimental: suppress audited disconnect fatal; reconnect is not proven')
    parser.add_argument('--diagnostic-extract-filter', action='store_true',
                        help='Disposable experiment: allow system-server extract filter; not certification')
    parser.add_argument('--diagnostic-speed-profile-filter', action='store_true',
                        help='Disposable experiment: request system-server speed-profile; not certification')
    parser.add_argument('--require-networkstack', action='store_true',
                        help='fail if the NetworkStack APK is absent')
    args = parser.parse_args()
    try:
        result = stage(args.source, args.output, args.manifest, args.source_sha256,
                       args.set_property, args.dexdump, args.diagnostic_wallpaper_bypass,
                       args.require_networkstack, args.diagnostic_watchdog_timeout,
                       args.diagnostic_network_disconnect, args.diagnostic_extract_filter,
                       args.diagnostic_smali_dir, args.diagnostic_speed_profile_filter)
    except Exception as error:  # checks carry the failure; job logs may be unavailable
        print(f'::error::ZYGOTE_STAGE_FAILURE={type(error).__name__}: {error}', flush=True)
        raise
    print(json.dumps(result, indent=2), flush=True)


if __name__ == '__main__':
    main()
