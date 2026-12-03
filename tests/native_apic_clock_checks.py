"""Oracles for Linux clock evidence; no inference that watchdog is correct."""
import re


def checks(text):
    selected = re.findall(r'clocksource: Switched to clocksource ([^\s]+)', text)
    return {
        'tsc_final_clocksource': bool(selected) and selected[-1] in ('tsc', 'tsc-early'),
        'no_tsc_unstable': not re.search(r"(?:Marking TSC unstable|Marking clocksource 'tsc(?:-early)?' as unstable)", text, re.I),
        'submillisecond_monotonic': 'NEXUS_MONOTONIC_4096_NO_BACKWARD_SUBMS_DELTA' in text,
    }
