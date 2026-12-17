"""Summarize bounded procfs samples without inferring buffer lifetime."""
from collections import Counter
import re


def summarize(history, tombstone):
    fault_match = re.search(r'fault addr (?:0x)?([0-9a-f]{8,16})', tombstone, re.I)
    pid_match = re.search(r'^pid:\s*(\d+),\s*tid:', tombstone, re.M)
    source = 'tombstone'
    if not pid_match:
        # Fall back only to a single explicit SurfaceFlinger fatal record;
        # never combine a PID and fault from unrelated crash messages.
        record = re.search(r'(?im)^.*fatal signal[^\n]*fault addr (?:0x)?([0-9a-f]{8,16})[^\n]*pid\s+(\d+)\s+\(surfaceflinger\)[^\n]*$', tombstone)
        if record:
            fault_match = record
            pid_match = record
            source = 'explicit crash log'
            fault = int(record.group(1), 16)
            pid = record.group(2)
        else:
            fault = None
            pid = None
            source = 'unavailable'
    else:
        fault = int(fault_match.group(1), 16) if fault_match else None
        pid = pid_match.group(1)
    samples, current = [], None
    errors = 0
    for line in history.splitlines():
        start = re.fullmatch(r'NEXUS_MAP_SAMPLE index=(\d+) uptime=([0-9.]+) pid=(\d+)', line)
        if start:
            if current:
                samples.append(current)  # incomplete sample is visible, not silently ignored
            current = {'index': int(start[1]), 'uptime': start[2], 'pid': start[3], 'complete': False, 'hits': []}
        elif line == 'NEXUS_MAP_SAMPLE_END' and current:
            current['complete'] = True
            samples.append(current)
            current = None
        elif current:
            mapping = re.match(r'^([0-9a-f]+)-([0-9a-f]+)\s', line)
            if mapping and fault is not None and int(mapping[1], 16) <= fault < int(mapping[2], 16):
                current['hits'].append(line[:500])
            elif not mapping:
                errors += 1
    if current:
        samples.append(current)
    matching = [s for s in samples if s['pid'] == pid] if pid else []
    hits = [s for s in matching if s['hits']]
    result = [next((x for x in history.splitlines() if x.startswith('NEXUS_MAP_HISTORY ')), 'history header missing'),
              f'samples={len(samples)} complete={sum(s["complete"] for s in samples)} pids={dict(Counter(s["pid"] for s in samples))} non_mapping_lines={errors}',
              f'tombstone_pid={pid or "unknown"} fault={hex(fault) if fault is not None else "unknown"} same_pid_samples={len(matching)} selected_mapping_hits={len(hits)} source={source}',
              f'history_end_present={"NEXUS_MAP_HISTORY_END" in history} size_limit_reached={"NEXUS_MAP_LIMIT" in history}']
    for sample in hits[-5:]:
        result.append(f'match index={sample["index"]} uptime={sample["uptime"]} complete={sample["complete"]} mappings={sample["hits"]}')
    for sample in matching[-3:]:
        result.append(f'last same-pid sample index={sample["index"]} uptime={sample["uptime"]} complete={sample["complete"]}')
    result.append('Periodic samples only (older collectors filtered mappings). A miss does not prove the address was unmapped or identify buffer ownership; timing, PID reuse and sampling gaps limit interpretation.')
    return '\n'.join(result)
