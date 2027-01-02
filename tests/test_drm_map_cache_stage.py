import importlib.util
from pathlib import Path
import sys
import unittest
TOOLS = Path(__file__).resolve().parents[1] / 'guest-os/tools'
sys.path.insert(0, str(TOOLS))
spec = importlib.util.spec_from_file_location('mapcache_stage', TOOLS / 'stage_drm_map_cache.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

SERVICE = b'service surfaceflinger /system/bin/surfaceflinger\n    class core animation\n    group graphics drmrpc\n'
GUARD = b'service surfaceflinger /system/bin/surfaceflinger\n    setenv LD_PRELOAD /system/lib64/libnexus_sf_guard.so\n    class core\n'
SCRIPT = b'echo NEXUS_GRAPHICS_DIAG_BEGIN\n( sampler ) &\n'


class MapCacheStageTests(unittest.TestCase):
    def test_preload_inserted_after_service_without_existing_preload(self):
        out = m.inject_preload(SERVICE)
        self.assertIn(b'service surfaceflinger /system/bin/surfaceflinger\n    console\n    rlimit stack 67108864 67108864\n    setenv LD_PRELOAD /system/lib64/libnexus_drm_mapcache.so\n    class core animation\n', out)
        self.assertIn(b'rlimit stack 67108864 67108864', out)
        self.assertIn(b'group graphics drmrpc log\n', out)
        self.assertIn(b'pidof surfaceflinger', m.WORKER)
        self.assertIn(b'/proc/$sf/environ', m.WORKER)
        with self.assertRaises(ValueError):
            m.inject_preload(out)

    def test_preload_appended_to_existing_chain(self):
        out = m.inject_preload(GUARD)
        self.assertIn(b'setenv LD_PRELOAD /system/lib64/libnexus_sf_guard.so:/system/lib64/libnexus_drm_mapcache.so', out)
        with self.assertRaises(ValueError):
            m.inject_preload(out)

    def test_preload_refuses_unexpected_service(self):
        with self.assertRaises(ValueError):
            m.inject_preload(b'service bootanim /system/bin/bootanim\n')

    def test_collector_injected_once_after_marker(self):
        out = m.inject_collector(SCRIPT)
        self.assertIn(m.TAG, out)
        self.assertTrue(out.startswith(m.MARKER + b'echo ' + m.TAG + b'\n'))
        self.assertIn(b'-s NexusMapCache:V', out)
        with self.assertRaises(ValueError):
            m.inject_collector(out)
        with self.assertRaises(ValueError):
            m.inject_collector(b'echo nothing here\n')

    def test_worker_runs_ld_preload_discriminators(self):
        self.assertIn(b'/system/lib64/libnexus_mapcache_minimal.so', m.WORKER)
        self.assertIn(b'/data/nexus-minimal-ctor-test.log', m.WORKER)
        self.assertIn(b'/data/nexus-minimal-ctor-test-late.log', m.WORKER)
        # The full shim is never preloaded into test shells: its constructor
        # completes there but the shell never reaches main, and boots that ran
        # those tests went silent mid-boot (boots 50411800443/50415240298).
        self.assertNotIn(b'LD_PRELOAD=/system/lib64/libnexus_drm_mapcache.so timeout', m.WORKER)
        self.assertNotIn(b'libnexus_drm_mapcache.so:/system/lib64/libnexus_mapcache_minimal.so', m.WORKER)


if __name__ == '__main__':
    unittest.main()
