"""Find completed mapping syscalls covering an address in a bounded strace.

The trace starts after attach, follows threads, may miss interrupted/resumed
calls, and by itself cannot identify logical buffer ownership.
"""
import re

MMAP = re.compile(r'\bmmap\([^,]*,\s*(\d+),.*\)\s*=\s*(0x[0-9a-f]+)\s*$')
MUNMAP = re.compile(r'\bmunmap\((0x[0-9a-f]+),\s*(\d+)\)\s*=\s*0\s*$')
MREMAP = re.compile(r'\bmremap\(')


def inspect(text, address):
    if not isinstance(address, int) or address < 0:
        raise ValueError('invalid address')
    matches, count, unfinished, remaps = [], 0, 0, 0
    for line in text.splitlines():
        if 'mmap(' in line or 'munmap(' in line or MREMAP.search(line):
            count += 1
        if '<unfinished ...>' in line or '<... ' in line:
            unfinished += 1
        if MREMAP.search(line):
            remaps += 1
        mm = MMAP.search(line)
        mu = MUNMAP.search(line)
        if mm:
            start, size = int(mm[2], 16), int(mm[1])
        elif mu:
            start, size = int(mu[1], 16), int(mu[2])
        else:
            continue
        if start <= address < start + size:
            matches.append(line[:500])
    return (f'address=0x{address:x} syscall_lines={count} overlapping_completed_mmap_munmap={len(matches)} '
            f'unfinished_or_resumed_lines={unfinished} mremap_lines={remaps}\n' +
            '\n'.join(matches[-20:]) + '\n'
            'Attach was late; incomplete/resumed calls and mremap are not reconstructed. No match does not prove mapping history or ownership.')
