#!/usr/bin/env python3
"""Read-only inspection of the disposable /data partition from a boot snapshot.

Evidence collection only. The image is opened with debugfs in read-only mode
(never mounted, repaired or written). The files the Watchdog and framework
leave behind are copied out and hashed, and key lines are extracted for the
CI log. Absence of a file is recorded as absence, not as a finding.

Inputs:
  --input FILE        gzip of a raw partition (the harness's waydroid-data.img.gz)
                      or a raw partition image
  --zlag FILE --partition N
                      validation only: slice partition N out of a ZLAG base disk

Outputs in --out-dir: inspection.json (self-report), inspection-key.txt (the
text that is also emitted as GZ_INSPECT_<n> notices), files/ (copied evidence).
"""
import argparse
import base64
import collections
import gzip
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

SECTOR = 512
ZLAG_HEADER = 64
EXT4_SUPER_OFFSET = 1024 + 56
EXT4_MAGIC = 0xEF53
MAX_PARTITION = 2 * 1024**3
MAX_FILE = 64 * 1024 * 1024
MAX_TOTAL = 256 * 1024 * 1024
KEY_LIMIT = 160 * 1024
NOTICE_CHUNK = 3800
NOTICE_LIMIT = 10
# Order matters: the Watchdog's own dump is the most valuable thing here.
# /data root and /local/tmp hold the guest's own nexus-* files (written by the
# boot scripts straight to disk, so they survive a dead serial console).
ROOT_TARGETS = ('/', '/local/tmp')
# Timeline and trigger files are read in full (line caps below) and come first in
# the key text: they order the composer probe, SurfaceFlinger publish, and the
# system_server block. The gzip in the annotations keeps the larger key affordable.
# nexus-sf-gate.log: every TICK line (TICK carries no NEXUS_ tag, so the match
# path would drop it).
# nexus-parse-check.log: the device's own mksh parse status per diagnostic script.
# nexus-perm-dump.log: /dev/dri ownership and the DRM clients table, twice per boot
# (its dri and clients lines carry no NEXUS_ tag).
FULL_NEXUS = {'nexus-sf-gate.log': 200, 'nexus-parse-check.log': 40, 'nexus-perm-dump.log': 160,
              'nexus-guard-logcat.log': 160, 'nexus-watchdog-trigger.log': 120}
TARGETS = ('/', '/local/tmp', '/anr', '/system/dropbox', '/tombstones', '/misc/logd')
ANR_PATTERN = re.compile(r'WATCHDOG|Blocked in|^"main"|Watchdog|ANR in|am_anr')
# The guest's Watchdog-related logs are read in full; the rest only as tails,
# so the Watchdog's own evidence is never pushed out of the key text.
WATCH_NEXUS = ('nexus-watchdog-trigger.log', 'nexus-watchdog-dump.tmp', 'nexus-watchdog-match.tmp',
               'nexus-stack-sampler.log', 'nexus-server-lifecycle.log')
NEXUS_PATTERN = re.compile(r'WATCHDOG|Blocked|SIGQUIT|SIGKILL|NEXUS_|system_server|tid=|sysrq|sampler|stack|'
                           r'SurfaceFlinger|servicemanager|segfault|SIGSEGV|SIGABRT|gralloc|hwcomposer|'
                           r'Lights|getService|died|Fatal|fault', re.IGNORECASE)
DROPBOX_PATTERN = re.compile(r'WATCHDOG|ANR|crash|SYSTEM_SERVER', re.IGNORECASE)


class ToolMissing(RuntimeError):
    pass


# debugfs lives in /usr/sbin on Debian and Ubuntu, which a plain PATH lookup
# can miss. PATH is tried first so a test (or an override) can shadow the tool.
DEBUGFS_CANDIDATES = ('debugfs', '/usr/sbin/debugfs', '/sbin/debugfs')


def debugfs_path():
    for candidate in DEBUGFS_CANDIDATES:
        if os.path.isabs(candidate):
            if os.access(candidate, os.X_OK):
                return candidate
        else:
            found = shutil.which(candidate)
            if found:
                return found
    raise ToolMissing('debugfs not installed (e2fsprogs)')


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def partition_from_zlag(zlag, partition, dest):
    """Copy MBR partition N out of a ZLAG base disk. Read-only on the source."""
    if not 1 <= partition <= 4:
        raise ValueError('partition must be 1-4')
    zlag = Path(zlag)
    with zlag.open('rb') as src:
        header = src.read(ZLAG_HEADER)
        if len(header) != ZLAG_HEADER or header[:8] != b'ZLAGIMG\0':
            raise ValueError('not a ZLAG image')
        if struct.unpack_from('<III', header, 8) != (1, 64, SECTOR):
            raise ValueError('unsupported ZLAG header')
        if zlib.crc32(header[:60]) & 0xffffffff != struct.unpack_from('<I', header, 60)[0]:
            raise ValueError('ZLAG header checksum mismatch')
        disk_bytes = struct.unpack_from('<Q', header, 24)[0]
        if not disk_bytes or disk_bytes % SECTOR or zlag.stat().st_size != ZLAG_HEADER + disk_bytes:
            raise ValueError('ZLAG length does not match its header')
        mbr = src.read(SECTOR)
        if len(mbr) != SECTOR or mbr[510:] != b'\x55\xaa':
            raise ValueError('invalid MBR')
        entry = mbr[446 + (partition - 1) * 16:462 + (partition - 1) * 16]
        start, sectors = struct.unpack_from('<II', entry, 8)
        if entry[4] != 0x83 or not start or not sectors:
            raise ValueError('partition is not a Linux partition')
        if sectors * SECTOR > MAX_PARTITION or (start + sectors) * SECTOR > disk_bytes:
            raise ValueError('partition outside disk or oversized')
        src.seek(ZLAG_HEADER + start * SECTOR)
        left = sectors * SECTOR
        with Path(dest).open('xb') as out:
            while left:
                block = src.read(min(left, 1024 * 1024))
                if not block:
                    raise ValueError('truncated base disk')
                out.write(block)
                left -= len(block)
    return {'partition': partition, 'start_sector': start, 'sectors': sectors}


