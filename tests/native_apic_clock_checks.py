"""Oracles for Linux clock evidence; no inference that watchdog is correct."""
import re


def checks(text):
    selected = re.findall(r'clocksource: Switched to clocksource ([^\s]+)', text)
    return {
        'tsc_final_clocksource': bool(selected) and selected[-1] in ('tsc', 'tsc-early'),
        'no_tsc_unstable': not re.search(r"(?:Marking TSC unstable|Marking clocksource 'tsc(?:-early)?' as unstable)", text, re.I),
        'no_watchdog_skew': not re.search(r'(?:watchdog[^\n]*(?:skew|wd_nsec|cs_nsec)|(?:skew|wd_nsec|cs_nsec)[^\n]*watchdog|timekeeping watchdog on CPU)' , text, re.I),
        'no_kernel_lockup_or_hung_task': not re.search(r'(?:soft[ -]?lockup|hard[ -]?lockup|hung[ _-]?task|task [^\n]* blocked for more than)', text, re.I),
        'submillisecond_monotonic': 'NEXUS_MONOTONIC_4096_NO_BACKWARD_SUBMS_DELTA' in text,
    }


def frequencies(serial, stderr):
    """Report measured guest text versus WHP's capability, not host invariance."""
    host = re.search(r'NATIVE_TSC_OBSERVE phase=created cpu=0 register=tsc .*? hz=(\d+)', stderr)
    detected = re.search(r'tsc: Detected ([\d.]+) MHz processor', serial)
    refined = re.search(r'tsc: Refined TSC clocksource calibration: ([\d.]+) MHz', serial)
    hz = int(host.group(1)) if host else None
    def mhz(match):
        return float(match.group(1)) if match else None
    guest = mhz(detected)
    return {'whp_reported_hz': hz, 'guest_detected_mhz': guest,
            'guest_refined_mhz': mhz(refined),
            'detected_minus_whp_ppm': ((guest * 1_000_000 / hz - 1) * 1_000_000)
            if guest is not None and hz else None}


def interval_checks(serial, stderr):
    """Guest post-boot MONOTONIC/RDTSC comparison; fail closed on missing data.

    The guest samples on an affinity-pinned vCPU after PID1 starts and brackets
    each clock syscall with serialized RDTSC. WHP's reported TSC rate converts
    the cycles. The nearest point of the bracket must agree to strictly less
    than 2%; each read bracket is limited to 5 ms and the guest elapsed time
    must be 1--10 s. If Linux uses TSC as its clocksource the two observations
    are correlated, not independent proof of wall-clock accuracy.
    """
    result={'monotonic_tsc_interval_agrees':False}
    pattern=(r'NEXUS_CLOCK_INTERVAL ns0=([0-9a-f]{16}) ns1=([0-9a-f]{16}) '
             r't0lo=([0-9a-f]{16}) t0hi=([0-9a-f]{16}) '
             r't1lo=([0-9a-f]{16}) t1hi=([0-9a-f]{16})(?=\r?$)')
    sample=re.findall(pattern,serial,re.M)
    hz_match=re.search(r'NATIVE_TSC_OBSERVE phase=created cpu=0 register=tsc .*? hz=(\d+)',stderr)
    begin='NEXUS_CLOCK_INTERVAL_BEGIN'; pid1='NEXUS_USERSPACE_PID1'
    if (len(sample)!=1 or serial.count('NEXUS_CLOCK_INTERVAL ns0=')!=1 or
        serial.count(begin)!=1 or serial.count(pid1)!=1 or not hz_match or
        not serial.index(pid1)<serial.index(begin)<serial.index('NEXUS_CLOCK_INTERVAL ns0=')):
        return result
    ns0,ns1,t0lo,t0hi,t1lo,t1hi=(int(x,16) for x in sample[0]);hz=int(hz_match.group(1))
    if 1_000_000 <= hz <= 20_000_000_000 and ns0 < ns1 and t0lo <= t0hi < t1lo <= t1hi:
        elapsed=ns1-ns0
        low=(t1lo-t0hi)*1_000_000_000//hz
        high=((t1hi-t0lo)*1_000_000_000+hz-1)//hz
        width0=(t0hi-t0lo)*1_000_000_000//hz
        width1=(t1hi-t1lo)*1_000_000_000//hz
        nearest=min(max(elapsed,low),high)
        result['monotonic_tsc_interval_agrees']=(1_000_000_000<=elapsed<=10_000_000_000 and
            width0<=5_000_000 and width1<=5_000_000 and nearest>0 and
            abs(elapsed-nearest)*100<nearest*2)
    return result


def timer_observation(stderr):
    """Informational timer deltas; never a certification pass/fail condition.

    `in_service` is the subset proved continuously in service by the engine.
    Remaining coalescences are unclassified, not proof of an engine stall.
    Serial observer boundaries only approximately bracket the guest interval.
    """
    result={'available':False}
    pattern=(r'NATIVE_TIMER_WINDOW stage=(begin|end) host_ns=(\d+) cpus=(\d+) '
             r'pit_periodic=(true|false) pit_periodic_starts=(\d+) pit_coalesced=(\d+) lapic_lvt=0x([0-9a-f]+) lapic_initial=(\d+) '
             r'lapic_expirations=([0-9]+(?:,[0-9]+)*) lapic_coalesced=([0-9]+(?:,[0-9]+)*) lapic_service=([0-9]+(?:,[0-9]+)*)(?=\r?$)')
    windows=re.findall(pattern,stderr,re.M)
    if len(windows)!=2 or stderr.count('NATIVE_TIMER_WINDOW stage=')!=2 or [x[0] for x in windows]!=['begin','end']:
        return result
    def decode(row):
        stage,host,cpus,periodic,starts,pit,lvt,initial,exp,coal,service=row
        return (int(host),int(cpus),periodic=='true',int(pit),int(lvt,16),int(initial),
                [int(x) for x in exp.split(',')],[int(x) for x in coal.split(',')],int(starts),[int(x) for x in service.split(',')])
    a,b=map(decode,windows)
    if (a[1]!=b[1] or not 1<=a[1]<=8 or any(len(x)!=a[1] for x in (a[6],b[6],a[7],b[7],a[9],b[9])) or b[0]<=a[0]):
        return result
    exp=[y-x for x,y in zip(a[6],b[6])];coal=[y-x for x,y in zip(a[7],b[7])];service=[y-x for x,y in zip(a[9],b[9])]
    pit=b[3]-a[3]
    if (pit<0 or any(x<0 for x in exp+coal+service) or
        any(c>e or s>c for c,e,s in zip(coal,exp,service)) or
        any(s>c for s,c in zip(a[9],a[7])) or any(s>c for s,c in zip(b[9],b[7]))):
        return result
    return {'available':True,'observer_interval_ns':b[0]-a[0],
            'pit_periodic_at_boundary':[a[2],b[2]],'pit_periodic_restarts':b[8]-a[8],
            'pit_active_coalesced':pit,'lapic_expirations':exp,'lapic_coalesced':coal,
            'lapic_proved_in_service':service,'lapic_unclassified':[c-s for c,s in zip(coal,service)]}
