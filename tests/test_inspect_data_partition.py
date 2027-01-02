import gzip
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'guest-os/tools'))
sys.path.insert(0, str(ROOT / 'scripts'))
import inspect_data_partition as idp  # noqa: E402
import decode_handoff  # noqa: E402

FAKE_DEBUGFS = r'''#!/usr/bin/env python3
import os, shutil, sys
args = sys.argv[1:]
assert args[0] == '-R' and os.environ.get('FAKE_FS'), args
cmd = args[1]
fs = os.environ['FAKE_FS']
if cmd.startswith('ls -p '):
    path = cmd[6:]
    listing = os.path.join(fs, 'ls' + path.replace('/', '_') + '.txt')
    if not os.path.exists(listing):
        sys.stderr.write('ls: File not found by ext2_lookup\n')
        sys.exit(0)
    sys.stdout.write(open(listing).read())
elif cmd.startswith('dump '):
    _, src, dest = cmd.split(' ', 2)
    data = os.path.join(fs, 'files', src.lstrip('/'))
    if not os.path.exists(data):
        sys.stderr.write('dump: File not found\n')
        sys.exit(1)
    shutil.copyfile(data, dest)
else:
    sys.stderr.write('unknown command\n')
    sys.exit(1)
'''

ROOT_LS = ('/2/40755/0/0/./0/\n/2/40755/0/0/../0/\n/11/40700/0/0/lost+found/12288/\n'
           '/20/40755/0/0/anr/4096/\n/21/40755/0/0/system/4096/\n/22/40755/0/0/misc/4096/\n')
ANR_LS = '/30/100600/1000/1000/traces.txt/{size}/\n/31/40755/0/0/subdir/4096/\n'
TRACES = (b'----- pid 436 at 2026-11-24 10:00:00 -----\n'
          b'Cmd line: system_server\n'
          b'WATCHDOG KILLING SYSTEM PROCESS: Blocked in monitor\n'
          b'"main" prio=5 tid=1 Blocked\n'
          b'  at com.android.server.Foo.bar(Foo.java:12)\n'
          b'unrelated line\n')


def write_zlag(path, partition_sectors=8, partition_start=4, disk_sectors=32, partition=3):
    disk = bytearray(disk_sectors * 512)
    entry = bytearray(16)
    entry[4] = 0x83
    struct.pack_into('<II', entry, 8, partition_start, partition_sectors)
    off = 446 + (partition - 1) * 16
    disk[off:off + 16] = entry
    disk[510:512] = b'\x55\xaa'
    body = bytes(range(256)) * 2
    start = partition_start * 512
    disk[start:start + len(body)] = body
    header = bytearray(64)
    header[:8] = b'ZLAGIMG\0'
    struct.pack_into('<III', header, 8, 1, 64, 512)
    struct.pack_into('<Q', header, 24, len(disk))
    struct.pack_into('<I', header, 60, zlib.crc32(header[:60]) & 0xffffffff)
    Path(path).write_bytes(bytes(header) + bytes(disk))
    return body


def make_fs(root, *, ext4=True, root_empty=False, anr=True, dropbox=False, nexus=False):
    fs = Path(root) / 'fs'
    (fs / 'files/anr').mkdir(parents=True)
    raw = bytearray(4096 * 4)
    if ext4:
        struct.pack_into('<H', raw, idp.EXT4_SUPER_OFFSET, idp.EXT4_MAGIC)
    img = Path(root) / 'data.raw'
    img.write_bytes(bytes(raw))
    root_ls = ROOT_LS
    if nexus:
        nexus_body = b'NEXUS_WD_TICK tick=0\nWATCHDOG KILLING SYSTEM PROCESS\nsampler done\n'
        (fs / 'files').mkdir(parents=True, exist_ok=True)
        (fs / 'files/nexus-watchdog-trigger.log').write_bytes(nexus_body)
        (fs / 'files/unrelated.bin').write_bytes(b'123456789')
        root_ls += (f'/50/100600/0/0/nexus-watchdog-trigger.log/{len(nexus_body)}/\n'
                    '/51/100600/0/0/unrelated.bin/9/\n')
    (fs / 'ls_.txt').write_text('' if root_empty else root_ls)
    if anr:
        (fs / 'files/anr/traces.txt').write_bytes(TRACES)
        (fs / 'ls_anr.txt').write_text(ANR_LS.format(size=len(TRACES)))
    else:
        (fs / 'ls_anr.txt').write_text('')
    if dropbox:
        payload = gzip.compress(TRACES)
        (fs / 'ls_system_dropbox.txt').write_text(
            f'/40/100600/1000/1000/system_server_watchdog@1.txt.gz/{len(payload)}/\n')
        (fs / 'files/system/dropbox').mkdir(parents=True)
        (fs / 'files/system/dropbox/system_server_watchdog@1.txt.gz').write_bytes(payload)
    return img, fs


