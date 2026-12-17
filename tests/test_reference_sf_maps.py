import importlib.util
from pathlib import Path
import sys
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'guest-os/tools'
sys.path.insert(0, str(TOOLS))
spec = importlib.util.spec_from_file_location('reference_sf_maps', TOOLS / 'stage_reference_sf_maps.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class ReferenceSfMapTests(unittest.TestCase):
    def test_insertion_is_opt_in_unique_and_fail_closed(self):
        original = b'header\n' + m.trace.WORKER + m.MARKER + b'tail\n'
        sampler = (TOOLS / 'diagnostic_sf_maps.sh').read_bytes()
        output = m.transform(original, sampler)
        self.assertEqual(output.count(m.TAG), 1)
        self.assertIn(sampler, output)
        self.assertIn(original.replace(m.MARKER, b''), output.replace(m.MARKER + b'echo ' + m.TAG + b'\n(\n' + sampler + b'\n) &\n', b''))
        probe = (TOOLS / 'diagnostic_settings_probe.sh').read_bytes()
        probed = m.transform(original, sampler, settings_script=probe)
        self.assertIn(b'NEXUS_SETTINGS_PROBE_LAUNCH', probed)
        self.assertIn(probe, probed)
        self.assertNotIn(b'NEXUS_SETTINGS_PROBE_LAUNCH', output)
        with self.assertRaises(ValueError):
            m.transform(original, sampler, settings_script=b'bad probe')
        caller_logged = m.transform(original, sampler, caller_log=True)
        self.assertIn(b'NEXUS_UNMAP_LOG_COLLECTOR_LAUNCH', caller_logged)
        self.assertIn(b'-s NexusUnmapCaller:V', caller_logged)
        self.assertNotIn(b'NEXUS_UNMAP_LOG_COLLECTOR_LAUNCH', output)
        tracer = (TOOLS / 'diagnostic_sf_strace.sh').read_bytes()
        traced = m.transform(original, sampler, tracer)
        self.assertIn(b'NEXUS_SF_STRACE_COLLECTOR_LAUNCH', traced)
        self.assertIn(tracer, traced)
        self.assertNotIn(b'NEXUS_SF_STRACE_COLLECTOR_LAUNCH', output)
        with self.assertRaises(ValueError):
            m.transform(original, sampler, b'bad tracer')
        with self.assertRaises(ValueError):
            m.transform(output, sampler)
        with self.assertRaises(ValueError):
            m.transform(m.MARKER, sampler)
        with self.assertRaises(ValueError):
            m.transform(original, b'not a script')


if __name__ == '__main__':
    unittest.main()
