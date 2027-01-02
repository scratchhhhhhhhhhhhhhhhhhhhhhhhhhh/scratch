#!/usr/bin/env python3
"""Surface the serial lines that name a fatal signal or a SurfaceFlinger restart.

Run on the decoded serial log of a boot (waydroid-*.log) in CI. The guest sets
print-fatal-signals=1 and init logs service exits to the kernel log, so both
kinds of line exist only on the serial console; the /data inspector never sees
them. Output is evidence of the recorded lines only, not a root cause.

    serial_priority.py [--notice] [--limit N] FILE...

Known probe output is still flagged: guest/guest-os/tools/vm_init.c runs four
NEXUS_CHILD_CASE children that exec /system/bin/init directly (init-default,
init-64mib, init-noarg, init-late). Each one segfaults in linker64 at the same
offset (+0xb0ab4, fault address 0x86), so four FATAL lines named "init[N]" are
that probe, not a service fault.

Each matching line prints as `SERIAL_PRIORITY <uptime> <kind> <text>`, in
serial order, with kind FATAL (kernel fatal signal or fault) or SERVICE (init
service exit, signal, or restart). With --notice, lines go out as annotations,
at most 8 per step, so the step's notice budget is not spent.
"""
import re
import sys

FATAL = re.compile(r'(?i)potentially unexpected fatal signal|potentially hazardous fatal signal|'
                   r'segfault at [0-9a-f]+|trap invalid opcode|general protection fault')
SERVICE = re.compile(r"Service '[^']+'.*(?:received signal|exited with status|exited|restarting)|"
                     r"Sending signal [0-9]+ to service|critical process '[^']+' exited")
UPTIME = re.compile(r'^\[\s*([0-9]+\.[0-9]+)\]')
NOTICE_LIMIT = 3800
NOTICE_LINES = 8


def classify(line):
    if FATAL.search(line):
        return 'FATAL'
    if SERVICE.search(line):
        return 'SERVICE'
    return None


def scan(lines, limit=60):
    """Return (kept, total): the first `limit` matches with their uptime and kind."""
    kept, total = [], 0
    for line in lines:
        kind = classify(line)
        if kind is None:
            continue
        total += 1
        if len(kept) < limit:
            match = UPTIME.match(line)
            uptime = match.group(1) if match else '-'
            kept.append(f'SERIAL_PRIORITY {uptime} {kind} {line.strip()[:220]}')
    return kept, total


def main(argv):
    notice = '--notice' in argv
    limit = 60
    args = []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token == '--notice':
            pass
        elif token == '--limit':
            i += 1
            limit = int(argv[i])
            if not 1 <= limit <= 500:
                raise SystemExit('--limit must be 1..500')
        else:
            args.append(token)
        i += 1
    lines = []
    for path in args:
        with open(path, encoding='utf-8', errors='replace') as handle:
            lines.extend(handle.read().splitlines())
    kept, total = scan(lines, limit)
    if total == 0:
        kept = ['SERIAL_PRIORITY none no fatal-signal or service-exit line in the serial log']
    if notice:
        for line in kept[:NOTICE_LINES]:
            print('::notice::' + line[:NOTICE_LIMIT], flush=True)
        if total > NOTICE_LINES:
            print(f'::notice::SERIAL_PRIORITY more={total - NOTICE_LINES} (total matches {total})', flush=True)
    else:
        for line in kept:
            print(line)
        if total > len(kept):
            print(f'SERIAL_PRIORITY more={total - len(kept)} (total matches {total})')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