def tool_path(name):
    for d in os.environ.get('PATH', '').split(os.pathsep) + ['/usr/sbin', '/sbin']:
        candidate = os.path.join(d, name)
        if os.access(candidate, os.X_OK):
            return candidate
    return None


class RealDebugfsTests(unittest.TestCase):
    """Runs the real e2fsprogs tools; skipped where they are not installed."""

    @unittest.skipUnless(tool_path('debugfs') and tool_path('mke2fs'), 'needs e2fsprogs')
    def test_real_ext4_listing_and_dump(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        img = base / 'data.raw'
        subprocess.run([tool_path('mke2fs'), '-q', '-F', '-t', 'ext4', str(img), '8M'], check=True,
                       capture_output=True)
        src = base / 'traces.txt'
        src.write_bytes(TRACES)
        script = base / 'cmds.txt'
        script.write_text(f'mkdir anr\ncd anr\nwrite {src} traces.txt\n')
        subprocess.run([tool_path('debugfs'), '-w', '-f', str(script), str(img)], check=True,
                       capture_output=True)
        out = base / 'out'
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = idp.main(['--input', str(img), '--out-dir', str(out),
                           '--work-dir', str(base / 'work'), '--require-ok'])
        report = json.loads((out / 'inspection.json').read_text())
        self.assertEqual(rc, 0, report)
        self.assertEqual(report['status'], 'ok')
        self.assertIn('lost+found', report['root'])
        self.assertEqual(report['targets']['/anr'], 1)
        self.assertEqual((out / 'files/anr/traces.txt').read_bytes(), TRACES)
        self.assertIn('KEY anr traces.txt: WATCHDOG KILLING', buf.getvalue())


class InspectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = Path(self.tmp.name) / 'bin'
        self.bin.mkdir()
        debugfs = self.bin / 'debugfs'
        debugfs.write_text(FAKE_DEBUGFS)
        debugfs.chmod(0o755)
        self.saved_path = os.environ.get('PATH', '')
        os.environ['PATH'] = str(self.bin) + os.pathsep + self.saved_path
        self.addCleanup(lambda: os.environ.__setitem__('PATH', self.saved_path))

    def run_main(self, img, fs, extra=()):
        os.environ['FAKE_FS'] = str(fs)
        self.addCleanup(lambda: os.environ.pop('FAKE_FS', None))
        out = Path(self.tmp.name) / 'out'
        work = Path(self.tmp.name) / 'work'
        args = ['--input', str(img), '--out-dir', str(out), '--work-dir', str(work)] + list(extra)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = idp.main(args)
        report = json.loads((out / 'inspection.json').read_text())
        return rc, report, buf.getvalue(), out

    def test_zlag_partition_extraction_matches_source(self):
        zlag = Path(self.tmp.name) / 'base.zlag'
        body = write_zlag(zlag)
        dest = Path(self.tmp.name) / 'p3.raw'
        info = idp.partition_from_zlag(zlag, 3, dest)
        self.assertEqual(info, {'partition': 3, 'start_sector': 4, 'sectors': 8})
        self.assertEqual(dest.read_bytes()[:len(body)], body)
        self.assertEqual(dest.stat().st_size, 8 * 512)

    def test_zlag_rejects_bad_checksum(self):
        zlag = Path(self.tmp.name) / 'bad.zlag'
        write_zlag(zlag)
        data = bytearray(zlag.read_bytes())
        data[30] ^= 1
        zlag.write_bytes(bytes(data))
        with self.assertRaises(ValueError):
            idp.partition_from_zlag(zlag, 3, Path(self.tmp.name) / 'x.raw')

    def test_ext4_magic_check(self):
        img, _ = make_fs(self.tmp.name)
        self.assertTrue(idp.is_ext4(img))
        bad = Path(self.tmp.name) / 'nope.raw'
        bad.write_bytes(bytes(4096))
        self.assertFalse(idp.is_ext4(bad))

    def test_ls_parser_skips_dot_entries_and_classifies(self):
        entries = idp.parse_ls(ROOT_LS + ANR_LS.format(size=1) + 'garbage\n')
        names = {e['name']: e['type'] for e in entries}
        self.assertEqual(names['traces.txt'], 'file')
        self.assertEqual(names['subdir'], 'dir')
        self.assertEqual(names['lost+found'], 'dir')
        self.assertNotIn('.', names)
        self.assertNotIn('..', names)

    def test_end_to_end_copies_anr_and_extracts_watchdog_lines(self):
        img, fs = make_fs(self.tmp.name)
        rc, report, stdout, out = self.run_main(img, fs)
        self.assertEqual(rc, 0)
        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['targets']['/anr'], 2)
        self.assertEqual(report['targets']['/system/dropbox'], 'missing')
        self.assertEqual(report['files'][0]['path'], '/anr/traces.txt')
        self.assertEqual(report['files'][0]['size'], len(TRACES))
        copied = (out / 'files/anr/traces.txt').read_bytes()
        self.assertEqual(copied, TRACES)
        self.assertIn('KEY anr traces.txt: WATCHDOG KILLING SYSTEM PROCESS', stdout)
        self.assertNotIn('KEY anr traces.txt: unrelated line', stdout)
        self.assertIn('KEY anr traces.txt MAIN:   at com.android.server.Foo.bar', stdout)
        self.assertIn('INSPECTOR_END status=ok', stdout)

    def test_root_nexus_logs_are_collected_first_and_others_ignored(self):
        img, fs = make_fs(self.tmp.name, nexus=True)
        rc, report, stdout, out = self.run_main(img, fs)
        self.assertEqual(rc, 0)
        paths = [f['path'] for f in report['files']]
        self.assertIn('/nexus-watchdog-trigger.log', paths)
        self.assertNotIn('/unrelated.bin', paths)
        self.assertIn('KEY nexus nexus-watchdog-trigger.log: WATCHDOG KILLING SYSTEM PROCESS', stdout)
        self.assertLess(stdout.index('KEY nexus'), stdout.index('KEY anr'))

    def test_dropbox_gzip_entry_is_decompressed_for_key_lines(self):
        img, fs = make_fs(self.tmp.name, dropbox=True)
        rc, report, stdout, out = self.run_main(img, fs)
        self.assertEqual(rc, 0)
        self.assertIn('/system/dropbox/system_server_watchdog@1.txt.gz',
                      [f['path'] for f in report['files']])
        self.assertIn('KEY dropbox system_server_watchdog@1.txt.gz: WATCHDOG KILLING', stdout)

    def test_empty_root_listing_is_failure_not_ok(self):
        img, fs = make_fs(self.tmp.name, root_empty=True)
        rc, report, stdout, _ = self.run_main(img, fs, extra=['--require-ok'])
        self.assertEqual(rc, 1)
        self.assertEqual(report['status'], 'failed')
        self.assertTrue(any('root listing' in e for e in report['errors']))

    def test_non_ext4_image_fails_with_self_report(self):
        img, fs = make_fs(self.tmp.name, ext4=False)
        rc, report, stdout, _ = self.run_main(img, fs, extra=['--require-ok'])
        self.assertEqual(rc, 1)
        self.assertEqual(report['status'], 'failed')
        self.assertIn('INSPECTOR_BEGIN', stdout)
        self.assertIn('no ext4 superblock', stdout)

    def test_missing_snapshot_is_absent_not_failed(self):
        out = Path(self.tmp.name) / 'out2'
        work = Path(self.tmp.name) / 'work2'
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = idp.main(['--input', str(Path(self.tmp.name) / 'missing.img.gz'),
                           '--out-dir', str(out), '--work-dir', str(work)])
        self.assertEqual(rc, 0)
        self.assertIn('SOURCE absent', buf.getvalue())
        self.assertEqual(json.loads((out / 'inspection.json').read_text())['status'], 'absent')

    def test_missing_debugfs_is_reported_as_failure(self):
        img, fs = make_fs(self.tmp.name)
        # A runner has a real debugfs in /usr/sbin, so an empty PATH is the
        # only way to make the tool genuinely absent.
        empty = Path(self.tmp.name) / 'empty'
        empty.mkdir()
        os.environ['PATH'] = str(empty)
        saved = idp.DEBUGFS_CANDIDATES
        idp.DEBUGFS_CANDIDATES = (str(empty / 'debugfs'),)
        self.addCleanup(lambda: setattr(idp, 'DEBUGFS_CANDIDATES', saved))
        rc, report, stdout, _ = self.run_main(img, fs)
        self.assertEqual(report['status'], 'failed')
        self.assertTrue(any('debugfs' in e for e in report['errors']))

    def test_gzip_snapshot_input(self):
        img, fs = make_fs(self.tmp.name)
        gz = Path(self.tmp.name) / 'waydroid-data.img.gz'
        with gzip.open(gz, 'wb') as fh:
            fh.write(img.read_bytes())
        rc, report, stdout, _ = self.run_main(gz, fs)
        self.assertEqual(rc, 0)
        self.assertEqual(report['status'], 'ok')

    def test_notices_round_trip_through_decoder(self):
        text = 'INSPECTOR_BEGIN ext4=true\n' + ('KEY anr traces.txt: x' * 400) + '\nINSPECTOR_END status=ok\n'
        buf = io.StringIO()
        self.assertTrue(idp.emit_notices(text, out=buf))
        lines = buf.getvalue().splitlines()
        self.assertTrue(all(len(l) < 4096 for l in lines))
        notice_file = Path(self.tmp.name) / 'notices.txt'
        notice_file.write_text('\n'.join(lines))
        results = decode_handoff.decode(str(notice_file), str(Path(self.tmp.name) / 'dec'))
        self.assertIn('INSPECT', results)
        self.assertEqual(Path(self.tmp.name, 'dec_INSPECT.txt').read_text(), text)

    def test_notice_budget_overflow_is_reported(self):
        text = ''.join(f'{i:08x}' for i in range(20000))
        buf = io.StringIO()
        self.assertFalse(idp.emit_notices(text, out=buf))
        self.assertIn('INSPECTOR_CHUNKS_OVER_BUDGET', buf.getvalue())



