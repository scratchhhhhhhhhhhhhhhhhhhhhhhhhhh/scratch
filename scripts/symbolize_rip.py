#!/usr/bin/env python3
"""Symbolize the guest RIPs that the engine reports when a vCPU misses its deadline.

The engine prints, per stalled vCPU:
    LAPIC CPU<n> run deadline exceeded; RIP=0x<rip> flags=0x<flags>
The engine does not read any symbol table. This script maps each RIP through the
guest kernel's System.map (same build as the booted kernel) and reports the
function and offset. RIPs below the kernel text range are reported as user/unmapped.

Usage:
    symbolize_rip.py SYSTEM_MAP OUT_TEXT [--notice] FILE...

It never fails the calling job: a missing map or unreadable file only drops detail.
"""
import bisect
import collections
import pathlib
import re
import sys

DEADLINE = re.compile(r'LAPIC CPU(\d+) run deadline exceeded; RIP=0x([0-9a-fA-F]+)')
KERNEL_TEXT_MIN = 0xFFFFFFFF80000000
NOTICE_LIMIT = 3000


def load_system_map(path):
    """Return sorted (address, name) pairs for text symbols; empty if unreadable."""
    symbols = []
    try:
        text = pathlib.Path(path).read_text(errors='replace')
    except OSError:
        return symbols
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 3:
            continue
        address, kind, name = parts
        if kind not in ('t', 'T', 'W', 'w'):
            continue
        try:
            symbols.append((int(address, 16), name))
        except ValueError:
            continue
    symbols.sort()
    return symbols


def symbolize(rip, symbols):
    if rip < KERNEL_TEXT_MIN:
        return 'user-or-unmapped'
    if not symbols:
        return 'no-system-map'
    index = bisect.bisect_right([address for address, _ in symbols], rip) - 1
    if index < 0:
        return 'before-first-symbol'
    address, name = symbols[index]
    return f'{name}+0x{rip - address:x}'


def collect(paths):
    """Count (cpu, rip) deadline events across the given files."""
    counts = collections.Counter()
    for path in paths:
        try:
            text = pathlib.Path(path).read_text(errors='replace')
        except OSError:
            continue
        for match in DEADLINE.finditer(text):
            counts[(int(match.group(1)), int(match.group(2), 16))] += 1
    return counts


def report(counts, symbols, map_state):
    total = sum(counts.values())
    lines = [f'DEADLINE_EVENTS total={total} unique={len(counts)} system_map={map_state}']
    for (cpu, rip), count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        lines.append(f'RIP cpu={cpu} rip=0x{rip:x} count={count} symbol={symbolize(rip, symbols)}')
    return lines


def escape(text):
    return text.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')


def main(argv):
    notice = '--notice' in argv
    args = [a for a in argv if a != '--notice']
    if len(args) < 2:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        return 0
    system_map, out_text, files = args[0], args[1], args[2:]
    symbols = load_system_map(system_map)
    map_state = 'present' if symbols else 'missing'
    lines = report(collect(files), symbols, map_state)
    body = '\n'.join(lines) + '\n'
    try:
        pathlib.Path(out_text).write_text(body)
    except OSError:
        pass
    print(body, end='')
    if notice:
        print('::notice::APIC_RIP_SYMBOLS=' + escape(body)[:NOTICE_LIMIT], flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
