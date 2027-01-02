#!/usr/bin/env python3
"""Symbolize the guest RIPs that the engine reports when a vCPU misses its deadline.

The engine prints, per stalled vCPU:
    LAPIC CPU<n> run deadline exceeded; RIP=0x<rip> flags=0x<flags>
Before that line the engine prints 64 stack words per stalled vCPU:
    LAPIC_STACK cpu=<n> slot=<k> rsp=0x<rsp> value=0x<qword>   (or ... untranslated)
Kernel-text values are named as nearest preceding symbol; a data pointer that
happens to fall in text can be named too, so read the offset with that in mind.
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
STACK_WORD = re.compile(r'LAPIC_STACK cpu=(\d+) slot=(\d+) rsp=0x[0-9a-fA-F]+ value=0x([0-9a-fA-F]+)')
STACK_UNTRANSLATED = re.compile(r'LAPIC_STACK cpu=(\d+) slot=(\d+) rsp=0x[0-9a-fA-F]+ untranslated')
LAST_EXIT = re.compile(r'VCPU_LAST_EXIT cpu=\d+ .*')
STACK_SUMMARY = re.compile(r'LAPIC_STACK_SUMMARY cpu=\d+ .*')
EXIT_HISTOGRAM = re.compile(r'EXIT_HISTOGRAM cpu=\d+ .*')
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


def collect_stack(paths):
    """Per CPU: {slot: value} for the stack words, and the count of untranslated slots.

    Files can repeat the same words (stderr and a copy); the slot key dedupes them."""
    words = collections.defaultdict(dict)
    untranslated = collections.Counter()
    for path in paths:
        try:
            text = pathlib.Path(path).read_text(errors='replace')
        except OSError:
            continue
        for match in STACK_WORD.finditer(text):
            words[int(match.group(1))][int(match.group(2))] = int(match.group(3), 16)
        for match in STACK_UNTRANSLATED.finditer(text):
            untranslated[(int(match.group(1)), int(match.group(2)))] = 1
    missing = collections.Counter()
    for (cpu, slot) in untranslated:
        if slot not in words.get(cpu, {}):
            missing[cpu] += 1
    return words, missing


def stack_lines(words, missing, symbols):
    lines = []
    for cpu in sorted(set(words) | set(missing)):
        slots = words.get(cpu, {})
        text = sorted((slot, value) for slot, value in slots.items() if value >= KERNEL_TEXT_MIN)
        lines.append(f'STACK cpu={cpu} words={len(slots)} untranslated={missing.get(cpu, 0)} kernel_text={len(text)}')
        for slot, value in text:
            lines.append(f'STACK_TEXT cpu={cpu} slot={slot} value=0x{value:x} symbol={symbolize(value, symbols)}')
    return lines


def report(counts, symbols, map_state, words=None, missing=None, summaries=()):
    total = sum(counts.values())
    lines = list(summaries)
    lines.append(f'DEADLINE_EVENTS total={total} unique={len(counts)} system_map={map_state}')
    for (cpu, rip), count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        lines.append(f'RIP cpu={cpu} rip=0x{rip:x} count={count} symbol={symbolize(rip, symbols)}')
    if words or missing:
        lines.extend(stack_lines(words, missing or {}, symbols))
    return lines


def summary_lines(paths):
    """Last-exit line per vCPU, the stack summary and the exit histogram, first in
    the report so the notice cap cannot cut them. Duplicates (stderr and a copy)
    are dropped."""
    seen = []
    for path in paths:
        try:
            text = pathlib.Path(path).read_text(errors='replace')
        except OSError:
            continue
        for pattern in (LAST_EXIT, STACK_SUMMARY, EXIT_HISTOGRAM):
            for match in pattern.finditer(text):
                if match.group(0) not in seen:
                    seen.append(match.group(0))
    return seen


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
    words, missing = collect_stack(files)
    lines = report(collect(files), symbols, map_state, words, missing, summary_lines(files))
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