def gunzip_to(src, dest):
    total = 0
    with gzip.open(src, 'rb') as fh, Path(dest).open('xb') as out:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            total += len(block)
            if total > MAX_PARTITION:
                raise ValueError('partition larger than 2 GiB')
            out.write(block)
    return total


def is_ext4(raw):
    with open(raw, 'rb') as fh:
        fh.seek(EXT4_SUPER_OFFSET)
        magic = fh.read(2)
    return len(magic) == 2 and struct.unpack('<H', magic)[0] == EXT4_MAGIC


# A VM killed mid-write leaves bitmap checksums that do not match. Plain debugfs
# then refuses the whole image ("Filesystem not open"), and the evidence is lost
# even though most of the data is intact. `-c` (catastrophic) reads past those
# checksums; it is still read-only. Every call falls back to it on these markers.
CHECKSUM_MARKERS = ('checksum does not match', 'Filesystem not open')
# Commands that needed the catastrophic fallback in this run, for the report.
DEBUGFS_FALLBACKS = []


def _debugfs_once(raw, command, catastrophic):
    exe = debugfs_path()
    argv = [exe] + (['-c'] if catastrophic else []) + ['-R', command, str(raw)]
    try:
        done = subprocess.run(argv, capture_output=True, timeout=300)
    except FileNotFoundError as exc:
        raise ToolMissing('debugfs not installed (e2fsprogs)') from exc
    except subprocess.TimeoutExpired:
        return 124, b'', 'debugfs timed out'
    return done.returncode, done.stdout, done.stderr.decode(errors='replace')


def run_debugfs(raw, command):
    code, out, err = _debugfs_once(raw, command, catastrophic=False)
    if not any(marker in err for marker in CHECKSUM_MARKERS):
        return code, out, err
    code, out, fallback_err = _debugfs_once(raw, command, catastrophic=True)
    DEBUGFS_FALLBACKS.append(command)
    # Keep the first refusal: it is the evidence that the fallback was needed.
    return code, out, f'{fallback_err} [plain debugfs: {err.strip()[:200]!r}]'


def parse_ls(text):
    """Parse `debugfs -R 'ls -p DIR'`: /inode/mode/uid/gid/name/size/."""
    entries = []
    for line in text.splitlines():
        parts = line.split('/')
        if len(parts) < 8 or parts[0] != '':
            continue
        name = parts[5]
        if name in ('', '.', '..'):
            continue
        try:
            mode = int(parts[2], 8)
            # debugfs prints the size for files only; a directory's field is
            # empty, and that is a valid entry, not a malformed line.
            size = int(parts[6]) if parts[6].strip() else 0
        except ValueError:
            continue
        kind = 'file' if mode & 0o170000 == 0o100000 else 'dir' if mode & 0o170000 == 0o040000 else 'other'
        entries.append({'inode': parts[1], 'type': kind, 'name': name, 'size': size})
    return entries


def list_dir(raw, path):
    """Entries of a directory, or None when the directory does not exist."""
    code, out, err = run_debugfs(raw, f'ls -p {path}')
    if 'not found' in err.lower() or 'not a directory' in err.lower():
        return None
    if code != 0:
        raise RuntimeError(f'ls {path} rc={code}: {err.strip()[:200]}')
    return parse_ls(out.decode(errors='replace'))


def dump_file(raw, path, dest):
    code, _, err = run_debugfs(raw, f'dump {path} {dest}')
    return code == 0 and Path(dest).is_file() and 'error' not in err.lower()


def key_lines_for(name, data):
    text = data.decode(errors='replace')
    if name.endswith('.gz'):
        try:
            text = gzip.decompress(data).decode(errors='replace')
        except (OSError, EOFError, zlib.error):
            pass
    return text.splitlines()


def target_dest(target):
    return target.strip('/').replace('/', '_') or 'root'


def wanted(target, name):
    """Root and /local/tmp are scanned only for the guest's own nexus-* logs."""
    if target in ROOT_TARGETS:
        return name.startswith('nexus-')
    return True


def anr_key_lines(name, lines):
    """Watchdog and ANR dumps: the matching lines, and the main thread's block."""
    out = [f'KEY anr {name}: {l[:170]}' for l in lines if ANR_PATTERN.search(l)][:40]
    for i, line in enumerate(lines):
        if line.startswith('"main"'):
            block = lines[i:i + 25]
            out.extend(f'KEY anr {name} MAIN: {l[:170]}' for l in block)
            break
    return out


SAMPLER_FILE = 'nexus-task-sampler.log'
COLLECTOR_KMSG_FILE = 'nexus-collector-kmsg.log'
BUSY_WINDOW = 0.95


def softirq_delta(samples, start, end):
    """Per-CPU growth of one softirq row between the first and last sample in [start, end]."""
    inside = sorted((t, c) for t, c in samples.items() if start <= t <= end)
    if len(inside) < 2:
        return None
    first, last = inside[0][1], inside[-1][1]
    if len(first) != len(last):
        return None
    return [b - a for a, b in zip(first, last)]


