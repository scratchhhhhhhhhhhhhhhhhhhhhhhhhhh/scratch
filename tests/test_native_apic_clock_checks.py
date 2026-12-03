import unittest
from native_apic_clock_checks import checks, frequencies, interval_checks


def clock(ns1=2_200_000_000, t1lo=3_400_000_000, t1hi=3_400_100_000):
    values=(1_000_000_000,ns1,1_000_000_000,1_000_100_000,t1lo,t1hi)
    return 'NEXUS_CLOCK_INTERVAL '+ ' '.join(f'{k}={v:016x}' for k,v in zip(('ns0','ns1','t0lo','t0hi','t1lo','t1hi'),values))+'\n'


def window(stage, host, exp, coal, pit=5, periodic='false', starts=2, lvt='ee', initial=100, service='0,0'):
    return (f'NATIVE_TIMER_WINDOW stage={stage} host_ns={host} cpus=2 pit_periodic={periodic} '
            f'pit_periodic_starts={starts} pit_coalesced={pit} lapic_lvt=0x{lvt} '
            f'lapic_initial={initial} lapic_expirations={exp} lapic_coalesced={coal} lapic_service={service}\n')


class ClockOracleTests(unittest.TestCase):
    def setUp(self):
        self.hz='NATIVE_TSC_OBSERVE phase=created cpu=0 register=tsc hr=0x0 value=0x0 before_ns=0 after_ns=1 hz=2000000000\n'
        self.begin=window('begin',1_000_000_000,'12,13','2,3')
        self.end=window('end',2_210_000_000,'13,14','2,3')

    def oracle(self, serial=None, tail=None):
        return interval_checks(clock() if serial is None else serial,
                               self.hz+self.begin+(self.end if tail is None else tail))

    def test_complete_valid_interval(self):
        self.assertTrue(all(self.oracle().values()))

    def test_missing_malformed_or_duplicate_samples_fail_closed(self):
        self.assertFalse(interval_checks('', '')['monotonic_tsc_interval_agrees'])
        self.assertFalse(self.oracle(serial=clock().replace('ns0=', 'ns0=zz'))['monotonic_tsc_interval_agrees'])
        self.assertFalse(self.oracle(serial=clock()*2)['monotonic_tsc_interval_agrees'])
        self.assertFalse(self.oracle(serial=clock().replace('t1hi=', 't1hi=x'))['monotonic_tsc_interval_agrees'])
        self.assertFalse(self.oracle(serial=clock().replace('\n','f\n'))['monotonic_tsc_interval_agrees'])
        self.assertFalse(self.oracle(tail='')['post_handoff_timer_window'])
        self.assertFalse(self.oracle(tail=self.end+self.end)['post_handoff_timer_window'])
        self.assertFalse(self.oracle(tail=self.end.replace('\n','junk\n'))['post_handoff_timer_window'])
        self.assertFalse(self.oracle(tail=self.end.replace('13,14','13'))['post_handoff_timer_window'])
        self.assertFalse(self.oracle(tail=self.end.replace('13,14','13,,14'))['post_handoff_timer_window'])
        self.assertFalse(interval_checks(clock(),self.begin+self.end)['monotonic_tsc_interval_agrees'])

    def test_post_handoff_and_counter_consistency_required(self):
        for end in (window('end',2_210_000_000,'13,14','2,3',periodic='true'),
                    window('end',2_210_000_000,'13,14','2,3',starts=3),
                    window('end',2_210_000_000,'13,14','2,3',lvt='100ee'),
                    window('end',2_210_000_000,'13,14','2,3',initial=0),
                    window('end',1_000_000_001,'13,14','2,3')):
            self.assertFalse(self.oracle(tail=end)['post_handoff_timer_window'])
        for end in (window('end',2_210_000_000,'12,13','2,3'),
                    window('end',2_210_000_000,'11,14','2,3'),
                    window('end',2_210_000_000,'13,14','3,9'),
                    window('end',2_210_000_000,'20,20','5,6'),
                    window('end',2_210_000_000,'13,14','2,3',pit=4)):
            self.assertFalse(self.oracle(tail=end)['interval_no_unproven_coalescing'])
        self.assertFalse(self.oracle(tail=window('end',2_210_000_000,'20,20','4,5'))['interval_no_unproven_coalescing'])
        self.assertTrue(self.oracle(tail=window('end',2_210_000_000,'20,20','4,5',service='2,2'))['interval_no_unproven_coalescing'])
        self.assertFalse(self.oracle(tail=window('end',2_210_000_000,'20,20','4,5',service='2,3'))['interval_no_unproven_coalescing'])
        self.assertFalse(self.oracle(tail=window('end',2_210_000_000,'20,20','4,5',pit=6,service='2,2'))['interval_no_unproven_coalescing'])

    def test_bad_clock_and_wide_brackets_fail(self):
        self.assertFalse(self.oracle(serial=clock(ns1=2_100_000_000))['monotonic_tsc_interval_agrees'])
        self.assertFalse(self.oracle(serial=clock(t1lo=1_000_000_001))['monotonic_tsc_interval_agrees'])
        self.assertFalse(self.oracle(serial=clock(t1hi=3_420_000_001))['monotonic_tsc_interval_agrees'])
        self.assertFalse(self.oracle(serial=clock(ns1=999_999_999))['monotonic_tsc_interval_agrees'])

    def test_frequency_observations_do_not_claim_host_invariance(self):
        result = frequencies('tsc: Detected 2445.425 MHz processor\n'
                             'tsc: Refined TSC clocksource calibration: 2445.426 MHz\n',
                             'NATIVE_TSC_OBSERVE phase=created cpu=0 register=tsc hr=0x0 hz=2445425222\n')
        self.assertEqual(result['whp_reported_hz'], 2445425222)
        self.assertEqual(result['guest_detected_mhz'], 2445.425)
        self.assertEqual(result['guest_refined_mhz'], 2445.426)
        self.assertLess(abs(result['detected_minus_whp_ppm']), 1)
        self.assertIsNone(frequencies('', '')['detected_minus_whp_ppm'])

    def test_final_clock_and_watchdog_warnings(self):
        success = ('clocksource: Switched to clocksource tsc-early\n'
                   'NEXUS_MONOTONIC_4096_NO_BACKWARD_SUBMS_DELTA\n')
        self.assertTrue(all(checks(success).values()))
        self.assertFalse(checks(success + 'clocksource: Switched to clocksource refined-jiffies\n')['tsc_final_clocksource'])
        self.assertFalse(checks(success + "clocksource: Marking clocksource 'tsc-early' as unstable\n")['no_tsc_unstable'])
        self.assertFalse(checks(success + 'clocksource: timekeeping watchdog on CPU0: Marking clocksource as unstable\n')['no_watchdog_skew'])
        self.assertFalse(checks(success + 'clocksource: watchdog: skew is too large\n')['no_watchdog_skew'])
        self.assertFalse(checks(success + 'clocksource: watchdog: wd_nsec: 123 cs_nsec: 456\n')['no_watchdog_skew'])
        self.assertFalse(checks('clocksource: Switched to clocksource tsc\n')['submillisecond_monotonic'])
        self.assertFalse(checks('')['tsc_final_clocksource'])


if __name__ == '__main__':
    unittest.main()