def sampler_text():
    """Synthetic sampler output: CPU1 stops counting for two samples; CPU0 is busy."""
    lines = ['NEXUS_TASK_SAMPLER_BEGIN uptime=100.00',
             'SELF 900 (sh) R 899 1 1 0 -1 0 0 0 0 0 0 0 0 0 0 20 0 1 0 1 1 1 -1 1 1 1 1 1 1 1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0',
             'NEXUS_TASK_SAMPLER_DELAY mode=spin n=1 uptime=102.00']
    def cpu(t, name, user, idle):
        return f'C {t:.2f} {name} {user} 0 0 {idle} 0 0 0 0 0'
    # Six samples, one every two seconds. CPU0 busy in samples 2-4 and CPU1
    # stops entirely in samples 3-4 (counters do not move).
    cpu0 = [(1000, 9000), (1100, 9000), (1200, 9000), (1300, 9000), (1400, 9000), (1500, 9000)]
    cpu1 = [(1000, 9000), (1010, 9010), (1010, 9010), (1010, 9010), (1020, 9020), (1030, 9030)]
    for i in range(6):
        t = 100.0 + 2.0 * i
        lines.append(cpu(t, 'cpu0', cpu0[i][0], cpu0[i][1]))
        lines.append(cpu(t, 'cpu1', cpu1[i][0], cpu1[i][1]))
        lines.append(f'I {t:.2f} LOC:      10      11   Local timer interrupts')
    # Full snapshots at uptime 100 and 110; the busy task gains 500 ticks between them.
    lines.append('F 100.00')
    lines.append('T 100.00 1 1 S 5 5 0 - init')
    lines.append('T 100.00 777 777 S 10 0 1 - RenderThread')
    lines.append('F 110.00')
    lines.append('T 110.00 1 1 S 6 5 0 - init')
    lines.append('T 110.00 777 777 S 400 110 0 - RenderThread')
    lines.append('T 110.00 900 900 R 1 0 1 0 sh')
    lines.append('T 104.00 777 777 R 500 0 0 0 RenderThread')
    lines.append('T 106.00 777 777 D 510 0 0 futex_wait RenderThread')
    lines.append('NEXUS_TASK_SAMPLER_END n=6 uptime=112.00 mode=spin')
    return '\n'.join(lines) + '\n'


