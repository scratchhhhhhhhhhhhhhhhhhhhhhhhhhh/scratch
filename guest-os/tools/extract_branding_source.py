"""Extract the branding source tree from Waydroid-style ext4 images.

Waydroid's system image is what Android mounts at `/system`, so its top-level
`build.prop`, `etc/` and `media/` are already the `/system` contents. The vendor
image is likewise rooted at `/vendor`. This tool maps those guest paths onto the
layout `guest-os/branding/stage.py` expects and reports, never invents, what an
image does not contain.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

# GitHub's ubuntu runners keep e2fsprogs in /usr/sbin, which is not always on a
# non-login PATH; resolve once rather than assuming the bare name.
DEBUGFS = shutil.which('debugfs') or '/usr/sbin/debugfs'

# overlay path -> (guest path, required)
SYSTEM_FILES = {
    'system/build.prop': ('/build.prop', True),
    'system/default.prop': ('/default.prop', False),
    'system/etc/NOTICE.html.gz': ('/etc/NOTICE.html.gz', False),
}
VENDOR_FILES = {
    'vendor/build.prop': ('/build.prop', True),
}


def debug(image, command, timeout=60):
    return subprocess.run([DEBUGFS, '-R', command, str(image)],
                          capture_output=True, text=True, timeout=timeout)


def exists(image, guest):
    return 'Inode:' in debug(image, 'stat ' + guest).stdout


def extract(root, system, vendor, extra=None):
    root = Path(root)
    if root.exists():
        raise FileExistsError(root)
    system, vendor = Path(system), Path(vendor)
    for image in (system, vendor):
        if image.is_symlink() or not image.is_file():
            raise ValueError('image must be a regular file: ' + str(image))
    if extra:
        for path in extra.values():
            if Path(path).is_symlink() or not Path(path).is_file():
                raise ValueError('extra source must be a regular file: ' + str(path))
    plan = [('system', system, SYSTEM_FILES), ('vendor', vendor, VENDOR_FILES)]
    # Probe everything before writing anything so a candidate with an unexpected
    # layout produces a report, not a half-populated tree.
    probes = {}
    for name, image, mapping in plan:
        for guest, _ in mapping.values():
            probes[f'{name}:{guest}'] = exists(image, guest)
    required = {}
    for name, _, mapping in plan:
        for guest, needed in mapping.values():
            required[f'{name}:{guest}'] = needed
    required_missing = sorted(key for key, present in probes.items()
                              if not present and required[key])
    missing = sorted(key for key, present in probes.items() if not present)
    if required_missing:
        raise ValueError('required guest files absent: ' + ', '.join(required_missing))
    root.mkdir(parents=False)
    written = []
    for name, image, mapping in plan:
        for relative, (guest, _) in mapping.items():
            if not probes[f'{name}:{guest}']:
                continue
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            result = debug(image, f'dump {guest} {target}')
            if not target.is_file() or not target.read_bytes():
                if target.exists():
                    target.unlink()
                raise ValueError(f'debugfs could not dump {guest} from {image}: {result.stderr.strip()}')
            written.append({'overlay': relative, 'guest': guest, 'image': name,
                            'bytes': target.stat().st_size})
    report = {'schema': 1, 'overlay_root': str(root), 'files': written,
              'absent': missing, 'required_absent': required_missing,
              'layout': 'guest paths mapped from a /system-rooted and /vendor-rooted image',
              'notice_present': probes.get('system:/etc/NOTICE.html.gz', False),
              'scope': 'source extraction only; no licence, identity or boot verification'}
    (root / 'branding-source.json').write_text(json.dumps(report, indent=2) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('--system', required=True)
    parser.add_argument('--vendor', required=True)
    args = parser.parse_args()
    try:
        report = extract(args.root, args.system, args.vendor)
    except Exception as error:  # surfaced as a check annotation; job logs are not always available
        print(f'::error::BRANDING_SOURCE_FAILURE={type(error).__name__}: {error}')
        raise
    for item in report['absent']:
        print(f'::notice::BRANDING_SOURCE_ABSENT={item}')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
