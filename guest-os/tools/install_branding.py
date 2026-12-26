"""Install a previously staged branding overlay into a derived ext4 image.

The source image is never modified: it is first copied to a new file, then
updated offline with `debugfs`, preserving and re-verifying ownership, mode and
`security.selinux`. Candidate images may be either image-rooted (`/build.prop`)
or Android-rooted (`/system/build.prop`, `/vendor/build.prop`); both are probed
instead of assumed. This still does not prove Android boots or that properties
are effective at runtime, and distribution rights are not established here.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

DEBUGFS = shutil.which('debugfs') or '/usr/sbin/debugfs'

# overlay path -> (candidate guest targets in priority order, mode, label sources)
# A label source is an existing guest path whose SELinux label is copied when the
# target does not exist yet; '' means the filesystem root inode.
INSTALL = {
    'system': (
        ('system/build.prop', ('/system/build.prop', '/build.prop'), 0o600, ('/system', '')),
        ('system/default.prop', ('/system/default.prop', '/default.prop'), 0o600,
         ('/system/build.prop', '/system', '')),
        ('system/media/bootanimation.zip',
         ('/system/media/bootanimation.zip', '/media/bootanimation.zip'), 0o644,
         ('/system/media', '/media', '/system/build.prop', '/system', '')),
        ('system/etc/default_wallpaper.png',
         ('/system/etc/default_wallpaper.png', '/etc/default_wallpaper.png'), 0o644,
         ('/system/etc', '/etc', '/system/build.prop', '/build.prop')),
    ),
    'vendor': (
        ('vendor/build.prop', ('/vendor/build.prop', '/build.prop'), 0o600, ('/vendor', '')),
    ),
}
# Directories this installer may create, always labelled from an existing parent.
ALLOWED_DIRS = {'/system', '/system/media', '/media', '/system/etc', '/etc'}
# A branded file may live directly under these existing platform directories.
ALLOWED_PARENTS = {'/', '/system', '/vendor'} | ALLOWED_DIRS
REQUIRED_PROPERTY = 'ro.build.display.id'


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def properties(data):
    text = data.decode('utf-8')
    if '\0' in text or '\r' in text:
        raise ValueError('invalid property text')
    result = {}
    for line in text.splitlines():
        if '=' not in line or line.lstrip().startswith('#'):
            continue
        key, value = line.split('=', 1)
        if key in result:
            raise ValueError('duplicate property: ' + key)
        result[key] = value
    return result


def plan_files(partition, overlay, brand_manifest):
    """Resolve overlay files for one partition, refusing unknown content."""
    if partition not in INSTALL:
        raise ValueError('unknown partition: ' + str(partition))
    overlay = Path(overlay)
    declared = set(brand_manifest['files'])
    selected = []
    for relative, targets, mode, labels in INSTALL[partition]:
        path = overlay / relative
        if relative not in declared:
            if path.exists():
                raise ValueError('overlay file not declared by branding manifest: ' + relative)
            continue
        if not path.is_file() or path.is_symlink():
            raise ValueError('missing or unsafe overlay file: ' + relative)
        if sha(path) != brand_manifest['files'][relative]['sha256']:
            raise ValueError('overlay digest mismatch: ' + relative)
        selected.append((relative, targets, mode, labels))
    if partition == 'system' and not any(r == 'system/build.prop' for r, _, _, _ in selected):
        raise ValueError('branding overlay has no system/build.prop')
    return selected


def choose_target(exists, targets, required):
    """Pick the layout-specific target; creation requires a creatable parent."""
    for target in targets:
        if exists(target):
            return target
    for target in targets:
        parent = str(Path(target).parent)
        if exists(parent):
            return target
        ancestor = str(Path(parent).parent)
        if parent in ALLOWED_DIRS and (ancestor in ('/', '.') or exists(ancestor)):
            return target
    if required:
        raise ValueError('no image-rooted or Android-rooted target for ' + targets[-1])
    return None


# Properties this experiment may set on top of the staged overlay. Every change
# is recorded in the install manifest so it is explicit, never implicit.
# init re-derives ro.zygote from ro.product.cpu.abilist32/64 at every boot, so a
# 64-bit-only runtime has to be expressed as the ABI list, exactly as a real
# 32-bit-free device build does.
SETTABLE = {'ro.zygote', 'ro.product.cpu.abilist', 'ro.product.cpu.abilist32',
            'ro.product.cpu.abilist64'}
# Only the 32-bit ABI list may be emptied; the others must name an ABI.
EMPTY_ALLOWED = {'ro.product.cpu.abilist32'}


def parse_overrides(pairs):
    overrides = {}
    for pair in pairs:
        if '=' not in pair:
            raise ValueError('--set-property expects KEY=VALUE: ' + pair)
        key, value = pair.split('=', 1)
        if key not in SETTABLE:
            raise ValueError('property is not settable by this experiment: ' + key)
        if (not value and key not in EMPTY_ALLOWED) or any(ch in value for ch in '\0\r\n'):
            raise ValueError('invalid value for ' + key)
        if key in overrides:
            raise ValueError('duplicate --set-property for ' + key)
        overrides[key] = value
    return overrides


def apply_overrides(data, overrides):
    """Replace or append the given properties, keeping every other line."""
    lines = data.decode('utf-8').splitlines()
    remaining = dict(overrides)
    for index, line in enumerate(lines):
        key = line.split('=', 1)[0] if '=' in line else None
        if key in remaining:
            lines[index] = key + '=' + remaining.pop(key)
    lines.extend(key + '=' + value for key, value in remaining.items())
    return ('\n'.join(lines) + '\n').encode('utf-8')


def install(source, output, overlay, manifest_path, partition, expected_property=None,
            overrides=None):
    overrides = dict(overrides or {})
    source, output, overlay, manifest_path = (Path(source), Path(output), Path(overlay),
                                             Path(manifest_path))
    if source.is_symlink() or not source.is_file():
        raise ValueError('source must be a regular image file')
    for path in (overlay, manifest_path):
        if path.is_symlink() or not path.exists():
            raise ValueError('unsafe or missing input: ' + str(path))
    if len({source.resolve(), output.resolve(), overlay.resolve(), manifest_path.resolve()}) != 4:
        raise ValueError('inputs and outputs must be distinct')
    if output.resolve(strict=False) == source.resolve():
        raise ValueError('output must not be the source image')
    for key in overrides:
        if key not in SETTABLE:
            raise ValueError('property is not settable by this experiment: ' + key)
    brand = json.loads(manifest_path.read_text())
    if brand.get('installed') is not False or brand.get('boot_verified') is not False:
        raise ValueError('branding manifest claims an install/boot it cannot prove')
    files = plan_files(partition, overlay, brand)
    if not files:
        raise ValueError('nothing to install for partition ' + partition)
    # Static path safety before creating any output: a target must live directly
    # under a directory the platform is allowed to have, and only directories in
    # ALLOWED_DIRS may be created when absent.
    for _, targets, _, _ in files:
        for target in targets:
            parent = str(Path(target).parent)
            if parent not in ALLOWED_PARENTS or (parent in ('/etc', '/system/etc') and
                                               target not in ('/etc/default_wallpaper.png', '/system/etc/default_wallpaper.png')):
                raise ValueError('refusing to write outside the allow list: ' + target)
    # Validate the branded properties before creating any output.
    for relative, targets, _, _ in files:
        if 'build.prop' not in relative:
            continue
        effective = properties((overlay / relative).read_bytes())
        if expected_property and effective.get(REQUIRED_PROPERTY) != expected_property:
            raise ValueError(f'{REQUIRED_PROPERTY} is not {expected_property!r}')
    with source.open('rb') as src, output.open('xb') as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)

    def run(args, write=False):
        # Multi-hundred-megabyte Android images make debugfs slow to open, and a
        # closed stdin is required so it can never wait for terminal input.
        proc = subprocess.run([DEBUGFS, *(['-w'] if write else []), '-R', ' '.join(args),
                               str(output)], capture_output=True, text=True, timeout=300,
                              stdin=subprocess.DEVNULL, check=True)
        return proc

    def debug(command, write=False):
        proc = run([command], write)
        lowered = proc.stderr.lower()
        if any(token in lowered for token in ('file not found', 'no such file', 'error',
                                              'filesystem full', 'not enough space')):
            raise ValueError('debugfs failed: ' + proc.stderr.strip())
        return proc.stdout

    def exists(path):
        # `stat` on a missing path is an expected negative, not a failure.
        return 'Inode:' in run(['stat', path]).stdout

    def label(path, name, tmp):
        dest = tmp / name
        debug(f'ea_get -f {dest} {path} security.selinux')
        if not dest.is_file() or not dest.read_bytes():
            raise ValueError('missing SELinux label for ' + path)
        return dest

    def stat_field(path, field):
        match = re.search(rf'{field}:\s*(\d+)', debug('stat ' + path))
        if not match:
            raise ValueError(f'cannot read {field} for {path}')
        return int(match.group(1))

    with tempfile.TemporaryDirectory(prefix='nexus-brand-') as directory:
        tmp = Path(directory)
        installed, created = [], []

        def ensure_parent(target, index):
            parent = str(Path(target).parent)
            if parent in ('/', '.'):
                return
            if parent not in ALLOWED_DIRS:
                raise ValueError('refusing to create directory outside the allow list: ' + parent)
            if exists(parent):
                return
            ancestor = str(Path(parent).parent)
            if not exists(ancestor):
                raise ValueError('no labelled ancestor for ' + parent)
            ancestor_label = label(ancestor, f'dir-label-{index}', tmp)
            debug('mkdir ' + parent, True)
            debug(f'set_inode_field {parent} mode 0{0o040000 | 0o755:o}', True)
            debug(f'ea_set -f {ancestor_label} {parent} security.selinux', True)
            if label(parent, f'dir-verify-{index}', tmp).read_bytes() != ancestor_label.read_bytes():
                raise ValueError('created directory label differs: ' + parent)
            created.append(parent)

        for index, (relative, targets, mode, labels) in enumerate(files):
            target = choose_target(exists, targets, required='build.prop' in relative)
            if target is None:
                installed.append({'overlay': relative, 'target': None,
                                  'reason': 'no existing parent directory; left untouched'})
                continue
            payload = (overlay / relative).read_bytes()
            if 'build.prop' in relative and overrides:
                payload = apply_overrides(payload, overrides)
            owner = None
            if exists(target):
                owner = (stat_field(target, 'User'), stat_field(target, 'Group'))
                source_label = label(target, f'label-{index}', tmp)
            else:
                ensure_parent(target, index)
                source_label = None
                for candidate in labels:
                    if exists(candidate):
                        source_label = label(candidate, f'label-source-{index}', tmp)
                        break
                if source_label is None:
                    raise ValueError('refusing to create unlabelled guest path: ' + target)
            if exists(target):
                debug('rm ' + target, True)
            staged = tmp / f'payload-{index}'
            staged.write_bytes(payload)
            debug(f'write {staged} {target}', True)
            debug(f'set_inode_field {target} mode 0{0o100000 | mode:o}', True)
            debug(f'ea_set -f {source_label} {target} security.selinux', True)
            if owner is not None:
                for field, edit, want in (('User', 'uid', owner[0]), ('Group', 'gid', owner[1])):
                    if stat_field(target, field) != want:
                        debug(f'set_inode_field {target} {edit} {want}', True)
                        if stat_field(target, field) != want:
                            raise ValueError(f'{field} not preserved for {target}')
            readback = tmp / f'check-{index}'
            debug(f'dump {target} {readback}')
            if readback.read_bytes() != payload:
                raise ValueError('readback differs: ' + target)
            if label(target, f'verify-{index}', tmp).read_bytes() != source_label.read_bytes():
                raise ValueError('SELinux label readback differs: ' + target)
            if not re.search(r'Mode:\s*0?' + format(mode, 'o') + r'\b', debug('stat ' + target)):
                raise ValueError('mode mismatch: ' + target)
            installed.append({'target': target, 'overlay': relative,
                              'sha256': hashlib.sha256(payload).hexdigest(), 'mode': oct(mode)})

    result = {'schema': 1, 'partition': partition, 'source_sha256': sha(source),
              'set_properties': overrides,
              'derived_sha256': sha(output), 'files': installed,
              'created_directories': created, 'brand_manifest_sha256': sha(manifest_path),
              'properties_verified_offline_only': True, 'boot_verified': False,
              'scope': 'offline filesystem install; runtime getprop, SELinux enforcement, '
                       'launcher, wallpaper and licensing remain unverified'}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    # --brand-manifest is the input overlay report; --manifest is the new record
    # written for this install.
    for flag in ('source', 'output', 'overlay', 'brand-manifest', 'manifest'):
        parser.add_argument('--' + flag, required=True)
    parser.add_argument('--partition', required=True, choices=sorted(INSTALL))
    parser.add_argument('--require-property', default=None,
                        help=f'expected value of {REQUIRED_PROPERTY} in the branded build.prop')
    parser.add_argument('--set-property', action='append', default=[], metavar='KEY=VALUE',
                        help='explicit experiment-only property change; recorded in the manifest')
    args = parser.parse_args()
    try:
        overrides = parse_overrides(args.set_property)
        result = install(args.source, args.output, args.overlay, args.brand_manifest,
                         args.partition, args.require_property, overrides)
    except Exception as error:  # annotated so CI failures are diagnosable from checks
        print(f'::error::BRANDING_INSTALL_FAILURE={type(error).__name__}: {error}')
        raise
    text = json.dumps(result, indent=2) + '\n'
    target = Path(args.manifest)
    if target.exists():
        raise FileExistsError(target)
    target.write_text(text)
    print(text)


if __name__ == '__main__':
    main()
