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
        # The wrapper the rc now points at carries the marker log line and
        # execs the real binary after the gate (600 s budget, then start
        # anyway so a dead composer degrades instead of hanging).
        self.assertIn(b'NEXUS_SF_WAIT_PIPELINE_READY', m.SF_WAIT_SH)
        self.assertIn(b'exec /system/bin/surfaceflinger', m.SF_WAIT_SH)
        self.assertIn(b'-lt 600', m.SF_WAIT_SH)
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


if __name__ == '__main__':
    unittest.main()
