"""Extract bounded, unmodified crash context from a captured Android serial log.

Serial output may omit logcat, tombstone files, and symbols. Matches are evidence
of the recorded lines only, not proof of an individual root cause.
"""
import argparse
import json
from pathlib import Path
import re

PATTERNS = {
    'composer_first_start': r"starting service 'vendor\.hwcomposer[^']*'",
    'composer_signal': r"Service 'vendor\.hwcomposer[^']*'.*received signal",
    'surfaceflinger_signal': r"Service 'surfaceflinger'.*(?:received signal|exited)",
    'fatal_signal': r'(?i)fatal signal|signal [0-9]+ \(SIG(?:SEGV|ABRT)\)|abort message',
    'backtrace': r'(?i)(?:backtrace:|^\s*#[0-9][0-9]\s+pc\s+|tombstone)',
    'wayland': r'(?i)wayland|wl_display|XDG_RUNTIME_DIR',
    'graphics_failure': r'(?i)(?:hwcomposer|surfaceflinger|gralloc|composer|EGL|GLES|/dev/dri).*(?:error|fail|denied|signal|cannot|unable|segfault)',
    'selinux_denial': r'(?i)avc:.*denied|selinux.*denied|permission denied',
    'bpfloader': r"(?i)\bbpfloader\b",
}


def analyze(text, context=4, limit=4):
    if not 0 <= context <= 50 or not 1 <= limit <= 100:
        raise ValueError('invalid bounds')
    lines = text.splitlines()
    output = {}
    for name, pattern in PATTERNS.items():
        matches = [i for i, line in enumerate(lines) if re.search(pattern, line)]
        samples = []
        for i in matches[:limit]:
            lo, hi = max(0, i-context), min(len(lines), i+context+1)
            samples.append({'line': i+1, 'excerpt': '\n'.join(lines[lo:hi])})
        output[name] = {'matches': len(matches), 'samples': samples}
    return {'schema': 1, 'scope': 'serial log only; missing matches do not rule out logcat or tombstone evidence',
            'line_count': len(lines), 'categories': output}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('serial', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    result = analyze(args.serial.read_text(encoding='utf-8', errors='replace'))
    with args.output.open('x', encoding='utf-8') as out:
        json.dump(result, out, indent=2)
        out.write('\n')
    for category, item in result['categories'].items():
        text = (f"matches={item['matches']}\n" + '\n---\n'.join(
            f"line {x['line']}:\n{x['excerpt']}" for x in item['samples'][:2]))[-6000:]
        text = text.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
        print(f'::notice::CRASH_CONTEXT_{category.upper()}={text}', flush=True)


if __name__ == '__main__':
    main()
