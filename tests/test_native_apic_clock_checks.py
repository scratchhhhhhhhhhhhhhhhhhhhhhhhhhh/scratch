import unittest
from native_apic_clock_checks import checks


class ClockOracleTests(unittest.TestCase):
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
