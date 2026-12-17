"""Inspect captured HWC and DRM state without attributing pixels to a layer.

Each input is a historical sample. HWC state, KMS probe and scanout may have
been recorded at different times. Buffer identities and RGB values cannot be
inferred from layer labels alone.
"""
import argparse
import gzip
import importlib.util
from pathlib import Path
import re
import tempfile

spec = importlib.util.spec_from_file_location('tombstones', Path(__file__).with_name('inspect_android_tombstones.py'))
tombs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tombs)


def hwc_dump(text):
    """Return the HWC subsection from an explicitly bounded SF dump."""
    lines = text.splitlines()
    inside = in_hwc = False
    out = []
    for line in lines:
        if re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_BEGIN', line):
            inside = True
            out.append(line)
        elif re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_END', line):
            if inside:
                out.append(line)
            inside = in_hwc = False
        elif inside and line.strip() == '-- drm_hwcomposer --':
            in_hwc = True
            out.append(line)
        elif inside and in_hwc and (re.match(r'^-- .+ --$', line.strip()) or
                                    line.strip().startswith('GraphicBufferAllocator buffers:')):
            in_hwc = False
        elif inside and in_hwc:
            # Preserve the bounded raw subsection. Do not pretend its absence
            # or a truncated printout proves an HWC commit or failure.
            out.append(line[:500])
    if not any('-- drm_hwcomposer --' in line for line in out):
        return 'HWC subsection not captured in SurfaceFlinger dump'
    value = '\n'.join(out)
    return value if len(value) <= 7000 else value[:7000] + '\n[truncated]'


def drm_state(text):
    """Preserve probe records and debugfs state, including missing status."""
    lines = text.splitlines()
    out = []
    state = False
    for line in lines:
        if line.startswith('NEXUS_DRM_FILE '):
            state = '/sys/kernel/debug/dri/' in line and line.endswith('/state')
            if state:
                out.append(line)
            continue
        if line.startswith('NEXUS_'):
            state = False
        if state or re.search(r'NEXUS_DRM_PROBE_(?:CRTC|ACTIVE_FB|ACTIVE_MODE|PLANE|CONNECTOR|RESOURCES)', line):
            out.append(line[:500])
    value = '\n'.join(out)
    return (value[:7000] + '\n[truncated]' if len(value) > 7000 else value) or 'no captured DRM probe or state'


def drm_clients(text):
    """Return only recorded debugfs clients blocks, including access errors."""
    out = []
    capture = False
    for line in text.splitlines():
        if line.startswith('NEXUS_DRM_FILE '):
            capture = bool(re.search(r'/sys/kernel/debug/dri/[0-9]+/clients$', line))
            if capture:
                out.append(line)
            continue
        if line.startswith('NEXUS_'):
            capture = False
        if capture:
            out.append(line[:500])
    return '\n'.join(out)[:3500] or 'no DRM debugfs clients sample captured'


def sysfs_connectors(text):
    """Keep connector sysfs paths and their own bounded contents."""
    lines = text.splitlines()
    out = []
    capture = False
    for line in lines:
        if line.startswith('NEXUS_DRM_FILE '):
            capture = bool(re.search(r'/sys/class/drm/card[^/]+-(?:Virtual|VIRTUAL)[^/]*/(?:status|enabled|modes)$', line))
            if capture:
                out.append(line)
            continue
        if line.startswith('NEXUS_'):
            capture = False
        if capture:
            out.append(line[:500])
    return '\n'.join(out)[:3500] or 'no virtual connector sysfs sample captured'


def composer_service(text):
    """Capture composer service identity, permissions, fds and library maps."""
    lines = text.splitlines()
    selected = []
    capture = False
    for line in lines:
        if line.startswith('NEXUS_COMPOSER_SERVICE_BEGIN'):
            capture = True
        if capture:
            selected.append(line[:500])
        if line.startswith('NEXUS_COMPOSER_SERVICE_END'):
            capture = False
    result = '\n'.join(selected)
    return (result[:7000] + '\n[truncated]' if len(result) > 7000 else result) or 'composer service sample not captured'


