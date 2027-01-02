"""Host-only parser tests: these do not exercise a guest or player input."""
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parent / 'guest' / 'native_input_exact.c'
# Linux x86-64 struct input_event: timeval, type, code, value.
RECORD = struct.Struct('@llHHi')
EVENTS = [
    (1, 30, 1), (0, 0, 0),
    (1, 30, 2), (0, 0, 0),
    (1, 30, 0), (0, 0, 0),
    (1, 30, 1), (0, 0, 0),
    (2, 0, 10), (2, 1, -5), (0, 0, 0),
    (1, 330, 1), (3, 57, 1), (3, 0, 4511), (3, 1, 3665),
    (3, 53, 4511), (3, 54, 3665), (1, 272, 1), (0, 0, 0),
    (2, 0, 10), (2, 1, 10), (0, 0, 0),
    (3, 0, 4921), (3, 1, 4212), (3, 53, 4921), (3, 54, 4212), (0, 0, 0),
    (2, 8, 1), (0, 0, 0), (3, 57, -1), (1, 30, 0),
    (1, 272, 0), (1, 330, 0), (0, 0, 0),
    (1, 330, 1), (3, 57, 1), (3, 0, 16424), (3, 1, 16438),
    (3, 53, 16424), (3, 54, 16438), (1, 272, 1), (0, 0, 0),
    (3, 57, -1), (1, 330, 0), (1, 272, 0), (0, 0, 0),
]


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('cc') and RECORD.size == 24,
                     'requires a 64-bit Linux C compiler and input headers')
class ExactReaderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.exe = str(Path(cls.directory.name) / 'input-exact')
        flags = ['cc', '-std=c11', '-D_GNU_SOURCE', '-Wall', '-Wextra', '-Werror']
        subprocess.run(flags + ['-DNEXUS_INPUT_STREAM_TEST', str(SOURCE), '-o', cls.exe], check=True)
        cls.guest_exe = str(Path(cls.directory.name) / 'input-exact-guest')
        subprocess.run(flags + [str(SOURCE), '-o', cls.guest_exe], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def run_reader(self, events, close_early=False):
        # /proc/self/fd/0 gives the reader a real fd to open; keeping the writer
        # open ensures poll checks an idle stream rather than a pipe EOF.
        proc = subprocess.Popen([self.exe, '--test-stream', '/proc/self/fd/0'], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(proc.stdout.readline(), b'NEXUS_LIVE_INPUT_OPEN_OK\n')
            proc.stdin.write(b''.join(RECORD.pack(0, 0, *event) for event in events))
            proc.stdin.flush()
            if close_early:
                proc.stdin.close()
            proc.wait(timeout=3)
            out, err = proc.stdout.read(), proc.stderr.read()
            return proc.returncode, out, err
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if not proc.stdin.closed:
                proc.stdin.close()
            proc.stdout.close()
            proc.stderr.close()

    def test_exact_sequence_and_idle(self):
        code, out, err = self.run_reader(EVENTS)
        self.assertEqual(code, 0)
        self.assertEqual(err, b'')
        lines = out.decode().splitlines()
        self.assertEqual(lines[-1], 'NEXUS_LIVE_INPUT_EXACT_OK')
        self.assertEqual(lines[:-1], [
            f'NEXUS_LIVE_INPUT_EVENT index={i} type={event[0]} code={event[1]} value={event[2]}'
            for i, event in enumerate(EVENTS)
        ])

    def test_unexpected_first_record_is_logged_and_rejected(self):
        code, out, err = self.run_reader([(2, 0, -300)] + EVENTS)
        self.assertNotEqual(code, 0)
        self.assertEqual(err, b'')
        self.assertIn(b'NEXUS_LIVE_INPUT_EVENT index=0 type=2 code=0 value=-300\n', out)
        self.assertIn(b'NEXUS_LIVE_INPUT_MISMATCH event 0: got (2,0,-300), expected (1,30,1)\n', out)
        self.assertNotIn(b'EXACT_OK', out)

    def test_wrong_signed_delta_is_rejected(self):
        events = EVENTS.copy()
        events[9] = (2, 1, 0)
        code, out, err = self.run_reader(events)
        self.assertNotEqual(code, 0)
        self.assertNotIn(b'EXACT_OK', out)
        self.assertIn(b'NEXUS_LIVE_INPUT_EVENT index=9 type=2 code=1 value=0', out)
        self.assertEqual(err, b'')
        self.assertIn(b'NEXUS_LIVE_INPUT_MISMATCH event 9:', out)

    def test_missing_release_or_syn_is_rejected(self):
        for events in (EVENTS[:-2] + EVENTS[-1:], EVENTS[:-1]):
            with self.subTest(events=events):
                code, out, _ = self.run_reader(events, close_early=True)
                self.assertNotEqual(code, 0)
                self.assertNotIn(b'EXACT_OK', out)

    def test_guest_build_has_no_stream_bypass(self):
        proc = subprocess.run([self.guest_exe, '--test-stream', '/proc/self/fd/0'], input=b'',
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn(b'NEXUS_LIVE_INPUT_OPEN_OK', proc.stdout)

    def test_a_pipe_is_not_accepted_as_an_evdev_device(self):
        proc = subprocess.run([self.guest_exe, '/proc/self/fd/0'], input=b'',
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn(b'NEXUS_LIVE_INPUT_OPEN_OK', proc.stdout)
        self.assertIn(b'evdev identity', proc.stderr)

    def test_extra_idle_event_is_rejected(self):
        code, out, err = self.run_reader(EVENTS + [(2, 0, 1)])
        self.assertNotEqual(code, 0)
        self.assertNotIn(b'EXACT_OK', out)
        self.assertEqual(err, b'')
        self.assertIn(b'NEXUS_LIVE_INPUT_UNEXPECTED type=2 code=0 value=1\n', out)


if __name__ == '__main__':
    unittest.main()
