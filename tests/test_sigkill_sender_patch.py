import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PATCH = ROOT / 'scripts' / 'patch_sigkill_sender.py'
ANCHOR = (
    "\tlockdep_assert_held(&t->sighand->siglock);\n"
    "\n"
    "\tresult = TRACE_SIGNAL_IGNORED;\n"
)
FAKE_SIGNAL_C = (
    "static int __send_signal_locked(int sig, struct kernel_siginfo *info,\n"
    "\t\t\t\t struct task_struct *t, enum pid_type type)\n"
    "{\n"
    "\tint result;\n\n" + ANCHOR + "\treturn result;\n}\n"
)


class SigkillSenderPatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        (self.tmp / 'kernel').mkdir()
        (self.tmp / 'kernel' / 'signal.c').write_text(FAKE_SIGNAL_C)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_patch(self):
        return subprocess.run([sys.executable, str(PATCH)], cwd=self.tmp,
                              capture_output=True, text=True)

    def test_applies_once_with_both_sender_lines(self):
        first = self.run_patch()
        self.assertEqual(first.returncode, 0, first.stderr)
        src = (self.tmp / 'kernel' / 'signal.c').read_text()
        self.assertEqual(src.count('printk(KERN_EMERG \"NEXUS_SIGKILL_SENDER'), 1)
        self.assertEqual(src.count('printk(KERN_EMERG \"NEXUS_SIGTERM_SENDER'), 1)
        self.assertIn('if (sig == SIGKILL) {', src)
        self.assertIn('if (sig == SIGTERM && t == t->group_leader', src)
        self.assertIn('"surfaceflinger", 14', src)
        self.assertIn('"nexus-sf-wait", 13', src)
        self.assertIn('dump_stack();', src)
        second = self.run_patch()
        self.assertEqual(second.returncode, 1)

    def test_sigterm_block_is_printing_only(self):
        self.run_patch()
        src = (self.tmp / 'kernel' / 'signal.c').read_text()
        block = src[src.index('if (sig == SIGTERM'):src.index('result = TRACE_SIGNAL_IGNORED;')]
        self.assertNotIn('return', block)
        self.assertNotIn('force_sig', block)
        self.assertNotIn('goto', block)
        self.assertNotIn('result =', block)

    def test_sigterm_is_only_logged_for_sf_group_leaders(self):
        self.run_patch()
        src = (self.tmp / 'kernel' / 'signal.c').read_text()
        self.assertIn('t == t->group_leader', src)


if __name__ == '__main__':
    unittest.main()
