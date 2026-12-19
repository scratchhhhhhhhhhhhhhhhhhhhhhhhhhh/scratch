"""Compare original and staged /system/apex file contents without mounting.

Audits directory entries, regular-file bytes and symlink targets. This is not
an AVB, file metadata, SELinux label or runtime APEX verification.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import shutil
import tempfile


def inventory(root):
    root = Path(root)
    result = {}
    def visit(folder):
        for p in sorted(folder.iterdir()):
            rel = p.relative_to(root).as_posix()
            mode = p.lstat().st_mode
            if stat.S_ISLNK(mode):
                result[rel] = {'type': 'symlink', 'target': os.readlink(p)}
            elif stat.S_ISDIR(mode):
                result[rel] = {'type': 'directory'}
                visit(p)
            elif stat.S_ISREG(mode):
                digest = hashlib.sha256()
                with p.open('rb') as f:
                    for block in iter(lambda: f.read(1024 * 1024), b''):
                        digest.update(block)
                result[rel] = {'type': 'file', 'size': p.stat().st_size, 'sha256': digest.hexdigest()}
            else:
                raise ValueError('unexpected APEX filesystem entry: ' + rel)
    if not root.is_dir() or root.is_symlink():
        raise ValueError('APEX extraction missing or not a directory')
    visit(root)
    if not result or not any(x['type'] == 'file' for x in result.values()):
        raise ValueError('APEX tree has no files')
    return result


def extract(image, destination):
    destination.mkdir()
    proc = subprocess.run([shutil.which('debugfs') or '/usr/sbin/debugfs', '-R', f'rdump /system/apex {destination}', str(image)],
                          capture_output=True, text=True, timeout=900)
    if proc.returncode or any(word in (proc.stdout + proc.stderr).lower() for word in
                              ('not found', 'error', 'failed', 'no space', 'permission denied')):
        raise ValueError('cannot extract APEX tree: ' + (proc.stdout + proc.stderr)[-3000:])
    return destination / 'apex'


def audit(source, staged):
    with tempfile.TemporaryDirectory(prefix='apex-comparison-') as tmp:
        root = Path(tmp)
        a = inventory(extract(source, root / 'source'))
        b = inventory(extract(staged, root / 'staged'))
        differences = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        if differences:
            raise ValueError('APEX content differs from source: ' + ', '.join(differences[:25]))
        return {'source': str(source), 'staged': str(staged), 'matching_entries': len(a),
                'matching_files': sum(x['type'] == 'file' for x in a.values()),
                'sha256_inventory': hashlib.sha256(json.dumps(a, sort_keys=True).encode()).hexdigest(),
                'scope': 'entry names, symlink targets and file bytes only; no metadata, AVB or runtime verification'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', required=True, type=Path)
    p.add_argument('--staged', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    args = p.parse_args()
    args.output.write_text(json.dumps(audit(args.source, args.staged), indent=2) + '\n')


if __name__ == '__main__':
    main()
