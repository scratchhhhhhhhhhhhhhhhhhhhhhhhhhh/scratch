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
            current = {'index': int(start[1]), 'uptime': start[2], 'pid': start[3], 'complete': False, 'hits': [], 'map_count': 0}
        elif line == 'NEXUS_MAP_SAMPLE_END' and current:
            current['complete'] = True
            samples.append(current)
            current = None
        elif current:
            mapping = re.match(r'^([0-9a-f]+)-([0-9a-f]+)\s', line)
            if mapping:
                current['map_count'] += 1
                if fault is not None and int(mapping[1], 16) <= fault < int(mapping[2], 16):
                    current['hits'].append(line[:500])
            else:
                errors += 1
    if current:
        samples.append(current)
    matching = [s for s in samples if s['pid'] == pid] if pid else []
    hits = [s for s in matching if s['hits']]
    result = [next((x for x in history.splitlines() if x.startswith('NEXUS_MAP_HISTORY ')), 'history header missing'),
              f'samples={len(samples)} complete={sum(s["complete"] for s in samples)} pids={dict(Counter(s["pid"] for s in samples))} non_mapping_lines={errors}',
              f'tombstone_pid={pid or "unknown"} fault={hex(fault) if fault is not None else "unknown"} same_pid_samples={len(matching)} selected_mapping_hits={len(hits)} source={source}',
              f'empty_same_pid_samples={sum(s["map_count"] == 0 for s in matching)} history_end_present={"NEXUS_MAP_HISTORY_END" in history} size_limit_reached={"NEXUS_MAP_LIMIT" in history}']
    for sample in hits[-5:]:
        result.append(f'match index={sample["index"]} uptime={sample["uptime"]} complete={sample["complete"]} mappings={sample["hits"]}')
    for sample in matching[-3:]:
        result.append(f'last same-pid sample index={sample["index"]} uptime={sample["uptime"]} complete={sample["complete"]}')
    result.append('Periodic samples only (older collectors filtered mappings). A miss does not prove the address was unmapped or identify buffer ownership; timing, PID reuse and sampling gaps limit interpretation.')
    return '\n'.join(result)


def inspect_address(history, pid, address):
    """Describe complete sampled mappings nearest an address without inferring history."""
    if not str(pid).isdigit() or not isinstance(address, int) or address < 0:
        raise ValueError('invalid pid or address')
    samples, current = [], None
    for line in history.splitlines():
        match = re.fullmatch(r'NEXUS_MAP_SAMPLE index=(\d+) uptime=([0-9.]+) pid=(\d+)', line)
        if match:
            current = {'index': int(match[1]), 'time': match[2], 'pid': match[3], 'maps': [], 'complete': False}
        elif line == 'NEXUS_MAP_SAMPLE_END' and current:
            current['complete'] = True
            samples.append(current)
            current = None
        elif current:
            mapping = re.match(r'^([0-9a-f]+)-([0-9a-f]+)\s', line)
            if mapping:
                current['maps'].append((int(mapping[1], 16), int(mapping[2], 16), line[:300]))
    selected = [sample for sample in samples if sample['pid'] == str(pid)]
    observations = []
    for sample in selected:
        maps = sample['maps']
        hits = [line for lo, hi, line in maps if lo <= address < hi]
        before = [(hi, line) for lo, hi, line in maps if hi <= address]
        after = [(lo, line) for lo, hi, line in maps if lo > address]
        before = max(before, default=None, key=lambda x: x[0])
        after = min(after, default=None, key=lambda x: x[0])
        observations.append((sample, hits, before, after))
    # Bounded report of actual hits and latest three samples; unknown gaps stay unknown.
    out = [f'pid={pid} address=0x{address:x} complete_samples={len(selected)} empty_samples={sum(not s["maps"] for s in selected)} containing_samples={sum(bool(o[1]) for o in observations)}']
    chosen = [o for o in observations if o[1]][-5:] + observations[-3:]
    seen = set()
    for sample, hits, before, after in chosen:
        if sample['index'] in seen:
            continue
        seen.add(sample['index'])
        out.append(f'sample={sample["index"]} uptime={sample["time"]} hits={hits} nearest_below={before} nearest_above={after}')
    out.append('Sampled proc maps only; absence between samples or before first sample is unknown. PID reuse and sampling overhead are possible.')
    return '\n'.join(out)
