"""Offline call-site audit of the exact staged gralloc ELF; not runtime tracing."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess

EXPECTED = 'ea2d08e2b72d36fb21c621b5938d4453d771252fa011822388c69c78e7e56642'


def call_context(text):
    lines = text.splitlines()
    symbols = re.compile(r'<(?:open(?:64|at|at64)?|__open_2|drmOpenByFB|drmSetMaster|'
                         r'drmDropMaster|gbm_create_device)(?:@plt)?>', re.I)
    selected = set()
    for index, line in enumerate(lines):
        if re.search(r'\bcallq?\b', line) and symbols.search(line):
            selected.update(range(max(0, index - 10), min(len(lines), index + 8)))
    return '\n'.join(lines[i][:500] for i in sorted(selected))[:18000] or 'no matching direct PLT call sites captured'


def audit(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != EXPECTED:
        raise ValueError('unexpected gralloc ELF fingerprint')
    process = subprocess.run(['objdump', '-d', '-C', str(path)], capture_output=True, text=True,
                             timeout=180, check=True)
    return 'Pinned gralloc ELF SHA256=' + EXPECTED + '\n' + call_context(process.stdout) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--elf', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(audit(args.elf))


if __name__ == '__main__':
    main()
