import unittest
from native_apic_clock_checks import checks, frequencies, pit_checks


class ClockOracleTests(unittest.TestCase):
    def test_active_pit_coalescing_must_be_observed_and_bounded(self):
        key = 'pit_active_coalescing_bounded'
        self.assertFalse(pit_checks('')[key])
        self.assertFalse(pit_checks('NATIVE_PIT_DIAG backlog=0')[key])
        self.assertFalse(pit_checks('NATIVE_PIT_DIAG active_generated=10 coalesced_active=9 inactive_generated=100 pulses=1')[key])
        self.assertTrue(pit_checks('NATIVE_PIT_DIAG active_generated=10 coalesced_active=4 inactive_generated=100 pulses=6')[key])
        self.assertFalse(pit_checks('NATIVE_PIT_DIAG active_generated=10 coalesced_active=4 inactive_generated=100 pulses=7')[key])
        self.assertFalse(pit_checks('NATIVE_PIT_DIAG active_generated=0 coalesced_active=0 inactive_generated=10 pulses=0')[key])

    def test_frequency_observations_do_not_claim_host_invariance(self):
        result = frequencies('tsc: Detected 2445.425 MHz processor\n'
                             'tsc: Refined TSC clocksource calibration: 2445.426 MHz\n',
                             'NATIVE_TSC_OBSERVE phase=created cpu=0 register=tsc hr=0x0 hz=2445425222\n')
        self.assertEqual(result['whp_reported_hz'], 2445425222)
        self.assertEqual(result['guest_detected_mhz'], 2445.425)
        self.assertEqual(result['guest_refined_mhz'], 2445.426)
        self.assertLess(abs(result['detected_minus_whp_ppm']), 1)
        self.assertIsNone(frequencies('', '')['detected_minus_whp_ppm'])

    def test_final_clock_and_all_markers_are_required(self):
        success = ('clocksource: Switched to clocksource tsc-early\n'
                   'NEXUS_MONOTONIC_4096_NO_BACKWARD_SUBMS_DELTA\n')
        self.assertTrue(all(checks(success).values()))
        self.assertFalse(checks(success + 'clocksource: Switched to clocksource refined-jiffies\n')['tsc_final_clocksource'])
        self.assertFalse(checks(success + "clocksource: Marking clocksource 'tsc-early' as unstable\n")['no_tsc_unstable'])
        self.assertFalse(checks('clocksource: Switched to clocksource tsc\n')['submillisecond_monotonic'])
        self.assertFalse(checks('')['tsc_final_clocksource'])


if __name__ == '__main__':
    unittest.main()
