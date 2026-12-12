"""Extract the branding source tree from Waydroid-style ext4 images.

The candidate images come in two layouts and this tool probes for both instead
of assuming one: a `system.img` may already be the `/system` contents, or it may
be Android's root that carries a `/system` directory (the layout this candidate
uses). The vendor image is likewise either `/vendor` or a root with `/vendor`.
Candidates are tried in order and the chosen layout is recorded; absent optional
files are reported, never invented.
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess

# GitHub's ubuntu runners keep e2fsprogs in /usr/sbin, which is not always on a
# non-login PATH; resolve once rather than assuming the bare name.
DEBUGFS = shutil.which('debugfs') or '/usr/sbin/debugfs'

# overlay path -> (candidate guest paths in priority order, required)
SYSTEM_FILES = {
    'system/build.prop': (('/system/build.prop', '/build.prop'), True),
    'system/default.prop': (('/system/default.prop', '/default.prop'), False),
    'system/etc/NOTICE.html.gz': (('/system/etc/NOTICE.html.gz', '/etc/NOTICE.html.gz',
                                   '/system/etc/NOTICE.xml.gz', '/etc/NOTICE.xml.gz'), False),
}
VENDOR_FILES = {
    'vendor/build.prop': (('/vendor/build.prop', '/build.prop'), True),
}


def debug(image, command, timeout=300):
    # stdin is closed: a large image can make debugfs slow, and it must never
    # block waiting for a terminal answer.
    return subprocess.run([DEBUGFS, '-R', command, str(image)], capture_output=True,
                          text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def probe(image, guests, timeout=600):
    """Stat many guest paths in one debugfs open, returning {path: kind}.

    Batch mode prefixes each command with `debugfs: stat <path>`, which is how
    blocks are delimited; a missing path only reaches stderr.
    """
    script = ''.join(f'stat {guest}\n' for guest in guests)
    proc = subprocess.run([DEBUGFS, '-f', '-', str(image)], input=script, capture_output=True,
                          text=True, timeout=timeout)
    kinds, current = {}, None
    for line in proc.stdout.splitlines():
        if line.startswith('debugfs: stat '):
            current = line[len('debugfs: stat '):].strip()
            kinds[current] = 'absent'
            continue
        if current is None or kinds[current] != 'absent':
            continue
        match = TYPE.search(line)
        if not match:
            continue
        found = match.group(1)
        if found == 'symlink':
            kinds[current] = 'symlink:' + ''  # destination follows on its own line
        else:
            kinds[current] = found
    for guest, found in list(kinds.items()):
        if found.startswith('symlink:'):
            kinds[guest] = 'symlink:'
    # Collect `Fast link dest:` lines in order; symlink blocks appear in the same
    # order as their `debugfs: stat` headers.
    destinations = LINK.findall(proc.stdout)
    symlinks = [guest for guest, found in kinds.items() if found == 'symlink:']
    if len(destinations) != len(symlinks):
        for guest in symlinks:
            kinds[guest] = 'other'
    else:
        for guest, dest in zip(symlinks, destinations):
            kinds[guest] = 'symlink:' + dest
    for guest in guests:
        kinds.setdefault(guest, 'absent')
    return kinds, proc.stderr


TYPE = re.compile(r'Type:\s*(\w+)')
LINK = re.compile(r'Fast link dest:\s*"([^"]+)"')


def kind(image, guest):
    """Return ('absent'|'regular'|'directory'|'symlink:<dest>'|'other') for a path.

    Android images often make `/default.prop` a symlink to
    `/system/etc/prop.default`; treating that as a regular file makes `dump`
    fail, so the kind is inspected before anything is read.
    """
    out = debug(image, 'stat ' + guest).stdout
    if 'Inode:' not in out:
        return 'absent'
    match = TYPE.search(out)
    if not match:
        return 'other'
    found = match.group(1)
    if found == 'symlink':
        link = LINK.search(out)
        return 'symlink:' + (link.group(1) if link else '')
    return found


def exists(image, guest):
    return kind(image, guest) != 'absent'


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
    resolved, missing = [], []
    for name, image, mapping in plan:
        # One stat batch per image: a multi-hundred-megabyte image can be slow to
        # open, so probing every candidate path separately is wasteful and fragile.
        candidates_all = [guest for candidates, _ in mapping.values() for guest in candidates]
        observed, _ = probe(image, candidates_all)
        for relative, (candidates, required) in mapping.items():
            chosen = None
            for guest in candidates:
                found = observed.get(guest, 'absent')
                if found == 'regular':
                    chosen = (guest, None)
                    break
                if found.startswith('symlink:') and found[len('symlink:'):]:
                    # Follow one in-image symlink; do not guess further hops.
                    dest = found[len('symlink:'):]
                    if not dest.startswith('/'):
                        dest = str(Path(guest).parent / dest)
                    if observed.get(dest) is None:
                        observed.update(probe(image, [dest])[0])
                    if observed.get(dest) == 'regular':
                        chosen = (dest, guest)
                        break
            if chosen is None:
                missing.append({'image': name, 'overlay': relative,
                                'candidates': list(candidates), 'required': required})
                continue
            resolved.append((name, image, relative, chosen[0], chosen[1]))
    required_missing = [item for item in missing if item['required']]
    if required_missing:
        detail = ', '.join(f"{item['image']}:{item['overlay']}" for item in required_missing)
        raise ValueError('required guest files absent: ' + detail)
    root.mkdir(parents=False)
    written = []
    for name, image, relative, guest, via in resolved:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        result = debug(image, f'dump {guest} {target}')
        if not target.is_file() or not target.read_bytes():
            if target.exists():
                target.unlink()
            raise ValueError(f'debugfs could not dump {guest} from {image}: {result.stderr.strip()}')
        written.append({'overlay': relative, 'guest': guest, 'image': name,
                        'via_symlink': via, 'bytes': target.stat().st_size})
    report = {'schema': 1, 'overlay_root': str(root), 'files': written,
              'absent': [f"{item['image']}:{item['overlay']}" for item in missing],
              'absent_candidates': missing, 'required_absent': [],
              'layout': 'probed: image-rooted or Android-rooted (/system, /vendor) images',
              'notice_present': any(f['overlay'] == 'system/etc/NOTICE.html.gz' for f in written),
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
