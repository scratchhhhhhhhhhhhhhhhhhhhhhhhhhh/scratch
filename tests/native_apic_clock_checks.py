"""Oracles for Linux clock evidence; no inference that watchdog is correct."""
import re


def checks(text):
    selected = re.findall(r'clocksource: Switched to clocksource ([^\s]+)', text)
    return {
        'tsc_final_clocksource': bool(selected) and selected[-1] in ('tsc', 'tsc-early'),
        'no_tsc_unstable': not re.search(r"(?:Marking TSC unstable|Marking clocksource 'tsc(?:-early)?' as unstable)", text, re.I),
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


def pit_checks(stderr, max_coalesced=4):
    """Conservative whole-boot guard; not a precise watchdog-interval oracle."""
    matches = re.findall(r'NATIVE_PIT_DIAG [^\n]*\bactive_generated=(\d+)\s+coalesced_active=(\d+)\s+inactive_generated=(\d+)\s+pulses=(\d+)\b', stderr)
    if not matches:
        return {'pit_active_coalescing_bounded': False}
    active, coalesced, inactive, pulses = map(int, matches[-1])
    return {'pit_active_coalescing_bounded': active > 0 and pulses > 0 and
            coalesced <= max_coalesced and active == coalesced + pulses}