class TaskSamplerSummaryTest(unittest.TestCase):
    def test_summary_names_frozen_cpu_busy_window_and_culprit(self):
        out = idp.task_sampler_lines(sampler_text())
        text = '\n'.join(out)
        self.assertIn('NEXUS_TASK_SAMPLER_DELAY mode=spin', text)
        self.assertIn('cpu=cpu1 samples=6 mean_busy=', text)
        cpu1 = next(l for l in out if l.startswith('cpu=cpu1'))
        self.assertIn('frozen_intervals=2', cpu1)
        cpu0 = next(l for l in out if l.startswith('cpu=cpu0'))
        self.assertIn('frozen_intervals=0', cpu0)
        self.assertTrue(any(l.startswith('busy_window cpu=cpu0') for l in out))
        self.assertIn('top_cpu_run ticks=500 comm=RenderThread pid=777 tid=777', out)
        self.assertTrue(any(l.startswith('seen_R') and 'comm=RenderThread' in l for l in out))
        self.assertTrue(any(l.startswith('seen_D') and 'comm=RenderThread' in l for l in out))
        self.assertTrue(any(l.startswith('window uptime=100.00-110.00') and 'runnable comm=RenderThread' in l for l in out), out)
        self.assertTrue(any('cpu_ticks comm=RenderThread pid=777 tid=777 delta=500' in l for l in out), out)
        self.assertTrue(any(l.startswith('RAW window 100.00-110.00') for l in out))
        self.assertTrue(any(l.startswith('RAW C 100.00 cpu0') for l in out))

    def test_self_and_empty_inputs_are_reported_not_guessed(self):
        out = idp.task_sampler_lines('NEXUS_TASK_SAMPLER_SKIPPED flag_absent\n')
        self.assertEqual(out[0], 'NEXUS_TASK_SAMPLER_SKIPPED flag_absent')
        self.assertIn('no per-CPU samples', out[-1])
        out = idp.task_sampler_lines(sampler_text())
        self.assertIn('self_pid=900', out[3] if len(out) > 3 else '\n'.join(out))
        self.assertFalse(any('comm=sh ' in l for l in out), out)

    def test_root_sampler_and_collector_files_reach_key_text(self):
        self.assertEqual(idp.SAMPLER_FILE, 'nexus-task-sampler.log')
        self.assertEqual(idp.COLLECTOR_KMSG_FILE, 'nexus-collector-kmsg.log')
        self.assertIn('nexus-task-sampler.log', idp.SAMPLER_FILE)