def softirq_window_lines(softirq, start, end, names_shown=4):
    """Softirq names that grew most inside one busy window, per CPU."""
    grown = []
    for name, samples in softirq.items():
        delta = softirq_delta(samples, start, end)
        if delta is not None and sum(delta) > 0:
            grown.append((sum(delta), name, delta))
    grown.sort(reverse=True)
    return [f'window uptime={start:.2f}-{end:.2f} softirq name={name} per_cpu_delta={delta} total={total}'
            for total, name, delta in grown[:names_shown]]


def softirq_run_lines(softirq, names_shown=6):
    """Softirq counters over the whole sampler run: absolute first and last values
    per CPU (the counters are cumulative since boot, so a single snapshot still
    shows which softirq dominates), and the growth between them."""
    rows = []
    for name, samples in softirq.items():
        times = sorted(samples)
        if not times:
            continue
        first, last = samples[times[0]], samples[times[-1]]
        if len(first) != len(last):
            continue
        delta = [b - a for a, b in zip(first, last)]
        rows.append((sum(last), name, times[0], first, times[-1], last, delta))
    rows.sort(reverse=True)
    out = []
    for total, name, t0, first, t1, last, delta in rows[:names_shown]:
        out.append(f'run softirq name={name} first_uptime={t0:.2f} first={first} '
                   f'last_uptime={t1:.2f} last={last} growth={delta}')
    return out


def pid1_window_lines(pid1, start, end, shown=3):
    """PID 1 states, wchan and syscall values seen inside one busy window."""
    rows = [(state, wchan, sc) for t, state, wchan, sc in pid1 if start <= t <= end]
    out = []
    for (state, wchan, sc), count in collections.Counter(rows).most_common(shown):
        out.append(f'window uptime={start:.2f}-{end:.2f} pid1 state={state} wchan={wchan} sc={sc} count={count}')
    return out


def pid1_run_lines(pid1, shown=5):
    """PID 1 wchan and syscall values over the whole run."""
    if not pid1:
        return ['pid1 no samples']
    wchans = collections.Counter(wchan for _, _, wchan, _ in pid1)
    syscalls = collections.Counter(sc for _, _, _, sc in pid1)
    out = [f'pid1 samples={len(pid1)} wchan_top=' + ','.join(f'{k}:{v}' for k, v in wchans.most_common(shown))]
    out.append('pid1 syscall_top=' + ','.join(f'{k}:{v}' for k, v in syscalls.most_common(shown)))
    return out


