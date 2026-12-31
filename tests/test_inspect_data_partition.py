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


if __name__ == '__main__':
    unittest.main()