def sampler_text_with_softirq():
    """sampler_text() plus softirq rows, PID 1 rows and R-task syscall rows inside the busy window."""
    base = sampler_text().replace('NEXUS_TASK_SAMPLER_END', 'XEND')
    extra = ['S 100.00 CPU0 CPU1']
    # TIMER on CPU0 grows by 50 across the window, on CPU1 by 5; NET_RX is flat.
    for i in range(6):
        t = 100.0 + 2.0 * i
        extra.append(f'S {t:.2f} TIMER: {1000 + 10 * i} {2000 + i}')
        extra.append(f'S {t:.2f} NET_RX: 7 7')
    extra.append('P1 102.00 state=S wchan=futex_wait sc=-')
    extra.append('P1 104.00 state=R wchan=- sc=0')
    extra.append('P1 106.00 state=S wchan=futex_wait sc=-')
    extra.append('Y 104.00 777 777 1 RenderThread')
    extra.append('Y 106.00 777 777 1 RenderThread')
    return base + '\n'.join(extra) + '\nNEXUS_TASK_SAMPLER_END' + base.split('XEND', 1)[1]


class SoftirqPid1SyscallTest(unittest.TestCase):
    def test_softirq_deltas_name_the_storm_per_cpu_in_each_window(self):
        out = idp.task_sampler_lines(sampler_text_with_softirq())
        self.assertIn("window uptime=100.00-110.00 softirq name=TIMER per_cpu_delta=[50, 5] total=55", out)
        self.assertTrue(any(l.startswith('run softirq name=TIMER first_uptime=100.00 first=[1000, 2000] '
                                          'last_uptime=110.00 last=[1050, 2005] growth=[50, 5]') for l in out), out)
        self.assertFalse(any('name=CPU0' in l for l in out), out)
        # A flat counter is still reported with its absolute values.
        self.assertTrue(any('name=NET_RX' in l and 'growth=[0, 0]' in l for l in out), out)

    def test_pid1_wchan_and_r_task_syscalls_are_summarised(self):
        out = idp.task_sampler_lines(sampler_text_with_softirq())
        text = '\n'.join(out)
        self.assertIn('pid1 samples=3 wchan_top=futex_wait:2,-:1', text)
        self.assertIn('pid1 syscall_top=-:2,0:1', text)
        self.assertIn('window uptime=100.00-110.00 pid1 state=S wchan=futex_wait sc=- count=2', out)
        self.assertIn('window uptime=100.00-110.00 r_task_syscall=1 count=2', out)
        self.assertTrue(any(l.startswith('RAW P1 ') for l in out) or any(l.startswith('RAW Y ') for l in out), out)

    def test_single_snapshot_still_reports_absolute_softirq_counts(self):
        text = sampler_text().replace('NEXUS_TASK_SAMPLER_END', 'XEND')
        text = text + 'S 100.00 CPU0 CPU1\nS 100.00 TIMER: 700000 900000\nS 100.00 RCU: 5 6\nNEXUS_TASK_SAMPLER_END n=1\n'
        out = idp.task_sampler_lines(text)
        self.assertTrue(any(l.startswith('run softirq name=TIMER first_uptime=100.00 first=[700000, 900000] '
                                          'last_uptime=100.00 last=[700000, 900000] growth=[0, 0]') for l in out), out)
        self.assertTrue(any('name=RCU' in l for l in out))

    def test_sampler_without_softirq_or_pid1_rows_still_summarises(self):
        out = idp.task_sampler_lines(sampler_text())
        self.assertIn('pid1 no samples', out)
        self.assertFalse(any(l.startswith('run softirq') for l in out))


