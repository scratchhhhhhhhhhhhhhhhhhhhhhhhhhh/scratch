"""Inspect tombstones from an exported disposable ext4 data partition, offline.

No mounting, filesystem repair, or guest code execution. An unclean filesystem
may hide journaled files. Run only on the intentionally disposable CI image:
tombstones can contain sensitive process data on real devices.
"""
import argparse
import gzip
from pathlib import Path
import re
import subprocess

MAX_IMAGE = 2 * 1024**3
MAX_TOMBSTONES = 32
MAX_FILE = 4 * 1024**2


def parse_listing(text):
    files = []
    for line in text.splitlines():
        parts = line.split('/')
        if len(parts) < 7:
            continue
        _, inode, mode, _uid, _gid, name, size = parts[:7]
        if (inode.isdigit() and re.fullmatch(r'100[0-7]{3}', mode)
                and re.fullmatch(r'tombstone_[0-9]{2}(?:\.txt)?', name)
                and size.isdigit() and 0 < int(size) <= MAX_FILE):
            files.append(name)
    return sorted(set(files))[:MAX_TOMBSTONES]


def command(image, statement):
    return subprocess.run(['debugfs', '-R', statement, str(image)], capture_output=True, text=True, timeout=60, check=True)


def inspect(source, output):
    output.mkdir(exist_ok=False)
    image = output/'data.raw'
    size = 0
    with gzip.open(source, 'rb') as src, image.open('xb') as dst:
        while chunk := src.read(1024*1024):
            size += len(chunk)
            if size > MAX_IMAGE: raise ValueError('decompressed partition exceeds bound')
            dst.write(chunk)
    with image.open('rb') as f:
        f.seek(1080)
        if f.read(2) != b'\x53\xef': raise ValueError('snapshot is not ext filesystem')
    listing = command(image, 'ls -p /tombstones')
    names = parse_listing(listing.stdout)
    print('::notice::TOMBSTONE_LISTING=' + listing.stdout[-3000:].replace('%','%25').replace('\n','%0A'), flush=True)
    if listing.stderr: print('debugfs:', listing.stderr[-2000:], flush=True)
    reports = output/'tombstones'; reports.mkdir()
    for name in names:
        dest = reports/name
        proc = command(image, f'dump /tombstones/{name} {dest}')
        if not dest.is_file() or dest.stat().st_size > MAX_FILE:
            raise ValueError('debugfs did not produce expected bounded tombstone')
        text = dest.read_text(encoding='utf-8', errors='replace')
        summary = '\n'.join(line for line in text.splitlines() if re.search(r'^(?:Cmdline:|pid:|signal |Abort message:)',line))[:2000]
        escaped_summary = summary.replace('%','%25').replace('\r','%0D').replace('\n','%0A')
        print(f'::notice::TOMBSTONE_SUMMARY_{name}={escaped_summary}', flush=True)
        header = text.split('backtrace:', 1)[0]
        if re.search(r'(?i)>>>\s*(?:/system/bin/surfaceflinger|/vendor/bin/hw/android\.hardware\.graphics\.composer[^ ]*)\s*<<<', header):
            lines = text.splitlines()
            headline = '\n'.join(lines[:100])[-9000:]
            escaped = headline.replace('%','%25').replace('\r','%0D').replace('\n','%0A')
            print(f'::notice::COMPOSER_TOMBSTONE_{name}={escaped}', flush=True)
        if proc.stderr: print('debugfs:', proc.stderr[-2000:], flush=True)
    print(f'::notice::TOMBSTONE_FILES={len(names)}; fs was read without journal replay', flush=True)
    diag = output/'graphics-diag.log'
    command(image, f'dump /nexus-graphics-diag.log {diag}')
    if diag.is_file():
        if diag.stat().st_size > 4*1024**2: raise ValueError('oversized diagnostic log')
        lines=diag.read_text(encoding='utf-8', errors='replace').splitlines()
        for tag, pattern in {
            'properties':r'NEXUS_PROPERTY|/dev/dri:|card0|renderD128|/dev/input|/dev/binder|/dev/ashmem',
            'composer':r'(?i)hwcomposer|surfaceflinger|drmhwc|gralloc|composer|EGL|swiftshader',
            'zygote':r'(?i)zygote|fatal exception|icu.*(?:error|fail)|abort message|fatal signal',
        }.items():
            matches=[line for line in lines if re.search(pattern,line)]
            text='\n'.join(matches[:35])[:8000]
            print(f'::notice::GUEST_DIAG_{tag.upper()}='+text.replace('%','%25').replace('\r','%0D').replace('\n','%0A'),flush=True)
    else:
        print('::notice::GUEST_DIAG_UNAVAILABLE (not recorded or journal not replayed)',flush=True)
    image.unlink()
    return names


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('snapshot', type=Path); p.add_argument('output', type=Path)
    args = p.parse_args(); inspect(args.snapshot, args.output)


if __name__ == '__main__': main()