def task_sampler_lines(text, windows_shown=3, tasks_shown=10):
    """Summarize the raw counters written by the task sampler (stage_drm_vendor.py).

    Per CPU: the busy fraction between samples, runs of nearly full busy, and
    samples whose counters did not advance at all (a CPU that stopped running).
    Per task: CPU time between full snapshots, and the tasks most often seen in
    R or D state. For the first busy window, the top consumers in that window.
    """
    header = []
    cpu_samples = {}
    full_marks = []
    full_set = set()
    full_times = {}
    states = collections.Counter()
    t_rows = []
    raw = []
    self_pid = None
    softirq = {}
    pid1 = []
    p1_epoll = []
    p1w = []
    epfd_entries = []
    net_lines = []
    fdmap_lines = []
    fdi_rows = []
    rsys = []
    for line in text.splitlines():
        if line.startswith('NEXUS_TASK_SAMPLER_'):
            header.append(line[:160])
        elif line.startswith('S '):
            parts = line.split()
            # Counter rows look like "S <uptime> NAME: <per-cpu counts>"; the
            # CPU header row has no colon and is skipped.
            if len(parts) >= 4 and parts[2].endswith(':'):
                try:
                    counts = [int(v) for v in parts[3:]]
                    softirq.setdefault(parts[2][:-1], {})[float(parts[1])] = counts
                except ValueError:
                    pass
        elif line.startswith('P1 '):
            parts = line.split()
            if len(parts) >= 5:
                try:
                    pid1.append((float(parts[1]), parts[2][6:], parts[3][6:], parts[4][3:]))
                    if parts[4][3:] == EPOLL_WAIT_NR and len(parts) >= 9:
                        p1_epoll.append((float(parts[1]), parts[5], parts[8]))
                    raw.append((float(parts[1]), line))
                except ValueError:
                    pass
        elif line.startswith('P1W '):
            p1w.append(line)
        elif line.startswith('Y '):
            parts = line.split(' ', 5)
            if len(parts) >= 5:
                try:
                    rsys.append((float(parts[1]), parts[2], parts[3], parts[4], parts[5] if len(parts) > 5 else '?'))
                    raw.append((float(parts[1]), line))
                except ValueError:
                    pass
        elif line.startswith('E '):
            parts = line.split(' ', 2)
            if len(parts) == 3:
                try:
                    epfd_entries.append((float(parts[1]), tfd_fields(parts[2]).get('epfd', '-'), tfd_fields(parts[2])))
                except ValueError:
                    pass
        elif line.startswith('FDMAP '):
            fdmap_lines.append(line)
        elif line.startswith('FDI '):
            parts = line.split(' ', 3)
            if len(parts) == 4 and parts[2].startswith('fd=') and parts[2][3:].isdigit():
                try:
                    fdi_rows.append((float(parts[1]), parts[2][3:], parts[3]))
                except ValueError:
                    pass
        elif line.startswith('NETU ') or line.startswith('NETL '):
            kind, _, rest = line.partition(' ')
            _, _, rest = rest.partition(' ')
            net_lines.append((kind, rest.split()))
        elif line.startswith('SELF '):
            fields = line.split()
            self_pid = fields[1] if len(fields) > 1 else None
        elif line.startswith('C ') or line.startswith('I '):
            raw.append((float(line.split()[1]), line))
            if line.startswith('I '):
                continue
            parts = line.split()
            if len(parts) < 10:
                continue
            values = [int(v) for v in parts[3:11] if v.isdigit()]
            if len(values) < 8:
                continue
            idle = values[3] + values[4]
            cpu_samples.setdefault(parts[2], {})[float(parts[1])] = (sum(values), idle)
        elif line.startswith('F '):
            try:
                value = float(line.split()[1])
                full_marks.append(value)
                full_set.add(value)
            except (IndexError, ValueError):
                pass
        elif line.startswith('T '):
            parts = line.split(' ', 9)
            if len(parts) < 9:
                continue
            try:
                uptime, pid, tid = float(parts[1]), parts[2], parts[3]
                ticks = int(parts[5]) + int(parts[6])
            except ValueError:
                continue
            if pid == self_pid:
                continue
            comm = parts[9] if len(parts) > 9 else '?'
            wchan = parts[8] if len(parts) > 8 else '-'
            t_rows.append((uptime, tid, pid, comm, parts[4], ticks, wchan))
            if parts[4] in ('R', 'D'):
                states[(comm, tid, pid, parts[4])] += 1
                raw.append((uptime, line))
            if uptime in full_set:
                full_times.setdefault(tid, {})[uptime] = (ticks, comm, pid)
    out = list(header)
    if not cpu_samples:
        out.extend(pid1_epoll_lines(p1_epoll))
        out.extend(epfd_lines(epfd_entries, socket_names(net_lines), fdmap_from_lines(fdmap_lines),
                              fdinfo_by_fd(fdi_rows)))
        out.append('no per-CPU samples; the sampler did not run or its file is empty')
        return out
    out.append(f'self_pid={self_pid} full_snapshots={len(full_set)}')
    windows_by_cpu = {}
    for cpu in sorted(cpu_samples):
        series = sorted(cpu_samples[cpu].items())
        busy, frozen, runs, run = [], 0, [], []
        for (t0, (tot0, idle0)), (t1, (tot1, idle1)) in zip(series, series[1:]):
            dt = tot1 - tot0
            if dt <= 0:
                frozen += 1
                if run:
                    runs.append(run); run = []
                continue
            fraction = 1 - (idle1 - idle0) / dt
            busy.append(fraction)
            if fraction >= BUSY_WINDOW:
                run.append((t0, t1))
            elif run:
                runs.append(run); run = []
        if run:
            runs.append(run)
        overall = sum(busy) / len(busy) if busy else float('nan')
        out.append(f'cpu={cpu} samples={len(series)} mean_busy={overall:.2f} '
                   f'frozen_intervals={frozen} busy_runs={len(runs)}')
        windows_by_cpu[cpu] = runs
    shown = 0
    for cpu, runs in windows_by_cpu.items():
        for run in runs[:windows_shown]:
            start, end = run[0][0], run[-1][1]
            out.append(f'busy_window cpu={cpu} uptime={start:.2f}-{end:.2f}')
            shown += 1
            if shown >= windows_shown * 2:
                break
        if shown >= windows_shown * 2:
            break
    # The earliest busy windows across CPUs: who was runnable, and who used CPU
    # time, inside the window. Raw counter lines for the first one are kept so the
    # summary can be read without the data partition.
    ordered = sorted(((run[0][0], run[-1][1], cpu) for cpu, runs in windows_by_cpu.items() for run in runs))
    for start, end, cpu in ordered[:2]:
        inside = [row for row in t_rows if start <= row[0] <= end]
        rd = collections.Counter((row[3], row[1], row[2]) for row in inside if row[4] in ('R', 'D'))
        for (comm, tid, pid), count in rd.most_common(5):
            out.append(f'window uptime={start:.2f}-{end:.2f} first_busy_cpu={cpu} runnable comm={comm} pid={pid} tid={tid} count={count}')
        first_seen, last_seen = {}, {}
        for row in inside:
            first_seen.setdefault(row[1], row[5])
            last_seen[row[1]] = (row[5], row[3], row[2])
        growth = sorted(((last_seen[tid][0] - first_seen[tid], tid) for tid in last_seen), reverse=True)
        for delta, tid in growth[:5]:
            if delta <= 0:
                break
            _, comm, pid = last_seen[tid]
            out.append(f'window uptime={start:.2f}-{end:.2f} cpu_ticks comm={comm} pid={pid} tid={tid} delta={delta}')
        out.extend(softirq_window_lines(softirq, start, end))
        out.extend(pid1_window_lines(pid1, start, end))
        syscalls = collections.Counter(row[3] for row in rsys if start <= row[0] <= end)
        for number, count in syscalls.most_common(5):
            out.append(f'window uptime={start:.2f}-{end:.2f} r_task_syscall={number} count={count}')
    out.extend(softirq_run_lines(softirq))
    out.extend(pid1_run_lines(pid1))
    out.extend(rtask_lines(rsys, t_rows))
    if ordered:
        start, end, _ = ordered[0]
        out.append(f'RAW window {start:.2f}-{end:.2f} (C/I, softirq, PID 1, syscall and runnable task lines):')
        shown = [line for uptime, line in raw if start <= uptime <= end and not line.startswith('S ')]
        out.extend(f'RAW {line[:150]}' for line in shown[:120])
    # Top consumers over the whole run, from the first and last full snapshots.
    deltas = []
    for tid, marks in full_times.items():
        if len(marks) < 2:
            continue
        keys = sorted(marks)
        first, last = marks[keys[0]], marks[keys[-1]]
        deltas.append((last[0] - first[0], last[1], tid, last[2]))
    deltas.sort(reverse=True)
    for delta, comm, tid, pid in deltas[:tasks_shown]:
        out.append(f'top_cpu_run ticks={delta} comm={comm} pid={pid} tid={tid}')
    for (comm, tid, pid, state), count in sorted(states.items(), key=lambda kv: -kv[1])[:tasks_shown]:
        out.append(f'seen_{state} count={count} comm={comm} pid={pid} tid={tid}')
    out.extend(pid1_epoll_lines(p1_epoll))
    out.extend(pid1_wake_lines(p1w))
    out.extend(epfd_lines(epfd_entries, socket_names(net_lines), fdmap_from_lines(fdmap_lines),
                          fdinfo_by_fd(fdi_rows)))
    return out