class RtaskPresenceTest(unittest.TestCase):
    def test_rtask_syscalls_and_pid_history_are_named(self):
        rsys = [
            (100.0, '101', '101', '16', 'servicemanager'),
            (101.0, '101', '101', '16', 'servicemanager'),
            (101.0, '101', '101', '0', 'servicemanager'),
            (102.0, '7', '7', 'running', 'ksoftirqd/0'),
        ]
        t_rows = [
            (100.0, '101', '101', 'servicemanager', 'R', 5, 'do_epoll_wait'),
            (100.0, '811', '811', 'system_server', 'S', 5, 'futex_wait'),
            (110.0, '1656', '1656', 'system_server', 'S', 5, 'futex_wait'),
            (110.0, '2000', '2000', 'surfaceflinger', 'S', 5, 'futex_wait'),
            (120.0, '2000', '2000', 'surfaceflinger', 'S', 5, 'futex_wait'),
            (120.0, '3000', '3000', 'android.hardwa', 'D', 5, 'binder_ioctl'),
        ]
        out = idp.rtask_lines(rsys, t_rows)
        self.assertIn('rtask comm=servicemanager samples=3 syscalls=16(ioctl):2,0(read):1', out)
        self.assertTrue(any(l.startswith('presence comm~system_server rows=2 first=100.0 last=110.0 pids=2 '
                                         'history=811@100.0 1656@110.0') for l in out), out)
        self.assertTrue(any(l.startswith('presence comm~surfaceflinger rows=2 first=110.0 last=120.0 pids=1')
                            for l in out), out)
        self.assertTrue(any(l == 'census comm=surfaceflinger rows=2 pids=1 first=110.0 last=120.0' for l in out), out)
        self.assertTrue(any(l == 'dstate comm~android.hardwa wchan=binder_ioctl count=1' for l in out), out)
        self.assertTrue(any(l.startswith('presence comm~android.hardwa rows=1 ') for l in out), out)


class Pid1WakeTest(unittest.TestCase):
    def test_voluntary_rate_and_mount_churn_from_p1w_rows(self):
        lines = [
            'P1W 100.00 vcs=10 nvcs=1 sched=1000000000 0 5 mcount=25 mbytes=1800',
            'P1W 105.00 vcs=60 nvcs=3 sched=1500000000 200000000 9 mcount=25 mbytes=1800',
            'P1W 110.00 vcs=110 nvcs=3 sched=2000000000 200000000 13 mcount=26 mbytes=1830',
        ]
        out = idp.pid1_wake_lines(lines)
        self.assertIn('pid1 wake lines=3 parsed=3 span_s=10.00', out)
        self.assertIn('pid1 wake voluntary_switches=100 rate_hz=10.00', out)
        self.assertIn('pid1 wake nonvoluntary_switches=2 rate_hz=0.20', out)
        self.assertIn('pid1 wake runtime_share=0.1000 wait_share=0.0200 timeslices=8', out)
        self.assertIn('pid1 mounts changed_samples=1 mcount_range=25-26', out)
        self.assertIn('pid1 mounts change uptime=110.00 mcount=25->26 mbytes=1800->1830', out)

    def test_flat_switches_with_rising_runtime_are_visible(self):
        lines = [
            'P1W 100.00 vcs=5 nvcs=0 sched=1000000000 0 4 mcount=25 mbytes=1800',
            'P1W 101.00 vcs=5 nvcs=0 sched=1900000000 0 9 mcount=25 mbytes=1800',
        ]
        out = idp.pid1_wake_lines(lines)
        self.assertIn('pid1 wake voluntary_switches=0 rate_hz=0.00', out)
        self.assertIn('pid1 wake runtime_share=0.9000 wait_share=0.0000 timeslices=5', out)
        self.assertIn('pid1 mounts changed_samples=0 mcount_range=25-25', out)

    def test_too_few_or_malformed_rows_are_reported_not_guessed(self):
        self.assertEqual(idp.pid1_wake_lines([]), ['pid1 wake lines=0 parsed=0 (need 2 parsed rows to rate)'])
        out = idp.pid1_wake_lines(['P1W 100.00 vcs=x nvcs=1 sched=1 2 3 mcount=1 mbytes=1'])
        self.assertEqual(out, ['pid1 wake lines=1 parsed=0 (need 2 parsed rows to rate)'])

    def test_unreadable_schedstat_keeps_switch_counts(self):
        out = idp.pid1_wake_lines([
            'P1W 100.00 vcs=4 nvcs=1 sched=- mcount=25 mbytes=1800',
            'P1W 110.00 vcs=14 nvcs=1 sched=- mcount=25 mbytes=1800',
        ])
        self.assertIn('pid1 wake voluntary_switches=10 rate_hz=1.00', out)
        self.assertIn('pid1 wake schedstat unavailable in these rows', out)




