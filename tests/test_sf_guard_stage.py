import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('sf_guard', Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_sf_guard.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class TestSurfaceFlingerGuard(unittest.TestCase):
    def test_exact_service_only(self):
        rc = (b'service surfaceflinger /system/bin/surfaceflinger\n'
              b'    class core animation\n    user system\n'
              b'    onrestart restart zygote\n')
        out = m.inject(rc)
        self.assertIn(b'    setenv LD_PRELOAD /system/lib64/libnexus_sf_guard.so\n', out)
        self.assertIn(b'    class core animation\n', out)
        # Boot DY3: SF registering before the composer's pipeline attach lost
        # the initial hotplug and every framework boot wedged in
        # DisplayManagerService.onBootPhase until the Watchdog killed it; the
        # start must be gated by the wait wrapper instead of the direct binary.
        self.assertIn(b'service surfaceflinger /system/bin/nexus-sf-wait.sh\n', out)
        self.assertNotIn(b'service surfaceflinger /system/bin/surfaceflinger\n', out)
        # The wrapper the rc now points at execs the real binary after a
        # wall-clock gate; its one console token is on the allow-list.
        self.assertIn(b'NEXUS_DIAG_SF_GATE', m.SF_WAIT_SH)
        self.assertIn(b'exec /system/bin/surfaceflinger', m.SF_WAIT_SH)
        self.assertIn(b'deadline_s=60', m.SF_WAIT_SH)
        # The zygote restart cascade must be gone: one SF composition crash
        # (SwiftShader Reactor JIT, boot 50996940584 tombstone_01) must be a
        # bounded SF retry, not a framework reset.
        self.assertNotIn(b'onrestart restart zygote', out)
        with self.assertRaises(ValueError):
            m.inject(out)
        with self.assertRaises(ValueError):
            m.inject(rc + rc)
        with self.assertRaises(ValueError):
            m.inject(b'service other /system/bin/surfaceflinger\n')
        # A service without the cascade line is rejected rather than silently
        # staged: the exact image rc is a precondition of this diagnostic.
        no_cascade = rc.replace(b'    onrestart restart zygote\n', b'')
        with self.assertRaises(ValueError):
            m.inject(no_cascade)


class TestSfWaitGate(unittest.TestCase):
    """Boot 53269579210: the old gate forked grep and sleep per iteration and
    never logged an outcome. The loop must fork nothing, and its only console
    write must be the allow-listed token."""

    def _loop(self):
        text = m.SF_WAIT_SH.decode()
        return text[text.index('count=0'):text.index('kill "$ticker"')]

    def test_loop_forks_nothing(self):
        loop = self._loop().replace('$((', '')  # arithmetic, not a fork
        for cmd in ('grep', 'pidof', 'timeout', 'cat ', 'cut ', 'sed ', 'sleep', '$(', 'date'):
            self.assertNotIn(cmd, loop, cmd)

    def test_gate_is_wall_clock_bounded_and_unconditional(self):
        text = m.SF_WAIT_SH.decode()
        self.assertIn('-ge "$deadline"', text)
        # The exec is the last statement: every path, including the FIFO error
        # and the ticker's kick, reaches it.
        self.assertTrue(text.rstrip().endswith('exec /system/bin/surfaceflinger'))
        # Two execs: the no-pacing fallback and the main exit. Both start SF.
        self.assertEqual(text.count('exec /system/bin/surfaceflinger'), 2)

    def test_only_console_write_is_the_allowlisted_token(self):
        writes = [l for l in m.SF_WAIT_SH.decode().split('\\n') if '/dev/kmsg' in l]
        self.assertTrue(writes)
        for line in writes:
            self.assertIn('NEXUS_DIAG_SF_GATE', line)
        self.assertNotIn('NEXUS_SF_WAIT_', m.SF_WAIT_SH.decode())

    def test_gate_has_no_clients_table_probe(self):
        # Boot 53283465455: /sys/kernel/debug/dri/0/clients does not exist in
        # this guest, so a master probe can never report master.
        code = '\n'.join(l for l in m.SF_WAIT_SH.decode().split('\n') if not l.lstrip().startswith('#'))
        for token in ('debugfs', 'clients', 'probe', 'state='):
            self.assertNotIn(token, code, token)

    def test_ticker_carries_its_own_kick(self):
        # Without the probe's kick, a stalled ticker would block the FIFO read
        # forever and SurfaceFlinger would never start.
        text = m.SF_WAIT_SH.decode()
        self.assertIn('echo kick', text)
        self.assertIn('kick', text.split('while :; do')[1])

    def _drm(self):
        spec2 = importlib.util.spec_from_file_location('drm_vendor', Path(__file__).resolve().parents[1] / 'guest-os/tools/stage_drm_vendor.py')
        d = importlib.util.module_from_spec(spec2)
        spec2.loader.exec_module(d)
        return d

    def test_marker_is_written_only_by_the_attach_watcher(self):
        # Boot 53283465455: a composer process is not proof of attach. Two
        # writers touched the marker at ~52 s and the gate opened on it.
        text = self._drm().DIAG_SH.decode()
        touches = [l.strip() for l in text.split('\n') if 'touch /data/local/tmp/nexus-pipeline-ready' in l]
        self.assertEqual(len(touches), 1, touches)
        idx = text.index(touches[0])
        self.assertIn('Attaching pipeline', text[idx - 600:idx])

    def test_marker_is_cleared_at_boot(self):
        text = self._drm().DIAG_SH.decode()
        self.assertIn('rm -f /data/local/tmp/nexus-pipeline-ready', text)
        self.assertLess(text.index('rm -f /data/local/tmp/nexus-pipeline-ready'),
                        text.index('touch /data/local/tmp/nexus-pipeline-ready'))


if __name__ == '__main__':
    unittest.main()


class TestZygotePreload(unittest.TestCase):
    """The zygote patch must land in every rc init could read.

    Boot 52658019320: the first candidate matched was init.zygote64_32.rc, but
    init imports init.zygote64.rc, so the zygote never preloaded the shim and
    the launcher forked without it.
    """

    BLOCK = (b'service zygote /system/bin/app_process64 -Xzygote /system/bin --zygote --start-system-server\n'
             b'    class main\n    priority -20\n    user root\n'
             b'    socket zygote stream 660 root system\n'
             b'service zygote_secondary /system/bin/app_process32 -Xzygote /system/bin --zygote --socket-name=zygote_secondary\n'
             b'    class main\n')

    def test_candidates_cover_the_file_init_imports(self):
        # init.zygote64.rc is what ro.zygote=zygote64 imports on this image.
        self.assertIn('/system/etc/init/hw/init.zygote64.rc', m.ZYGOTE_RC_CANDIDATES)
        self.assertIn('/system/etc/init/hw/init.zygote64_32.rc', m.ZYGOTE_RC_CANDIDATES)

    def test_adds_guard_and_jit_keep_when_no_preload_exists(self):
        out = m.zygote_with_preload(self.BLOCK, jit_keep=True, guard=True)
        self.assertIn(b'    setenv LD_PRELOAD /system/lib64/libnexus_sf_guard.so:/system/lib64/libnexus_jit_keep.so\n', out)
        self.assertIn(b'setenv MALLOC_CONF retain:true', out)
        self.assertEqual(out.count(b'libnexus_sf_guard.so'), 1)

    def test_guard_only_without_jit_keep(self):
        out = m.zygote_with_preload(self.BLOCK, jit_keep=False, guard=True)
        self.assertIn(b'    setenv LD_PRELOAD /system/lib64/libnexus_sf_guard.so\n', out)
        self.assertNotIn(b'jit_keep', out)

    def test_secondary_zygote_is_not_touched(self):
        out = m.zygote_with_preload(self.BLOCK, jit_keep=True, guard=True)
        secondary = out[out.index(b'service zygote_secondary'):]
        self.assertNotIn(b'LD_PRELOAD', secondary)

    def test_appends_to_an_existing_preload_line(self):
        rc = self.BLOCK.replace(b'    class main\n    priority',
                                b'    setenv LD_PRELOAD /system/lib64/libfoo.so\n    class main\n    priority', 1)
        out = m.zygote_with_preload(rc, jit_keep=True, guard=True)
        self.assertIn(b'setenv LD_PRELOAD /system/lib64/libfoo.so:/system/lib64/libnexus_sf_guard.so:/system/lib64/libnexus_jit_keep.so', out)

    def test_refuses_a_second_guard(self):
        out = m.zygote_with_preload(self.BLOCK, jit_keep=True)
        with self.assertRaises(ValueError):
            m.zygote_with_preload(out, jit_keep=True)

    def test_refuses_a_file_without_the_64bit_block(self):
        with self.assertRaises(ValueError):
            m.zygote_with_preload(b'service zygote_secondary /system/bin/app_process32\n', jit_keep=True)

    def test_default_zygote_preloads_jit_keep_only(self):
        # Boot 52689360372: with the guard in the zygote, EGL init stalled.
        self.assertFalse(m.ZYGOTE_PRELOAD_GUARD)
        out = m.zygote_with_preload(self.BLOCK, jit_keep=True)
        self.assertIn(b'    setenv LD_PRELOAD /system/lib64/libnexus_jit_keep.so\n', out)
        self.assertNotIn(b'libnexus_sf_guard.so', out)

    def test_default_refuses_nothing_to_preload(self):
        with self.assertRaises(ValueError):
            m.zygote_with_preload(self.BLOCK, jit_keep=False)