EPOLL_WAIT_NR = '281'  # epoll_pwait on x86_64 (epoll_wait goes through it in bionic)


def hex_value(text):
    """Parse one /proc/<pid>/syscall argument (hex, 0x-prefixed), or None."""
    try:
        return int(text, 16)
    except (TypeError, ValueError):
        return None


def timeout_ms(text):
    """The epoll timeout argument in milliseconds. epoll_pwait takes an int, so -1
    arrives as 0xffffffff (zero-extended) or as all ones (sign-extended)."""
    value = hex_value(text)
    if value is None:
        return text
    if 1 << 31 <= value < 1 << 32:
        value -= 1 << 32
    elif value >= 1 << 63:
        value -= 1 << 64
    return str(value)


INTEREST_BITS = ((0x1, 'IN'), (0x2, 'PRI'), (0x4, 'OUT'))


def interest_names(events):
    """Registered interest from a fdinfo events mask. The kernel always adds
    EPOLLERR|EPOLLHUP (0x18) to the mask, so those bits say nothing about the fd."""
    mask = hex_value(events)
    if mask is None:
        return '-'
    names = [name for bit, name in INTEREST_BITS if mask & bit]
    return '|'.join(names) or 'none'


def fdmap_from_lines(lines):
    """fd -> target from the sampler's setup-time FDMAP rows (ls -l of PID 1's fds)."""
    out = {}
    for line in lines:
        parts = line.split(' ', 3)
        if len(parts) == 4 and parts[2].startswith('fd=') and parts[3].startswith('target='):
            out[parts[2][3:]] = parts[3][len('target='):]
    return out


def tfd_fields(line):
    """Fields of one sampler E line: fd=<epfd> tfd: <fd> events: <mask> ...
    Keys ending in ':' take the next token; key:value tokens split in place."""
    tokens = line.split()
    out = {}
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.startswith('fd=') and token.count('=') == 1:
            out['epfd'] = token[3:]
        elif token.endswith(':') and i + 1 < len(tokens):
            out[token[:-1]] = tokens[i + 1]
            i += 1
        elif ':' in token:
            key, _, value = token.partition(':')
            out[key] = value
        i += 1
    return out


def pid1_wake_rows(lines):
    """Parse sampler P1W lines: P1W <uptime> vcs=<n> nvcs=<n> sched=<run_ns> <wait_ns>
    <slices> mcount=<n> mbytes=<n>. sched is three numbers, or '-' when
    /proc/1/schedstat could not be read; in that case the switch counts and the
    mount size are still kept and the runtime fields are None. A line that does
    not match is not guessed at; it is counted as unparsed by the caller."""
    rows = []
    pattern = re.compile(r'^P1W (\S+) vcs=(\S+) nvcs=(\S+) sched=(?:(\d+) (\d+) (\d+)|-) mcount=(\d+) mbytes=(\d+)\s*$')
    for line in lines:
        m = pattern.match(line)
        if not m:
            continue
        try:
            run, wait, slices = (int(m.group(4)), int(m.group(5)), int(m.group(6))) if m.group(4) else (None, None, None)
            rows.append((float(m.group(1)), int(m.group(2)), int(m.group(3)), run, wait, slices,
                         int(m.group(7)), int(m.group(8))))
        except ValueError:
            continue
    return rows


def pid1_wake_lines(lines, shown=5):
    """Rates from PID 1's own counters. Flat voluntary switches with rising runtime
    mean a spin; rising voluntary switches at N/s mean a wake storm at N Hz.
    Mount churn counts the samples where the mount table changed size or bytes.
    The line count is always printed, so an empty result says why."""
    total = sum(1 for line in lines if line.startswith('P1W '))
    rows = pid1_wake_rows(lines)
    if len(rows) < 2:
        return [f'pid1 wake lines={total} parsed={len(rows)} (need 2 parsed rows to rate)']
    first, last = rows[0], rows[-1]
    wall = last[0] - first[0]
    if wall <= 0:
        return [f'pid1 wake lines={total} parsed={len(rows)} non-increasing uptime']
    out = [f'pid1 wake lines={total} parsed={len(rows)} span_s={wall:.2f}']
    vol = last[1] - first[1]
    nonvol = last[2] - first[2]
    out.append(f'pid1 wake voluntary_switches={vol} rate_hz={vol / wall:.2f}')
    out.append(f'pid1 wake nonvoluntary_switches={nonvol} rate_hz={nonvol / wall:.2f}')
    if first[3] is not None and last[3] is not None:
        run_ns = last[3] - first[3]
        wait_ns = last[4] - first[4]
        slices = last[5] - first[5]
        out.append(f'pid1 wake runtime_share={run_ns / (wall * 1e9):.4f} wait_share={wait_ns / (wall * 1e9):.4f} timeslices={slices}')
    else:
        out.append('pid1 wake schedstat unavailable in these rows')
    changes = [(prev, cur) for prev, cur in zip(rows, rows[1:]) if (prev[6], prev[7]) != (cur[6], cur[7])]
    out.append(f'pid1 mounts changed_samples={len(changes)} mcount_range={min(r[6] for r in rows)}-{max(r[6] for r in rows)}')
    for prev, cur in changes[:shown]:
        out.append(f'pid1 mounts change uptime={cur[0]:.2f} mcount={prev[6]}->{cur[6]} mbytes={prev[7]}->{cur[7]}')
    return out


