"""Oracles for Linux clock evidence; no inference that watchdog is correct."""
import re


def checks(text):
    selected = re.findall(r'clocksource: Switched to clocksource ([^\s]+)', text)
    return {
        'tsc_final_clocksource': bool(selected) and selected[-1] in ('tsc', 'tsc-early'),
        'no_tsc_unstable': not re.search(r"(?:Marking TSC unstable|Marking clocksource 'tsc(?:-early)?' as unstable)", text, re.I),
        'no_watchdog_skew': not re.search(r'(?:watchdog[^\n]*(?:skew|wd_nsec|cs_nsec)|(?:skew|wd_nsec|cs_nsec)[^\n]*watchdog|timekeeping watchdog on CPU)' , text, re.I),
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
    """Post-handoff snapshots and bracketed guest clock comparison, fail closed.

    Timer snapshots are serial-observer boundaries (include marker emission),
    not exact IF-state instrumentation. WHP frequency is a capability, not an
    independent host clock; a TSC-based Linux clock can make this comparison
    correlated. Preserve the no-watchdog and sub-ms checks independently.
    """
    result={'post_handoff_timer_window':False, 'interval_no_unproven_coalescing':False,
            'monotonic_tsc_interval_agrees':False}
    sample=re.findall(r'NEXUS_CLOCK_INTERVAL ns0=([0-9a-f]{16}) ns1=([0-9a-f]{16}) t0lo=([0-9a-f]{16}) t0hi=([0-9a-f]{16}) t1lo=([0-9a-f]{16}) t1hi=([0-9a-f]{16})(?=\r?$)',serial,re.M)
    hz_match=re.search(r'NATIVE_TSC_OBSERVE phase=created cpu=0 register=tsc .*? hz=(\d+)',stderr)
    if len(sample)==1 and serial.count('NEXUS_CLOCK_INTERVAL ns0=')==1 and hz_match:
        ns0,ns1,t0lo,t0hi,t1lo,t1hi=(int(x,16) for x in sample[0]);hz=int(hz_match.group(1))
        if 1_000_000 <= hz <= 20_000_000_000 and ns0 < ns1 and t0lo <= t0hi < t1lo <= t1hi:
            elapsed=ns1-ns0
            low=(t1lo-t0hi)*1_000_000_000//hz
            high=((t1hi-t0lo)*1_000_000_000+hz-1)//hz
            # Bound time spent in each sample, otherwise a stalled VP could
            # make an arbitrarily broad bracket hide incorrect clock rates.
            width0=(t0hi-t0lo)*1_000_000_000//hz
            width1=(t1hi-t1lo)*1_000_000_000//hz
            result['monotonic_tsc_interval_agrees']=(1_000_000_000<=elapsed<=10_000_000_000 and
                width0<=5_000_000 and width1<=5_000_000 and low-1_000_000<=elapsed<=high+1_000_000)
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
    if (a[1]!=b[1] or a[1]<1 or a[1]>8 or len(a[6])!=a[1] or len(b[6])!=a[1] or
        len(a[7])!=a[1] or len(b[7])!=a[1] or len(a[9])!=a[1] or len(b[9])!=a[1] or not 1_000_000_000<=b[0]-a[0]<=10_000_000_000 or
        a[2] or b[2] or a[8]!=b[8] or a[4]&(1<<16) or b[4]&(1<<16) or a[5]==0 or b[5]==0):
        return result
    result['post_handoff_timer_window']=True
    exp=[y-x for x,y in zip(a[6],b[6])];coal=[y-x for x,y in zip(a[7],b[7])]
    pit=b[3]-a[3];service=[y-x for x,y in zip(a[9],b[9])]
    # Only continuously proved in-service intervals are excused. All other
    # coalescences, including sampled IF=0, remain unknown and fail closed.
    result['interval_no_unproven_coalescing']=(pit==0 and all(x>=0 for x in exp+coal+service) and
        sum(exp)>0 and all(c<=e and s==c for c,e,s in zip(coal,exp,service)) and
        all(s<=c for s,c in zip(a[9],a[7])) and all(s<=c for s,c in zip(b[9],b[7])))
    return result