def startup_sequence(text):
    """Preserve init service-start lines without interpreting FD-open order."""
    pattern = re.compile(r"(?i)\binit\b.*(?:start|restart|exit|signal).*"
                         r"(?:allocator|gralloc|composer|surfaceflinger)")
    lines = [line[:500] for line in text.splitlines() if pattern.search(line)]
    return '\n'.join(lines[:60])[:3500] or 'no graphics service lifecycle lines retained'


def allocator_log(text):
    """Keep allocator node observations, failures and HWC initialization."""
    pattern = re.compile(r'(?i)gralloc[.]gbm[.]device|/dev/dri/(?:card[0-9]+|renderD[0-9]+)|'
                         r'GRALLOC-GBM|hwc-drm-device|hwc-drm-two|'
                         r'(?:allocator|gralloc).*(?:fail|error|device|render|drm|gbm)')
    found = [line[:500] for line in text.splitlines() if pattern.search(line)]
    return '\n'.join(found[:40])[:3500] or 'no matching allocator/HWC records retained'


def allocator_distinct_errors(text):
    """Keep first example and count of distinct allocator/GBM error messages."""
    errors = {}
    for line in text.splitlines():
        if not re.search(r'(?i)(?:gralloc|libgbm|\bgbm\b|virtio_gpu|GraphicBufferAllocator|'
                         r'drmCommand|drmPrime).*(?:fail|error|unsupported|invalid|denied)', line):
            continue
        # Normalize the logcat prefix only; retain the complete error body.
        body = re.sub(r'^\s*[0-9]+[.][0-9]+\s+\d+\s+\d+\s+[A-Z]\s+', '', line)
        body = re.sub(r'^[A-Z]/[^:]+\(\s*\d+\):\s*', '', body).strip()
        if body not in errors:
            errors[body] = [0, line[:500]]
        errors[body][0] += 1
    return '\n'.join(f'count={count} first={example}' for count, example in list(errors.values())[:30])[:7000] or 'no matching error records retained'


def master_guard_log(text):
    """Report explicit interposer/master events, not ownership inferred from FDs."""
    pattern = re.compile(r'NexusGrallocGuard|master access required|drmSetMaster|'
                         r'drmDropMaster|drm.?master|NULL-DISPLAY|No pipelines available', re.I)
    selected = [line[:500] for line in text.splitlines() if pattern.search(line)]
    return '\n'.join(selected[:40])[:7000] or 'no matching guard/master records retained'


def kms_trace(text):
    """Report observed KMS calls only; missing interposition proves nothing."""
    lines = [line[:500] for line in text.splitlines() if 'NexusGrallocGuard' in line and 'kms ' in line]
    if not lines:
        return 'no KMS payload records captured; calls may bypass interposition'
    properties = list(dict.fromkeys(line[line.index('kms property id='):] for line in lines if 'kms property id=' in line))
    events = [line for line in lines if 'kms property id=' not in line]
    names = {}
    for prop in properties:
        match = re.search(r'kms property id=(\d+) name=([^\s]+)', prop)
        if match:
            names[match.group(1)] = match.group(2)
    mapped = []
    for line in events:
        match = re.search(r'kms atomic object_id=(\d+) property_id=(\d+) value=(\d+)', line)
        if match and match.group(2) in names:
            mapped.append('kms decoded object_id={} property={} value={}'.format(
                match.group(1), names[match.group(2)], match.group(3)))
    return ('\n'.join(properties[:80] + mapped[-80:] + events[-120:]))[:18000]


def composer_process_log(text, pid):
    """Select exact sampled composer PID in logcat epoch or brief formats."""
    if not pid or not re.fullmatch(r'[1-9][0-9]*', pid):
        return 'composer PID not captured'
    epoch = re.compile(r'^\s*[0-9]+[.][0-9]+\s+' + re.escape(pid) + r'\s+[0-9]+\s+')
    brief = re.compile(r'\(\s*' + re.escape(pid) + r'\):')
    lines = [line[:500] for line in text.splitlines() if epoch.search(line) or brief.search(line)]
    return '\n'.join(lines[:70])[:7000] or 'no records matching sampled composer PID'