SYSCALL_NAMES = {'0': 'read', '1': 'write', '7': 'poll', '16': 'ioctl', '35': 'nanosleep',
                 '45': 'recvfrom', '202': 'futex', '230': 'clock_nanosleep', '232': 'epoll_wait',
                 '281': 'epoll_pwait', '291': 'epoll_create1'}
WATCHED_COMMS = ('surfaceflinger', 'nexus-sf-wait', 'composer@2.1', 'allocator@2.0', 'android.hardwa',
                 'servicemanager', 'system_server', 'zygote', 'hwservicemanag', 'init', 'grep')


def rtask_lines(rsys, t_rows, shown=8):
    """Per-task answers from the sampler's own rows over the whole run.
    rsys rows are R-task syscalls (uptime, pid, tid, syscall, comm); t_rows rows
    are per-task snapshots (uptime, tid, pid, comm, state, ticks). Presence and
    pid history come from T rows, which cover every task on full snapshots and
    every R or D task otherwise, so a missing row is not proof of absence."""
    out = []
    by_comm = collections.Counter(row[4] for row in rsys)
    pairs = collections.Counter((row[4], row[3]) for row in rsys)
    for comm, n in by_comm.most_common(shown):
        top = sorted(((sc, c) for (cm, sc), c in pairs.items() if cm == comm), key=lambda x: -x[1])[:4]
        names = ','.join(f"{sc}({SYSCALL_NAMES.get(sc, '?')}):{c}" for sc, c in top)
        out.append(f'rtask comm={comm} samples={n} syscalls={names}')
    census = {}
    for row in t_rows:
        entry = census.setdefault(row[3], {'rows': 0, 'pids': set(), 'first': row[0], 'last': row[0]})
        entry['rows'] += 1
        entry['pids'].add(row[2])
        entry['first'] = min(entry['first'], row[0])
        entry['last'] = max(entry['last'], row[0])
    for comm, entry in sorted(census.items(), key=lambda kv: -kv[1]['rows'])[:40]:
        out.append(f"census comm={comm} rows={entry['rows']} pids={len(entry['pids'])} "
                   f"first={entry['first']:.1f} last={entry['last']:.1f}")
    for prefix in WATCHED_COMMS:
        waits = collections.Counter(row[6] for row in t_rows if row[3].startswith(prefix) and row[4] == 'D')
        for wchan, count in waits.most_common(3):
            out.append(f'dstate comm~{prefix} wchan={wchan} count={count}')
        # Each D-state sample with its time: a stall is only locatable if its uptime is known.
        for row in sorted((r for r in t_rows if r[3].startswith(prefix) and r[4] == 'D'), key=lambda r: r[0])[:12]:
            out.append(f'dwait comm~{prefix} uptime={row[0]:.1f} tid={row[1]} pid={row[2]} comm={row[3]}')
    for prefix in WATCHED_COMMS:
        rows = sorted((row for row in t_rows if row[3].startswith(prefix)), key=lambda row: row[0])
        if not rows:
            out.append(f'presence comm~{prefix} no T rows')
            continue
        pids = []
        for row in rows:
            if not pids or pids[-1][1] != row[2]:
                pids.append((row[0], row[2]))
        states = collections.Counter(row[4] for row in rows)
        state_text = ','.join(f'{k}:{v}' for k, v in sorted(states.items()))
        history = ' '.join(f'{pid}@{up:.1f}' for up, pid in pids[:8])
        out.append(f'presence comm~{prefix} rows={len(rows)} first={rows[0][0]:.1f} last={rows[-1][0]:.1f} '
                   f'pids={len(set(p for _, p in pids))} history={history} states={state_text}')
    return out


def pid1_epoll_lines(p1_epoll, shown=5):
    """PID 1 epoll_pwait calls by (epfd, timeout). /proc/<pid>/syscall prints the
    syscall number, then arg0..arg5 in hex. For epoll_pwait arg0 is the epoll
    fd and arg3 the timeout: -1 blocks, 0 returns at once."""
    if not p1_epoll:
        return ['pid1 epoll no epoll_pwait arguments sampled']
    out = [f'pid1 epoll samples={len(p1_epoll)}']
    pairs = collections.Counter((hex_value(epfd), timeout_ms(timeout))
                                for _, epfd, timeout in p1_epoll)
    for (epfd, timeout), count in pairs.most_common(shown):
        out.append(f'pid1 epoll epfd={epfd} timeout_ms={timeout} count={count}')
    return out


def socket_names(net_lines):
    """Inode -> name from the NETU (unix) and NETL (netlink) tables, first sample."""
    names = {}
    for kind, fields in net_lines:
        if kind == 'NETU' and len(fields) >= 7 and fields[0] != 'Num':
            path = fields[7] if len(fields) > 7 else '-'
            names[fields[6]] = f'unix path={path}'
        elif kind == 'NETL' and len(fields) >= 2 and fields[0] != 'sk':
            names[fields[-1]] = f'netlink proto={fields[1]}'
    return names


def fdinfo_by_fd(rows):
    """fd -> (uptime, [fdinfo lines]) from the latest full snapshot's FDI rows."""
    latest = {}
    for uptime, fd, text in rows:
        if fd not in latest or uptime > latest[fd][0]:
            latest[fd] = (uptime, [])
        if uptime == latest[fd][0]:
            latest[fd][1].append(text)
    return latest