FAKE_CHECKSUM_DEBUGFS = r'''#!/usr/bin/env python3
import sys
args = sys.argv[1:]
cmd = args[args.index('-R') + 1]
if '-c' not in args:
    sys.stderr.write('debugfs 1.47.0\n' 'data.raw: Block bitmap checksum does not match bitmap while reading allocation bitmaps\n' 'ls: Filesystem not open\n')
    sys.exit(0)
if cmd == 'ls -p /':
    sys.stdout.write('/2/40755/0/0/./4096/\n/2/40755/0/0/anr/4096/\n')
elif cmd == 'ls -p /anr':
    sys.stdout.write('/12/100644/0/0/traces.txt/3/\n')
else:
    sys.stderr.write('ls: File not found by ext2_lookup\n')
'''


class CatastrophicFallbackTest(unittest.TestCase):
    """A checksum-damaged image is read with debugfs -c, and the report says so."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fake = Path(self.tmp.name) / 'debugfs'
        self.fake.write_text(FAKE_CHECKSUM_DEBUGFS)
        self.fake.chmod(0o755)
        self.orig = idp.debugfs_path
        idp.debugfs_path = lambda: str(self.fake)
        self.addCleanup(setattr, idp, 'debugfs_path', self.orig)
        idp.DEBUGFS_FALLBACKS.clear()

    def test_plain_refusal_falls_back_to_catastrophic_listing(self):
        raw = Path(self.tmp.name) / 'data.raw'
        raw.write_bytes(b'\0' * 2048)
        code, out, err = idp.run_debugfs(raw, 'ls -p /')
        self.assertEqual(code, 0)
        self.assertIn('anr', out.decode())
        self.assertIn('plain debugfs', err)
        self.assertEqual(idp.DEBUGFS_FALLBACKS, ['ls -p /'])

    def test_clean_image_never_uses_the_fallback(self):
        clean = Path(self.tmp.name) / 'clean.fake'
        clean.write_text('#!/bin/sh\necho "/2/40755/0/0/anr/4096/"\n')
        clean.chmod(0o755)
        idp.debugfs_path = lambda: str(clean)
        raw = Path(self.tmp.name) / 'data.raw'
        raw.write_bytes(b'\0' * 2048)
        code, out, err = idp.run_debugfs(raw, 'ls -p /')
        self.assertEqual(err, '')
        self.assertEqual(idp.DEBUGFS_FALLBACKS, [])


class PidOneEpollTest(unittest.TestCase):
    """PID 1's epoll_pwait arguments, its registered epoll set, and the socket
    names that say what each registered descriptor is."""

    def test_timeout_decodes_all_ones_as_minus_one_and_zero_as_zero(self):
        self.assertEqual(idp.timeout_ms('0xffffffffffffffff'), '-1')
        self.assertEqual(idp.timeout_ms('0x0'), '0')
        self.assertEqual(idp.timeout_ms('0x1f4'), '500')
        self.assertEqual(idp.timeout_ms('0xffffffff'), '-1')

    def test_epoll_arguments_are_counted_by_epfd_and_timeout(self):
        # /proc/<pid>/syscall prints the number, then arg0 (epfd) .. arg5, sp, pc.
        epoll = 'P1 {u} state=S wchan=ep_poll sc=281 0x3 0x7ffd0000 0x10 0xffffffffffffffff 0x0 0x0 0x7ffd1000 0x7f0000'
        zero = 'P1 {u} state=R wchan=- sc=281 0x3 0x7ffd0000 0x10 0x0 0x0 0x0 0x7ffd1000 0x7f0000'
        text = '\n'.join([epoll.format(u=67.1), epoll.format(u=67.2), zero.format(u=67.3),
                          'P1 67.4 state=R wchan=- sc=running']) + '\n'
        out = idp.task_sampler_lines(text)
        self.assertIn('pid1 epoll samples=3', out)
        self.assertIn('pid1 epoll epfd=3 timeout_ms=-1 count=2', out)
        self.assertIn('pid1 epoll epfd=3 timeout_ms=0 count=1', out)

    def test_epfd_names_targets_from_fdmap_and_reports_interest(self):
        text = '\n'.join([
            'FDMAP 0.1 fd=5 target=/dev/socket/property_service',
            'FDMAP 0.1 fd=10 target=/dev/kmsg',
            'EPFD 67.0 fds=4',
            'E 67.0 fd=4 tfd:        5 events:       19 data:     7f6a00000005  pos:0 ino:4763 sdev:b',
            'E 67.0 fd=4 tfd:       10 events:       1a data:     7f6a00000007  pos:0 ino:402 sdev:5',
            'E 67.5 fd=4 tfd:        5 events:       19 data:     7f6a00000005  pos:0 ino:4763 sdev:b',
            'E 67.5 fd=4 tfd:       10 events:       1a data:     7f6a00000007  pos:0 ino:402 sdev:5',
            'NETL 67.0 sk Eth Pid Groups Rmem Wmem Dump Locks Drops Inode',
            'NETL 67.0 ffff8800 15 0 00000001 0 0 0 2 0 4763',
        ]) + '\n'
        out = idp.task_sampler_lines(text)
        self.assertIn('pid1 epfd uptime=67.50 tfd_count=2 fdmap_entries=2', out)
        self.assertIn('pid1 epfd=4 tfd=5 interest=IN events=19 ino=4763 target=/dev/socket/property_service', out)
        self.assertIn('pid1 epfd=4 tfd=10 interest=PRI events=1a ino=402 target=/dev/kmsg', out)

    def test_interest_ignores_the_kernels_always_added_err_and_hup(self):
        # 0x19 is IN plus the kernel's ERR|HUP; 0x18 alone registers nothing.
        self.assertEqual(idp.interest_names('19'), 'IN')
        self.assertEqual(idp.interest_names('1a'), 'PRI')
        self.assertEqual(idp.interest_names('18'), 'none')
        self.assertEqual(idp.interest_names('5'), 'IN|OUT')
        self.assertEqual(idp.interest_names('zz'), '-')

    def test_fdmap_rows_parse_and_unknown_fd_falls_back_to_socket_name(self):
        rows = ['FDMAP 0.1 fd=0 target=/dev/null', 'FDMAP 0.1 fd=3 target=pipe:[1234]', 'FDMAP 0.1 bogus']
        self.assertEqual(idp.fdmap_from_lines(rows), {'0': '/dev/null', '3': 'pipe:[1234]'})
        out = idp.epfd_lines([(67.0, '4', {'tfd': '7', 'events': '1', 'ino': '900'})], {'900': 'unix path=/x'}, {})
        self.assertIn('pid1 epfd=4 tfd=7 interest=IN events=1 ino=900 target=unix path=/x', out)

    def test_fdinfo_type_lines_are_printed_beside_each_registered_tfd(self):
        text = '\n'.join([
            'EPFD 67.0 fds=4',
            'E 67.5 fd=4 tfd:        6 events:       19 data:     7f6a00000005  pos:0 ino:6 sdev:b',
            'FDI 67.0 fd=6 pos:\t0',
            'FDI 67.0 fd=6 eventfd-count:\t4',
            'FDI 67.5 fd=6 pos:\t0',
            'FDI 67.5 fd=6 eventfd-count:\t9',
            'FDI 67.5 fd=6 flags:\t02000002',
        ]) + '\n'
        out = idp.task_sampler_lines(text)
        self.assertIn('pid1 fdinfo fd=6 uptime=67.50 pos: 0; eventfd-count: 9; flags: 02000002', out)

    def test_tfd_without_fdinfo_row_says_so(self):
        text = 'EPFD 67.0 fds=4\nE 67.5 fd=4 tfd:        9 events:        1 data:  0 pos:0 ino:4 sdev:b\n'
        out = idp.task_sampler_lines(text)
        self.assertIn('pid1 fdinfo fd=9 none in the latest full snapshot', out)

    def test_no_epoll_lines_is_reported_not_guessed(self):
        out = idp.task_sampler_lines(sampler_text())
        self.assertIn('pid1 epfd no tfd entries sampled', out)
        self.assertIn('pid1 epoll no epoll_pwait arguments sampled', out)


if __name__ == '__main__':
    unittest.main()
