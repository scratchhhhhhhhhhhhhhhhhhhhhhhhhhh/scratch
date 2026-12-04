"""Install a previously staged branding overlay into a derived ext4 image.

The source image is never modified: the image is first copied to a new file,
then updated offline with `debugfs`, preserving and re-verifying ownership,
mode and `security.selinux` xattrs. This still does not prove Android boots or
that properties are effective at runtime; it only records what the filesystem
will contain. Distribution rights and complete third-party notices are not
established here.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

# Overlay paths produced by guest-os/branding/stage.py, and where they live
# inside a partition image. `label_from` lists existing guest paths whose
# SELinux label may be copied when the target file does not exist yet; '' is the
# filesystem root inode. Existing targets always keep their own label.
INSTALL = {
    'system': (
        ('system/build.prop', '/build.prop', 0o600, ('',)),
        ('system/default.prop', '/default.prop', 0o600, ('/build.prop', '')),
        ('system/media/bootanimation.zip', '/media/bootanimation.zip', 0o644,
         ('/media/bootanimation.zip', '/media', '/build.prop', '')),
    ),
    'vendor': (
        ('vendor/build.prop', '/build.prop', 0o600, ('',)),
    ),
}
# Directories this installer may create, always labelled from an existing parent.
ALLOWED_DIRS = {'/media'}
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
    for relative, target, mode, label_from in INSTALL[partition]:
        path = overlay / relative
        if relative not in declared:
            if path.exists():
                raise ValueError('overlay file not declared by branding manifest: ' + relative)
            continue
        if not path.is_file() or path.is_symlink():
            raise ValueError('missing or unsafe overlay file: ' + relative)
        if sha(path) != brand_manifest['files'][relative]['sha256']:
            raise ValueError('overlay digest mismatch: ' + relative)
        selected.append((relative, target, mode, label_from))
    if partition == 'system':
        if not any(target == '/build.prop' for _, target, _, _ in selected):
            raise ValueError('branding overlay has no system/build.prop')
    return selected


def install(source, output, overlay, manifest_json, partition, expected_property=None):
    source, output, overlay, manifest_json = (Path(source), Path(output), Path(overlay),
                                              Path(manifest_json))
    if source.is_symlink() or not source.is_file():
        raise ValueError('source must be a regular image file')
    for path in (overlay, manifest_json):
        if path.is_symlink() or not path.exists():
            raise ValueError('unsafe or missing input: ' + str(path))
    if len({source.resolve(), output.resolve(), overlay.resolve(), manifest_json.resolve()}) != 4:
        raise ValueError('inputs and outputs must be distinct')
    if output.resolve(strict=False) == source.resolve():
        raise ValueError('output must not be the source image')
    brand = json.loads(manifest_json.read_text())
    if brand.get('installed') is not False or brand.get('boot_verified') is not False:
        raise ValueError('branding manifest claims an install/boot it cannot prove')
    files = plan_files(partition, overlay, brand)
    if not files:
        raise ValueError('nothing to install for partition ' + partition)
    # Static path safety before creating any output: only the filesystem root
    # and the explicit directory allow list may hold branded files.
    for _, target, _, _ in files:
        parent = str(Path(target).parent)
        if parent not in ('/', '.') and parent not in ALLOWED_DIRS:
            raise ValueError('refusing to write outside the directory allow list: ' + target)
    # Validate the branded properties before creating any output so that an
    # obviously wrong overlay leaves no half-written image behind. Later I/O
    # failures may still leave a partial copy, named by the caller.
    for _, target, _, _ in files:
        if target != '/build.prop':
            continue
        effective = properties((overlay / [r for r, t, _, _ in files if t == target][0]).read_bytes())
        if expected_property and effective.get(REQUIRED_PROPERTY) != expected_property:
            raise ValueError(f'{REQUIRED_PROPERTY} is not {expected_property!r}')
    with source.open('rb') as src, output.open('xb') as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)

    def debug(cmd, write=False):
        proc = subprocess.run(['debugfs', *(['-w'] if write else []), '-R', cmd, str(output)],
                              capture_output=True, text=True, timeout=60, check=True)
        lowered = proc.stderr.lower()
        if any(token in lowered for token in ('file not found', 'no such file', 'error',
                                              'filesystem full', 'not enough space')):
            raise ValueError('debugfs failed: ' + proc.stderr.strip())
        return proc.stdout

    def exists(path):
        # `stat` on a missing path is an expected negative, not a failure.
        proc = subprocess.run(['debugfs', '-R', 'stat ' + path, str(output)],
                              capture_output=True, text=True, timeout=60, check=True)
        return 'Inode:' in proc.stdout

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

    with tempfile.TemporaryDirectory(prefix='nexus-brand-') as directory:
        tmp = Path(directory)
        installed = []
        created = []
        for index, (relative, target, mode, label_from) in enumerate(files):
            payload = (overlay / relative).read_bytes()
            owner = None
            if exists(target):
                owner = (stat_field(target, 'User'), stat_field(target, 'Group'))
                source_label = label(target, f'label-{index}', tmp)
            else:
                ensure_parent(target, index)
                source_label = None
                for candidate in label_from:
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
              'derived_sha256': sha(output), 'files': installed, 'created_directories': created,
              'brand_manifest_sha256': sha(manifest_json),
              'properties_verified_offline_only': True, 'boot_verified': False,
              'scope': 'offline filesystem install; runtime getprop, SELinux enforcement, '
                       'launcher, wallpaper and licensing remain unverified'}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('source', 'output', 'overlay', 'brand-manifest', 'manifest'):
        parser.add_argument('--' + flag, required=True)
    parser.add_argument('--partition', required=True, choices=sorted(INSTALL))
    parser.add_argument('--require-property', default=None,
                        help=f'expected value of {REQUIRED_PROPERTY} in /build.prop')
    args = parser.parse_args()
    print(json.dumps(install(args.source, args.output, args.overlay, args.brand_manifest,
                             args.partition, args.require_property), indent=2))


if __name__ == '__main__':
    main()