def epfd_lines(entries, names, fdmap=None, fdinfo=None, shown=40):
    """The registered set of each PID 1 epoll instance at the last sample that had
    one: the fd, its target (FDMAP, else the socket table by inode), and the
    registered interest. An fd that is registered for IN/PRI/OUT and stays ready
    makes epoll_pwait return at once, which is the always-ready candidate."""
    if not entries:
        return ['pid1 epfd no tfd entries sampled']
    fdmap = fdmap or {}
    last = max(t for t, _, _ in entries)
    latest = [(epfd, fields) for t, epfd, fields in entries if t == last]
    fdinfo = fdinfo or {}
    out = [f'pid1 epfd uptime={last:.2f} tfd_count={len(latest)} fdmap_entries={len(fdmap)}']
    for epfd, fields in latest[:shown]:
        tfd = fields.get('tfd', '-')
        ino = fields.get('ino', '-')
        target = fdmap.get(tfd) or names.get(ino, '-')
        out.append(f"pid1 epfd={epfd} tfd={tfd} interest={interest_names(fields.get('events', ''))} "
                   f"events={fields.get('events', '-')} ino={ino} target={target}")
        # The fd's own fdinfo type lines (eventfd-count, sigmask, clockid, ...),
        # from the latest full snapshot, so the type is named even without FDMAP.
        if tfd in fdinfo:
            when, lines = fdinfo[tfd]
            body = '; '.join(l.replace('\t', ' ').strip() for l in lines[:6])
            out.append(f'pid1 fdinfo fd={tfd} uptime={when:.2f} {body[:300]}')
        else:
            out.append(f'pid1 fdinfo fd={tfd} none in the latest full snapshot')
    return out


def inspect(raw, out_dir):
    DEBUGFS_FALLBACKS.clear()
    out_dir = Path(out_dir)
    files_dir = out_dir / 'files'
    report = {'status': 'failed', 'ext4': False, 'root': [], 'targets': {},
              'files': [], 'skipped': [], 'errors': [], 'bytes': 0}
    body = []
    if not is_ext4(raw):
        report['errors'].append('no ext4 superblock magic at offset 1080')
        return report, body
    report['ext4'] = True
    code, out, err = run_debugfs(raw, 'ls -p /')
    root = parse_ls(out.decode(errors='replace'))
    if not root:
        # Keep the raw answer: an empty listing without a reason cannot be
        # told apart from a parser that is wrong for this debugfs version.
        report['errors'].append(
            f'root listing empty: rc={code} stdout={out[:200]!r} stderr={err.strip()[:300]!r}')
        return report, body
    report['root'] = sorted(e['name'] for e in root)
    body.append('ROOT ' + ' '.join(report['root']))
    key = []
    nexus_full = []
    nexus_watch = []
    nexus_rest = []
    anr_files = []
    dropbox = []
    total = 0
    for target in TARGETS:
        entries = list_dir(raw, target)
        if entries is None:
            report['targets'][target] = 'missing'
            body.append(f'TARGET {target} missing')
            continue
        entries = [e for e in entries if wanted(target, e['name'])]
        report['targets'][target] = len(entries)
        body.append(f'TARGET {target} entries={len(entries)}')
        for entry in sorted(entries, key=lambda e: e['name']):
            if entry['type'] != 'file':
                continue
            path = target.rstrip('/') + '/' + entry['name']
            if re.search(r'\s', entry['name']):
                report['skipped'].append(path + ' (whitespace in name)')
                continue
            if entry['size'] > MAX_FILE or total + entry['size'] > MAX_TOTAL:
                report['skipped'].append(path + ' (size cap)')
                continue
            dest = files_dir / target_dest(target) / entry['name']
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dump_file(raw, path, dest) or dest.stat().st_size != entry['size']:
                report['errors'].append(f'dump failed: {path}')
                continue
            total += entry['size']
            digest = sha256_file(dest)
            report['files'].append({'path': path, 'size': entry['size'], 'sha256': digest})
            body.append(f"FILE {path} size={entry['size']} sha8={digest[:8]}")
            data = dest.read_bytes()
            lines = key_lines_for(entry['name'], data)
            if target in ROOT_TARGETS:
                # The guest's own logs end where the guest ended: the tail says
                # the last thing it did, and the matches say what it saw.
                name = entry['name']
                if name == SAMPLER_FILE:
                    nexus_full.extend(f'KEY sampler {l[:200]}'
                                      for l in task_sampler_lines(data.decode(errors='replace')))
                elif name == COLLECTOR_KMSG_FILE:
                    # Collector writes are kept on /data; the last lines say what ran last.
                    nexus_full.extend(f'KEY collector-kmsg TAIL: {l[:200]}' for l in lines[-40:])
                elif name in FULL_NEXUS:
                    nexus_full.extend(f'KEY nexus {name}: {l[:200]}' for l in lines[:FULL_NEXUS[name]])
                elif name in WATCH_NEXUS:
                    matches = [l[:170] for l in lines if NEXUS_PATTERN.search(l)][:30]
                    nexus_watch.extend(f'KEY nexus {name}: {l[:170]}' for l in lines[:5])
                    nexus_watch.extend(f'KEY nexus {name} MATCH: {l}' for l in matches)
                    nexus_watch.extend(f'KEY nexus {name} TAIL: {l[:170]}' for l in lines[-15:])
                else:
                    matches = [l[:170] for l in lines if NEXUS_PATTERN.search(l)][:6]
                    nexus_rest.extend(f'KEY nexus {name} MATCH: {l}' for l in matches)
                    nexus_rest.extend(f'KEY nexus {name} TAIL: {l[:170]}' for l in lines[-2:])
            elif target == '/anr':
                anr_files.append((entry['name'], lines))
            elif target == '/system/dropbox':
                if DROPBOX_PATTERN.search(entry['name']):
                    dropbox.append((entry['name'], lines))
            elif target == '/tombstones':
                key.extend(f'KEY tomb {entry["name"]}: {l[:170]}' for l in lines[:40])
    # Watchdog-specific guest logs come first (small, fixed size); then the
    # newest ANR dumps, since the last Watchdog dump names the state the run ended in.
    key.extend(nexus_full)
    key.extend(nexus_watch)
    for name, lines in reversed(anr_files[-4:]):
        key.extend(anr_key_lines(name, lines))
    for name, lines in anr_files[:-4]:
        key.extend([f'KEY anr {name}: {l[:170]}' for l in lines if ANR_PATTERN.search(l)][:4])
    key.extend(nexus_rest)
    # Watchdog-named dropbox entries first, then the rest, each capped, so
    # the wtf noise cannot push the Watchdog's own entry out of the key text.
    # system_server_wtf entries are small and name what system_server failed on,
    # so they are read before the (larger) ANR and generic dropbox entries.
    def dropbox_rank(item):
        low = item[0].lower()
        return 0 if 'watchdog' in low else 1 if 'wtf' in low else 2
    dropbox.sort(key=dropbox_rank)
    for name, lines in dropbox[:12]:
        limit = 60 if 'watchdog' in name.lower() else 10 if 'wtf' in name.lower() else 8
        key.extend(f'KEY dropbox {name}: {l[:170]}' for l in lines[:limit])
    body.extend(key)
    report['bytes'] = total
    report['status'] = 'ok' if not report['errors'] else 'partial'
    end = (f"INSPECTOR_END status={report['status']} files={len(report['files'])} "
           f"bytes={total} errors={len(report['errors'])} skipped={len(report['skipped'])}")
    body.append(end)
    return report, body


