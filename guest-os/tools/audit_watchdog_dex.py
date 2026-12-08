"""Inspect the exact watchdog instruction sites in the staged diagnostic image.

This is an offline audit, not a timeout patch or proof of runtime behavior.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile


def audit(image, dexdump):
    with tempfile.TemporaryDirectory(prefix='watchdog-audit-') as td:
        tmp = Path(td)
        jar = tmp / 'services.jar'
        for path in ('/system/framework/services.jar', '/framework/services.jar'):
            subprocess.run(['debugfs', '-R', f'dump {path} {jar}', str(image)],
                           capture_output=True, text=True, timeout=120, check=True)
            if jar.is_file() and jar.stat().st_size:
                break
        if not jar.is_file() or not jar.stat().st_size:
            raise ValueError('services.jar not found')
        classes = []
        with zipfile.ZipFile(jar) as archive:
            for name in archive.namelist():
                if not re.fullmatch(r'classes(?:\d+)?\.dex', name):
                    continue
                dex = tmp / name
                dex.write_bytes(archive.read(name))
                p = subprocess.run([str(dexdump), '-d', str(dex)], capture_output=True,
                                   text=True, errors='replace', timeout=300, check=True)
                for section in re.split(r'(?=^Class #\d+\s*-)', p.stdout, flags=re.M):
                    if "Class descriptor  : 'Lcom/android/server/Watchdog;'" not in section:
                        continue
                    matches = []
                    for line in section.splitlines():
                        if re.search(r'const-wide(?:/16|/32)? .*#(?:long )?(?:60000|30000)|'
                                     r'const-wide(?:/16|/32)? .*#(?:long )?0x(?:ea60|7530)', line, re.I):
                            matches.append(line.strip())
                    classes.append({'dex': name, 'literal_sites': matches,
                                    'class_size': len(section)})
        if len(classes) != 1:
            raise ValueError('expected one Watchdog class; found ' + str(len(classes)))
        return classes[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--dexdump', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = audit(args.image, args.dexdump)
    args.output.write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    main()