def hwc_log(text):
    """Select HWC/DRM-specific lines; presence is not proof of presentation."""
    pattern = re.compile(r'(?i)hwcomposer|drm.?hwc|drm.?composer|DrmDevice|DrmConnector|'
                         r'DrmCrtc|DrmPlane|drmMode|drmSet|drm.?atomic|'
                         r'PresentDisplay|CommitFrame|page.?flip|GRALLOC-GBM|virtio_gpu')
    selected = [line[:500] for line in text.splitlines() if pattern.search(line)]
    value = '\n'.join(selected[-80:])
    return (value[-7000:] if value else 'no matching HWC/DRM records')


def inspect(snapshot):
    with tempfile.TemporaryDirectory(prefix='hwc-inspect-') as directory:
        tmp = Path(directory)
        image = tmp / 'data.raw'
        size = 0
        with gzip.open(snapshot, 'rb') as source, image.open('xb') as target:
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > tombs.MAX_IMAGE:
                    raise ValueError('decompressed image exceeds bound')
                target.write(chunk)
        with image.open('rb') as file:
            file.seek(1080)
            if file.read(2) != b'\x53\xef':
                raise ValueError('snapshot is not ext filesystem')
        replay = tombs.replay_journal(image)
        texts = {}
        for index, name in enumerate(('nexus-composition.log', 'nexus-hotplug.log',
                                      'nexus-sysserver.log', 'nexus-sysserver2.log',
                                      'nexus-sysserver3.log', 'nexus-drm-logcat.tmp', 'nexus-render-logcat.log',
                                      'nexus-drm-early.log', 'nexus-drm-owner.log', 'nexus-drm-fds.log', 'nexus-render-dumb.log', 'nexus-master-trace.log', 'nexus-drm-clients.log',
                                      'nexus-hwc-early-30.log', 'nexus-hwc-early-90.log', 'local/tmp/nexus-primary-order.log',
                                      'nexus-settings-probe.log', 'nexus-frame-timeline.log', 'nexus-frame-trace.log.2', 'nexus-frame-trace.log.1', 'nexus-frame-trace.log')):
            dest = tmp / f'log-{index}'
            tombs.command(image, f'dump /{name} {dest}')
            if dest.is_file() and dest.stat().st_size <= tombs.MAX_FILE:
                texts[name] = dest.read_text(encoding='utf-8', errors='replace')
        frame_log = '\n'.join(texts.get(name, '') for name in
                              ('nexus-frame-trace.log.2', 'nexus-frame-trace.log.1', 'nexus-frame-trace.log'))
        settings = texts.get('nexus-settings-probe.log', '')
        tombs.emit_notice('NEXUS_SETTINGS_PROBE', settings[:3500] or 'not captured')
        tombs.emit_notice('NEXUS_SETTINGS_PROBE_TAIL', settings[-3500:] or 'not captured')
        tombs.emit_notice('HWC_FRAME_KMS_TRACE', kms_trace(frame_log))
        timeline = texts.get('nexus-frame-timeline.log', '')
        tombs.emit_notice('HWC_FRAME_TIMELINE', (timeline[:1000] + '\n[tail]\n' + timeline[-15000:]) if timeline else 'not captured')
        tombs.emit_notice('HWC_KMS_PAYLOAD_TRACE', kms_trace(texts.get('nexus-master-trace.log', '')))
        tombs.emit_notice('HWC_CONTINUOUS_MASTER_TRACE', texts.get('nexus-master-trace.log', '')[:7000] or 'not captured')
        tombs.emit_notice('HWC_DRM_CLIENTS_TIMELINE', texts.get('nexus-drm-clients.log', '')[:18000] or 'not captured')
        # Emit high-value ownership evidence first: GitHub may retain only a
        # limited number of check annotations from a verbose diagnostic step.
        tombs.emit_notice('HWC_OWNER_DIAGNOSTIC', texts.get('nexus-drm-owner.log', '')[:7000] or 'not captured')
        tombs.emit_notice('HWC_COMPOSER_SERVICE', composer_service(texts.get('nexus-composition.log', '')))
        for delay in (30, 90):
            text = texts.get(f'nexus-hwc-early-{delay}.log', '')
            metadata = '\n'.join(line[:500] for line in text.splitlines()
                                 if re.match(r'NEXUS_HWC_EARLY_|NEXUS_SF_DUMP_END', line))
            tombs.emit_notice(f'HWC_EARLY_{delay}', (metadata or 'sample not captured') + '\n' + hwc_dump(text))
            tombs.emit_notice(f'HWC_EARLY_LOG_{delay}', hwc_log(text)[:3500])
        guard_lines = [line[:500] for name in ('nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-sysserver3.log', 'nexus-drm-logcat.tmp')
                       for line in texts.get(name, '').splitlines() if 'NexusGrallocGuard' in line]
        tombs.emit_notice('HWC_GRALLOC_GUARD', '\n'.join(guard_lines[:50])[:3500] or 'no guard records retained')
        tombs.emit_notice('HWC_GUARD_MASTER', master_guard_log('\n'.join(texts.get(n, '') for n in (
            'nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-sysserver3.log',
            'nexus-drm-logcat.tmp', 'nexus-render-logcat.log',
            'nexus-hwc-early-30.log', 'nexus-hwc-early-90.log'))))
        tombs.emit_notice('HWC_PRIMARY_ORDER', texts.get('local/tmp/nexus-primary-order.log', '')[:3500] or 'not captured')
        tombs.emit_notice('HWC_RENDER_DUMB', texts.get('nexus-render-dumb.log', '')[:3500] or 'not captured')
        tombs.emit_notice('HWC_INIT_SEQUENCE', startup_sequence('\n'.join(texts.get(name, '') for name in ('nexus-sysserver.log', 'nexus-sysserver2.log'))))
        tombs.emit_notice('HWC_FD_SAMPLES', texts.get('nexus-drm-fds.log', '')[:7000] or 'not captured')
        for name in ('nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-sysserver3.log', 'nexus-drm-logcat.tmp'):
            tombs.emit_notice('HWC_ALLOCATOR_ERRORS_' + name.replace('.', '_'), allocator_distinct_errors(texts.get(name, '')))
        tombs.emit_notice('HWC_ALLOCATOR_STARTUP', allocator_log('\n'.join(texts.get(name, '') for name in ('nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-sysserver3.log', 'nexus-drm-logcat.tmp'))))
        composer = texts.get('nexus-composition.log', '')
        pid_match = re.search(r'^NEXUS_COMPOSER_PID ([1-9][0-9]*)$', composer, re.M)
        pid = pid_match.group(1) if pid_match else ''
        for name in ('nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-drm-logcat.tmp'):
            tombs.emit_notice('HWC_PID_LOG_' + name.replace('.', '_'),
                              composer_process_log(texts.get(name, ''), pid))
        early = texts.get('nexus-drm-early.log', '')
        tombs.emit_notice('HWC_EARLY_PROBE', '\n'.join(line[:400] for line in early.splitlines()
                          if re.search(r'NEXUS_DRM_EARLY_(?:BEGIN|READY|PROBE_END|END)', line))
                          or 'no early probe timing captured')
        tombs.emit_notice('HWC_DRM_CLIENTS', drm_clients(texts.get('nexus-hotplug.log', '')))
        tombs.emit_notice('HWC_CONNECTOR_SYSFS', sysfs_connectors(texts.get('nexus-hotplug.log', '')))
        for name, text in texts.items():
            if name in ('nexus-composition.log', 'nexus-hotplug.log'):
                tombs.emit_notice('HWC_DUMP_' + name.replace('.', '_'), hwc_dump(text))
                tombs.emit_notice('HWC_DRM_STATE_' + name.replace('.', '_'), drm_state(text))
            elif name not in ('nexus-drm-early.log', 'nexus-drm-owner.log', 'nexus-drm-fds.log', 'nexus-render-dumb.log', 'nexus-master-trace.log', 'nexus-drm-clients.log', 'nexus-hwc-early-30.log', 'nexus-hwc-early-90.log'):
                tombs.emit_notice('HWC_LOG_' + name.replace('.', '_'), hwc_log(text))
        tombs.emit_notice('HWC_SCOPE', 'Historical snapshots may not be simultaneous; no pixel or buffer-ownership inference. ' + replay[:300])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    inspect(parser.parse_args().snapshot)


if __name__ == '__main__':
    main()