def build_text(report, body):
    lines = ['INSPECTOR_BEGIN ext4=' + str(report['ext4']).lower()] + body
    if DEBUGFS_FALLBACKS:
        lines.append(f"DEBUGFS_MODE catastrophic calls={len(DEBUGFS_FALLBACKS)} first={DEBUGFS_FALLBACKS[0]!r}")
    if not any(l.startswith('INSPECTOR_END') for l in body):
        lines.append(f"INSPECTOR_END status={report['status']} errors={len(report['errors'])}")
    lines.extend("ERROR " + err[:400] for err in report["errors"])
    return '\n'.join(lines) + '\n'


def emit_notices(text, out=sys.stdout, limit=NOTICE_LIMIT):
    """Print GZ_INSPECT_<n> chunks; decode with scripts/decode_handoff.py."""
    packed = base64.b64encode(gzip.compress(text.encode('utf-8', 'replace'), 9, mtime=0)).decode()
    chunks = [packed[i:i + NOTICE_CHUNK] for i in range(0, len(packed), NOTICE_CHUNK)]
    if len(chunks) > limit:
        print(f'::notice::INSPECTOR_CHUNKS_OVER_BUDGET chunks={len(chunks)} limit={limit}', file=out)
        return False
    for index, chunk in enumerate(chunks):
        print(f'::notice::GZ_INSPECT_{index}={chunk}', file=out, flush=True)
    return True


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--input', type=Path)
    p.add_argument('--zlag', type=Path)
    p.add_argument('--partition', type=int, default=3)
    p.add_argument('--out-dir', type=Path, required=True)
    p.add_argument('--work-dir', type=Path, required=True)
    p.add_argument('--emit-notices', action='store_true')
    p.add_argument('--require-ok', action='store_true')
    args = p.parse_args(argv)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    args.work_dir.mkdir(parents=True, exist_ok=True)
    raw = args.work_dir / 'data.raw'
    raw.unlink(missing_ok=True)
    report = {'status': 'absent', 'errors': [], 'files': [], 'skipped': [], 'targets': {},
              'root': [], 'bytes': 0, 'ext4': False}  # replaced by inspect() when a raw image exists
    body = []
    try:
        if args.zlag is not None:
            info = partition_from_zlag(args.zlag, args.partition, raw)
            body.append(f"SOURCE zlag partition={args.partition} sectors={info['sectors']}")
        elif args.input is not None and args.input.is_file():
            if args.input.name.endswith('.gz'):
                size = gunzip_to(args.input, raw)
            else:
                shutil.copyfile(args.input, raw)
                size = raw.stat().st_size
            body.append(f'SOURCE snapshot bytes={size}')
        else:
            body.append('SOURCE absent (no data snapshot was produced)')
        if raw.is_file():
            report, inspected = inspect(raw, args.out_dir)
            body.extend(inspected)
            raw.unlink()
        else:
            report['status'] = 'absent'
    except ToolMissing as exc:
        report['status'] = 'failed'
        report['errors'].append(str(exc))
    except (ValueError, OSError, RuntimeError) as exc:
        report['status'] = 'failed'
        report['errors'].append(f'{type(exc).__name__}: {exc}'[:200])

    text = build_text(report, body)
    if len(text.encode()) > KEY_LIMIT:
        text = text.encode()[:KEY_LIMIT - 200].decode(errors='ignore') + '\nINSPECTOR_TRUNCATED\n'
    (args.out_dir / 'inspection-key.txt').write_text(text)
    (args.out_dir / 'inspection.json').write_text(json.dumps(report, indent=2, sort_keys=True))
    sys.stdout.write(text)
    if args.emit_notices:
        emit_notices(text)
    if args.require_ok and report['status'] != 'ok':
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
