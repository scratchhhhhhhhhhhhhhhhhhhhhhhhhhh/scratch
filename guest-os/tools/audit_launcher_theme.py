"""Audit exact staged launcher theme resources; does not apply an overlay."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


def select_theme_blocks(text):
    lines = text.splitlines()
    header = re.compile(r'^\s*resource\s+0x[0-9a-f]+\s+', re.I)
    match = re.compile(r':style/(?:BaseLauncherTheme|LauncherTheme(?:\.[A-Za-z0-9_]+)*)\b', re.I)
    starts = [index for index, line in enumerate(lines) if header.search(line)]
    blocks = []
    for number, start in enumerate(starts):
        end = starts[number + 1] if number + 1 < len(starts) else len(lines)
        if match.search(lines[start]):
            blocks.append('\n'.join(line[:400] for line in lines[start:min(end, start + 80)]))
    return '\n'.join(blocks)[:24000]


def audit(apk, aapt):
    contents = subprocess.run([str(aapt), 'dump', '--values', 'resources', str(apk)],
                              capture_output=True, text=True, errors='replace', timeout=180, check=True)
    return {'apk_sha256': hashlib.sha256(apk.read_bytes()).hexdigest(),
            'theme_resources': select_theme_blocks(contents.stdout),
            'note': 'Static resources only; effective runtime theme and overlay eligibility are unverified.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apk', type=Path, required=True)
    parser.add_argument('--aapt', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = audit(args.apk, args.aapt)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print('::notice::LAUNCHER_THEME_AUDIT_SHA256=' + report['apk_sha256'], flush=True)


if __name__ == '__main__':
    main()
