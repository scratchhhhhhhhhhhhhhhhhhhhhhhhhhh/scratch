"""Compare captured permission-policy package artifacts across staged disks.

Read-only evidence for a potential disposable replay, not a grant or proof of
runtime/ART behavior. Package APK bytes are compared, not executed. Does not
claim complete system, policy, SELinux, shared-library or image equivalence.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zlib
import zipfile
import debloat
import patch_services_jar as services
import inspect_runtime_permissions as permissions

SAFE_PATH = re.compile(r'/[A-Za-z0-9_./@+\-]+\Z')
DIGEST = re.compile(r'[0-9a-f]{64}\Z')


def sha_file(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as file:
        for block in iter(lambda: file.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def dump(image, guest, dest):
    if not SAFE_PATH.fullmatch(guest) or '..' in guest.split('/'):
        raise ValueError('unsafe guest path: ' + guest)
    dest.unlink(missing_ok=True)
    services._run_debugfs(image, f'dump {guest} {dest}')
    if not dest.is_file():
        raise ValueError('cannot dump ' + guest)


def prepare(snapshot):
    with tempfile.TemporaryDirectory(prefix='permission-reference-') as td:
        root = Path(td)
        data = root / 'data.img'
        with gzip.open(snapshot, 'rb') as source, data.open('wb') as dest:
            shutil.copyfileobj(source, dest)
        result = subprocess.run(['e2fsck', '-E', 'journal_only', '-y', str(data)],
                                capture_output=True, text=True, timeout=300)
        if result.returncode not in (0, 1):
            raise ValueError('cannot replay snapshot journal')
        perm_file, package_file = root / 'permissions.xml', root / 'packages.xml'
        dump(data, '/misc_de/0/apexdata/com.android.permission/runtime-permissions.xml', perm_file)
        dump(data, '/system/packages.xml', package_file)
        raw = perm_file.read_bytes()
        summary = permissions.summarize(raw)
        if summary['sha256'] != 'c59f86c6e35ba32aa08da2812b16c4be36370d18f5411546d1aa1ee302615b7a':
            raise ValueError('unrecognized captured permission state')
        root_xml, state = ET.fromstring(package_file.read_bytes()), ET.fromstring(raw)
        if root_xml.tag != 'packages':
            raise ValueError('invalid package-settings root')
        package_nodes = root_xml.findall('package')
        packages = {}
        for node in package_nodes:
            name, path = node.get('name'), node.get('codePath')
            if not name or name in packages or not path or not SAFE_PATH.fullmatch(path) or '..' in path.split('/'):
                raise ValueError('invalid package settings entry')
            if not (path.startswith('/system/') or path.startswith('/apex/')):
                raise ValueError('unverified package code path: ' + path)
            packages[name] = {'code_path': path, 'version': node.get('version'),
                              'shared_user_id': node.get('sharedUserId')}
        if root_xml.findall('updated-package'):
            raise ValueError('updated system packages cannot be replayed')
        shared = {n.get('name'): n.get('userId') for n in root_xml.findall('shared-user')}
        if len(shared) != len(root_xml.findall('shared-user')) or any(not k or not v for k, v in shared.items()):
            raise ValueError('invalid shared-user metadata')
        state_packages = {n.get('name') for n in state if n.tag == 'package'}
        state_shared = {n.get('name') for n in state if n.tag == 'shared-user'}
        if not state_packages.issubset(packages) or not state_shared.issubset(shared):
            raise ValueError('permission state refers to unknown package or shared user')
        valid_ids = set(shared.values())
        if any(p['shared_user_id'] and p['shared_user_id'] not in valid_ids for p in packages.values()):
            raise ValueError('package has unknown shared-user identity')
        return {'runtime': summary, 'packages': packages, 'shared_users': shared,
                'package_settings_sha256': sha_file(package_file),
                'scope': 'captured disposable package state; not proof a fresh guest accepts replay'}


def extract_partition(zlag, layout, image, partition='system'):
    data = json.loads(Path(layout).read_text())
    matches = [p for p in data['partitions'] if p.get('name') == partition]
    if len(matches) != 1:
        raise ValueError('expected exactly one ' + partition + ' partition')
    part = matches[0]
    size, sector = part['image_bytes'], part['start_sector']
    expected = part['source_sha256']
    if not isinstance(size, int) or size <= 0 or size > 16 * 1024**3 or not isinstance(sector, int) or sector <= 0 or not DIGEST.fullmatch(expected):
        raise ValueError('invalid system partition metadata')
    with Path(zlag).open('rb') as src:
        header = src.read(64)
        if len(header) != 64 or header[:8] != b'ZLAGIMG\0' or struct.unpack_from('<III', header, 8) != (1, 64, 512):
            raise ValueError('invalid ZLAG header')
        if zlib.crc32(header[:60]) & 0xffffffff != struct.unpack_from('<I', header, 60)[0]:
            raise ValueError('invalid ZLAG header checksum')
        disk_size = struct.unpack_from('<Q', header, 24)[0]
        if Path(zlag).stat().st_size != 64 + disk_size or sector * 512 + size > disk_size:
            raise ValueError('ZLAG length/partition outside disk')
        src.seek(64 + sector * 512)
        h = hashlib.sha256()
        with image.open('xb') as dest:
            left = size
            while left:
                block = src.read(min(left, 1024 * 1024))
                if not block:
                    raise ValueError('truncated system partition')
                h.update(block)
                if any(block):
                    dest.write(block)
                else:
                    dest.seek(len(block), os.SEEK_CUR)
                left -= len(block)
            dest.truncate(size)
        if h.hexdigest() != expected:
            raise ValueError('system partition SHA-256 does not match stage manifest')
    return expected


def resolve_path(image, path):
    candidates = []
    if path.startswith('/apex/'):
        candidates.append('/system' + path)
    if path.startswith('/system/system_ext/'):
        candidates.append(path.replace('/system/system_ext/', '/system_ext/', 1))
    if path.startswith('/system/product/'):
        candidates.append(path.replace('/system/product/', '/product/', 1))
    candidates.append(path)
    for candidate in candidates:
        kind = services._kind(image, candidate)
        if kind in ('regular', 'directory'):
            return candidate, kind
    raise ValueError('package path not present in staged image: ' + path)


def jar_content_inventory(path):
    """Compare JAR payloads and loading-relevant ZIP metadata, not timestamps."""
    raw = Path(path).read_bytes()
    result = []
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len({e.filename for e in entries}) != len(entries) or archive.testzip() is not None:
            raise ValueError('duplicate or corrupt JAR members')
        for info in entries:
            header = info.header_offset
            if raw[header:header + 4] != b'PK\x03\x04':
                raise ValueError('invalid local ZIP header')
            nlen, elen = struct.unpack_from('<HH', raw, header + 26)
            alignment = (header + 30 + nlen + elen) % 4
            result.append({'name': info.filename, 'sha256': hashlib.sha256(archive.read(info)).hexdigest(),
                           'compression': info.compress_type, 'flags': info.flag_bits,
                           'dex_alignment': alignment if re.fullmatch(r'classes(?:[0-9]+)?\.dex', info.filename) else None})
    return result


def policy_inventory(image, directories, tmp):
    """Hash policy roots with paths, symlink targets and regular file bytes."""
    entries = {}
    def debug(command): return services._run_debugfs(image, command)
    def visit(path, depth=0):
        if depth > 12:
            raise ValueError('policy directory nesting exceeds limit: ' + path)
        kind = services._kind(image, path)
        if kind == 'absent':
            entries[path] = {'type': 'absent'}
        elif kind == 'directory':
            entries[path] = {'type': kind}
            for child in debloat.list_dir(image, path, debug):
                if not re.fullmatch(r'[A-Za-z0-9_.@+\-]+', child):
                    raise ValueError('unsafe policy entry: ' + child)
                visit(path + '/' + child, depth + 1)
        elif kind == 'regular':
            target = tmp / 'policy-file'
            dump(image, path, target)
            if path == '/system/framework/services.jar':
                entries[path] = {'type': kind, 'jar_content': jar_content_inventory(target)}
            else:
                entries[path] = {'type': kind, 'sha256': sha_file(target)}
        elif kind == 'symlink':
            stat = debug('stat ' + path)
            match = re.search(r'Fast link dest:\s*"([^\"]+)"', stat)
            if not match:
                raise ValueError('cannot read policy symlink: ' + path)
            entries[path] = {'type': kind, 'target': match.group(1)}
        else:
            raise ValueError('unrecognized policy inode: ' + path + ': ' + kind)
    for directory in directories:
        visit(directory)
    return entries


def apk_tree_inventory(image, roots, tmp):
    """Compare all APKs under the known staged package roots, not only captured ones."""
    result = {}
    def debug(command): return services._run_debugfs(image, command)
    def visit(path, depth=0):
        if depth > 12:
            raise ValueError('APK directory nesting exceeds limit: ' + path)
        kind = services._kind(image, path)
        if kind == 'directory':
            for child in debloat.list_dir(image, path, debug):
                if not re.fullmatch(r'[A-Za-z0-9_.@+\-]+', child):
                    raise ValueError('unsafe APK tree entry: ' + child)
                visit(path + '/' + child, depth + 1)
        elif kind == 'regular' and path.lower().endswith('.apk'):
            dest = tmp / 'tree.apk'
            dump(image, path, dest)
            result[path] = sha_file(dest)
        elif kind == 'symlink':
            stat = debug('stat ' + path)
            match = re.search(r'Fast link dest:\s*"([^\"]+)"', stat)
            if not match:
                raise ValueError('cannot inspect APK tree symlink: ' + path)
            result['symlink:' + path] = match.group(1)
        elif kind not in ('absent', 'regular'):
            raise ValueError('unexpected APK tree inode: ' + path + ': ' + kind)
    for root in roots:
        visit(root)
    return result


SYSTEM_APK_ROOTS = ('/system/app', '/system/priv-app', '/system_ext/app', '/system_ext/priv-app',
                    '/product/app', '/product/priv-app', '/system/apex', '/system/framework')
VENDOR_APK_ROOTS = ('/app', '/priv-app', '/vendor/app', '/vendor/priv-app')


SYSTEM_POLICY_PATHS = (
    '/system/etc/permissions', '/system/etc/default-permissions', '/system/etc/sysconfig',
    '/system_ext/etc/permissions', '/system_ext/etc/default-permissions', '/system_ext/etc/sysconfig',
    '/product/etc/permissions', '/product/etc/default-permissions', '/product/etc/sysconfig',
    '/system/apex/com.android.permission', '/system/framework',
)
VENDOR_POLICY_PATHS = ('/etc/permissions', '/etc/default-permissions', '/etc/sysconfig',
                       '/vendor/etc/permissions', '/vendor/etc/default-permissions', '/vendor/etc/sysconfig')


def inventory(zlag, layout, captured, aapt, services_dex_out=None):
    snapshot = json.loads(Path(captured).read_text())
    if not snapshot.get('packages'):
        raise ValueError('captured package inventory missing')
    with tempfile.TemporaryDirectory(prefix='permission-code-') as td:
        tmp = Path(td)
        image = tmp / 'system.img'
        system_sha = extract_partition(zlag, layout, image)
        files, reports = {}, {}
        def debug(command): return services._run_debugfs(image, command)
        for name, details in sorted(snapshot['packages'].items()):
            guest, kind = resolve_path(image, details['code_path'])
            paths = [guest] if kind == 'regular' else [guest + '/' + n for n in debloat.list_dir(image, guest, debug) if n.endswith('.apk')]
            if not paths:
                raise ValueError('no APKs for package ' + name + ': ' + guest)
            base_info = []
            for index, path in enumerate(sorted(paths)):
                if services._kind(image, path) != 'regular':
                    raise ValueError('package APK is not regular: ' + path)
                apk = tmp / 'apk'
                dump(image, path, apk)
                with zipfile.ZipFile(apk) as archive:
                    if archive.testzip() is not None or 'AndroidManifest.xml' not in archive.namelist():
                        raise ValueError('APK ZIP CRC or manifest failed: ' + path)
                # Some platform APK labels reference framework resources absent on
                # the host: aapt badging emits identity, then exits nonzero while
                # resolving a label. Verify the binary manifest independently.
                xmltree = subprocess.run([str(aapt), 'dump', 'xmltree', str(apk), 'AndroidManifest.xml'],
                                         capture_output=True, text=True, timeout=120)
                if xmltree.returncode or 'E: manifest' not in xmltree.stdout:
                    raise ValueError('aapt cannot parse APK manifest: ' + path + ': ' + xmltree.stderr[-1000:])
                badging = subprocess.run([str(aapt), 'dump', 'badging', str(apk)],
                                         capture_output=True, text=True, timeout=120)
                if badging.returncode and "ERROR getting 'android:label' attribute: attribute value reference does not exist" not in badging.stderr:
                    raise ValueError('aapt badging failed unexpectedly: ' + path + ': ' + badging.stderr[-1500:])
                first = badging.stdout.splitlines()[0] if badging.stdout else ''
                match = re.match(r"package: name='([^']+)' versionCode='([^']*)'", first)
                if not match or match.group(1) != name:
                    raise ValueError('APK package identity mismatch: ' + path + ' ' + first)
                if not re.search(r"\bsplit='", first):
                    base_info.append(match.group(2))
                files[path] = sha_file(apk)
            if len(base_info) != 1 or (details['version'] is not None and base_info[0] != details['version']):
                raise ValueError('APK base/version mismatch for ' + name + ': ' + str(base_info))
            reports[name] = {'paths': sorted(paths), 'version': base_info[0],
                             'shared_user_id': details['shared_user_id']}
        if services_dex_out is not None:
            service_jar = tmp / 'services.jar'
            dump(image, '/system/framework/services.jar', service_jar)
            with zipfile.ZipFile(service_jar) as archive:
                if archive.namelist().count('classes.dex') != 1:
                    raise ValueError('services.jar classes.dex missing or ambiguous')
                Path(services_dex_out).write_bytes(archive.read('classes.dex'))
        props = tmp / 'build.prop'
        dump(image, '/system/build.prop', props)
        build_dates = [line.split('=', 1)[1] for line in props.read_text().splitlines()
                       if line.startswith('ro.build.date=')]
        controller = reports.get('com.android.permissioncontroller')
        if len(build_dates) != 1 or not controller:
            raise ValueError('cannot identify Build.DATE or PermissionController version')
        extended_fingerprint = build_dates[0] + '?pc_version=' + controller['version']
        if extended_fingerprint != snapshot['runtime']['fingerprint']:
            raise ValueError('captured extended fingerprint differs from staged build/controller')
        policy = policy_inventory(image, SYSTEM_POLICY_PATHS, tmp)
        all_apks = apk_tree_inventory(image, SYSTEM_APK_ROOTS, tmp)
        image.unlink()
        vendor = tmp / 'vendor.img'
        vendor_sha = extract_partition(zlag, layout, vendor, 'vendor')
        policy.update({'vendor:' + k: v for k, v in policy_inventory(vendor, VENDOR_POLICY_PATHS, tmp).items()})
        all_apks.update({'vendor:' + k: v for k, v in apk_tree_inventory(vendor, VENDOR_APK_ROOTS, tmp).items()})
        return {'system_partition_sha256': system_sha, 'vendor_partition_sha256': vendor_sha,
                'packages': reports, 'apk_sha256': files, 'all_apk_files': all_apks, 'policy_files': policy,
                'extended_fingerprint': extended_fingerprint,
                'runtime_sha256': snapshot['runtime']['sha256'], 'shared_users': snapshot['shared_users'],
                'scope': 'offline APK and selected policy bytes; services.jar members/ZIP loading metadata, not timestamps; no full system or runtime equivalence'}


def compare_smali(reference, candidate, tools):
    """Strict whole-DEX symbolic disassembly comparison; no ART execution."""
    tool = Path(tools) / 'baksmali-2.5.2.jar'
    if sha_file(tool) != 'd3116248cce4f82ec5a31eb7f95ee75daff42ddf6eed0ab573973dc53fbad2e5':
        raise ValueError('baksmali executable hash mismatch')
    with tempfile.TemporaryDirectory(prefix='permission-smali-') as td:
        root = Path(td)
        maps = []
        for name, dex in (('reference', reference), ('candidate', candidate)):
            target = root / name
            subprocess.run(['java', '-Xmx4g', '-jar', str(tool), 'disassemble', '--api', '30',
                            '--jobs', '1', '-o', str(target), str(dex)], check=True, timeout=900)
            all_files = sorted(p for p in target.rglob('*') if p.is_file())
            if not all_files or any(p.suffix != '.smali' for p in all_files):
                raise ValueError('unexpected or empty smali disassembly')
            maps.append({p.relative_to(target).as_posix(): sha_file(p) for p in all_files})
        left, right = maps
        differing = sorted(p for p in set(left) | set(right) if left.get(p) != right.get(p))
        if differing:
            raise ValueError('smali class files differ: ' + str(len(differing)) + ':' + ','.join(differing[:20]))
        return {'class_count': len(left), 'reference_dex_sha256': sha_file(reference),
                'candidate_dex_sha256': sha_file(candidate),
                'scope': 'byte-for-byte equal smali output from pinned baksmali; not ART/runtime equivalence'}


def compare(a, b):
    keys = ('packages', 'apk_sha256', 'runtime_sha256', 'shared_users', 'all_apk_files', 'policy_files', 'extended_fingerprint')
    mismatch = [k for k in keys if a.get(k) != b.get(k)]
    if mismatch:
        details = []
        for key in mismatch:
            left, right = a.get(key), b.get(key)
            if isinstance(left, dict) and isinstance(right, dict):
                changed = sorted(k for k in set(left) | set(right) if left.get(k) != right.get(k))
                details.append(key + '=' + str(len(changed)) + ':' + ','.join(changed[:30]))
                target = '/system/framework/services.jar'
                if key == 'policy_files' and target in changed:
                    la = {x['name']: x for x in left.get(target, {}).get('jar_content', [])}
                    lb = {x['name']: x for x in right.get(target, {}).get('jar_content', [])}
                    for member in sorted(set(la) | set(lb)):
                        if la.get(member) != lb.get(member):
                            details.append('jar_member=' + member + ':' + json.dumps({'reference': la.get(member), 'candidate': lb.get(member)}, sort_keys=True))
            else:
                details.append(key)
        raise ValueError('captured policy comparison differs: ' + '; '.join(details))
    return {'package_count': len(a['packages']), 'apk_count': len(a['apk_sha256']),
            'shared_user_count': len(a['shared_users']), 'all_apk_tree_entries': len(a['all_apk_files']),
            'policy_entry_count': len(a['policy_files']),
            'extended_fingerprint': a['extended_fingerprint'], 'runtime_sha256': a['runtime_sha256'],
            'reference_system_sha256': a['system_partition_sha256'],
            'candidate_system_sha256': b['system_partition_sha256'],
            'scope': 'offline APK and selected policy bytes; services.jar members/ZIP loading metadata, not timestamps; no full system or boot equivalence'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest='cmd', required=True)
    prep = subs.add_parser('prepare'); prep.add_argument('snapshot'); prep.add_argument('output')
    scan = subs.add_parser('inventory'); scan.add_argument('zlag'); scan.add_argument('layout'); scan.add_argument('captured'); scan.add_argument('aapt'); scan.add_argument('output'); scan.add_argument('--services-dex-out')
    sem = subs.add_parser('smali'); sem.add_argument('reference'); sem.add_argument('candidate'); sem.add_argument('tools'); sem.add_argument('output')
    cmp = subs.add_parser('compare'); cmp.add_argument('reference'); cmp.add_argument('candidate'); cmp.add_argument('output')
    a = p.parse_args()
    if a.cmd == 'prepare': result = prepare(a.snapshot)
    elif a.cmd == 'inventory': result = inventory(a.zlag, a.layout, a.captured, a.aapt, a.services_dex_out)
    elif a.cmd == 'smali': result = compare_smali(a.reference, a.candidate, a.tools)
    else: result = compare(json.loads(Path(a.reference).read_text()), json.loads(Path(a.candidate).read_text()))
    Path(a.output).write_text(json.dumps(result, indent=2) + '\n')
    if a.cmd in ('compare', 'smali'):
        print('::notice::PERMISSION_REPLAY_' + ('CODE' if a.cmd == 'compare' else 'SMALI') + '_AUDIT=' + json.dumps(result), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        detail = (type(error).__name__ + ': ' + str(error)).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
        print('::error::PERMISSION_REPLAY_AUDIT_FAILED=' + detail[:3000], flush=True)
        raise
