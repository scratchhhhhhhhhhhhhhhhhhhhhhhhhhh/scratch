"""Inspect tombstones from an exported disposable ext4 data partition, offline.

No mounting or guest code execution. Optional userspace ext4 journal replay runs
only against the temporary decompressed copy when --replay-journal is passed.
Run only on the intentionally disposable CI image: tombstones can contain
sensitive process data on real devices.
"""
import argparse
import gzip
import json
from pathlib import Path
import re
import shutil
import subprocess

MAX_IMAGE = 2 * 1024**3
MAX_TOMBSTONES = 32
MAX_FILE = 4 * 1024**2


def parse_listing(text):
    files = []
    for line in text.splitlines():
        parts = line.split('/')
        if len(parts) < 7:
            continue
        _, inode, mode, _uid, _gid, name, size = parts[:7]
        if (inode.isdigit() and re.fullmatch(r'100[0-7]{3}', mode)
                and re.fullmatch(r'tombstone_[0-9]{2}(?:\.txt)?', name)
                and size.isdigit() and 0 < int(size) <= MAX_FILE):
            files.append(name)
    return sorted(set(files))[:MAX_TOMBSTONES]



def bounded_regular_files(listing):
    """Safe debugfs names; return exclusions as evidence, not a completeness claim."""
    valid, skipped = [], []
    for line in listing.splitlines():
        fields = line.split('/')
        if len(fields) < 7:
            continue
        _, inode, mode, _uid, _gid, name, size = fields[:7]
        if name in ('.', '..') or not inode.isdigit():
            continue
        if not (re.fullmatch(r'100[0-7]{3}', mode) and
                re.fullmatch(r'[A-Za-z0-9_.@+-]{1,200}', name) and
                size.isdigit() and 0 < int(size) <= MAX_FILE):
            skipped.append(name[:200])
            continue
        valid.append((name, int(size)))
    return sorted(set(valid)), skipped


def capture_crash_files(image, output):
    """Copy bounded raw entries from the disposable image, preserving gzip bytes."""
    output.mkdir(parents=True, exist_ok=False)
    manifest = {'scope': 'disposable snapshot, bounded regular files; may contain historical boots',
                'max_file_bytes': MAX_FILE, 'max_total_bytes': 32 * 1024**2,
                'max_files': 128, 'files': [], 'skipped': []}
    used = 0
    for guest, directory in (('/tombstones', 'tombstones'), ('/system/dropbox', 'dropbox')):
        target = output / directory
        target.mkdir()
        listing = command(image, 'ls -p ' + guest)
        entries, skipped = bounded_regular_files(listing.stdout)
        manifest['skipped'].extend(f'{guest}/{name}' for name in skipped)
        for name, size in entries:
            path = f'{guest}/{name}'
            if len(manifest['files']) >= manifest['max_files'] or used + size > manifest['max_total_bytes']:
                manifest['skipped'].append(path)
                continue
            dest = target / name
            command(image, f'dump {path} {dest}')
            if not dest.is_file() or dest.stat().st_size != size:
                raise ValueError('failed to copy crash entry: ' + path)
            used += size
            manifest['files'].append({'path': path, 'bytes': size})
    # Timestamped guest logcat sample may predate abrupt host termination.
    logcat = output / 'logcat_tail.log'
    meta = output / 'logcat_tail.meta'
    command(image, f'dump /nexus-logcat-tail.log {logcat}')
    command(image, f'dump /nexus-logcat-tail.meta {meta}')
    for path in (logcat, meta):
        if path.exists() and path.stat().st_size > MAX_FILE:
            raise ValueError('oversized logcat sample: ' + str(path))
    if not logcat.is_file() or not meta.is_file():
        if logcat.exists(): logcat.unlink()
        if meta.exists(): meta.unlink()
        manifest['logcat'] = 'unavailable or incomplete; no deadline claim'
    else:
        manifest['logcat'] = {'path': 'logcat_tail.log', 'metadata': meta.read_text(errors='replace')[:1000],
                              'scope': 'last completed guest capture, not exact shutdown'}
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    emit_notice('CRASH_CAPTURE', f"files={len(manifest['files'])} skipped={len(manifest['skipped'])} bytes={used}; not necessarily current boot")
    # The check-run keeps only its first ~10 ::notice:: lines and the sampler
    # and deadline sections spend that budget before the tombstone details at
    # the end of the run ever print. The newest tombstones are the whole point
    # of the crash-class chase, so emit their headlines here, inside the
    # capture step, before any budget-hungry section runs.
    tomb_dir = output / 'tombstones'
    if tomb_dir.is_dir():
        for index, name in enumerate(sorted(tomb_dir.iterdir())[:2]):
            try:
                text = name.read_text(encoding='utf-8', errors='replace')
            except Exception:
                continue
            headline = '\n'.join(text.splitlines()[:95])[-8000:]
            emit_notice(f'TOMBSTONE_DETAIL_{name.name}', headline)
    return manifest


def tool_path(name):
    found = shutil.which(name)
    if found:
        return found
    for prefix in ('/usr/sbin', '/sbin'):
        candidate = Path(prefix) / name
        if candidate.is_file():
            return str(candidate)
    return name


def command(image, statement):
    return subprocess.run(
        [tool_path('debugfs'), '-R', statement, str(image)],
        capture_output=True, text=True, timeout=60, check=True,
    )


def replay_journal(image):
    proc = subprocess.run(
        [tool_path('e2fsck'), '-p', '-E', 'journal_only', str(image)],
        capture_output=True, text=True, timeout=60,
    )
    if proc.returncode not in (0, 1, 2):
        raise ValueError(f'journal_only replay failed rc={proc.returncode}: {proc.stderr.strip()}')
    return (proc.stdout + '\n' + proc.stderr).strip()


def emit_notice(label, text):
    escaped = text.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
    print(f'::notice::{label}={escaped}', flush=True)


def extract_log_evidence(text):
    """Keep bounded crash contexts and Home/network events without inferring cause."""
    lines = text.splitlines()
    selected = set()
    for i, line in enumerate(lines):
        if re.search(r'FATAL EXCEPTION|Fatal signal|Lost network stack', line, re.I):
            selected.update(range(max(0, i - 3), min(len(lines), i + 24)))
        elif re.search(r'com\.android\.networkstack|NetworkStack|'
                       r'Displayed com\.android\.launcher3|FallbackHome|'
                       r'com\.android\.launcher3.*(died|Process|START)', line, re.I):
            selected.add(i)
    return '\n'.join(lines[i] for i in sorted(selected))[:30000]


def extract_crash_blocks(text):
    """Collect short fatal blocks with process names before noisy boot messages."""
    lines = text.splitlines()
    blocks = []
    for i, line in enumerate(lines):
        if re.search(r'FATAL EXCEPTION|Fatal signal|Lost network stack', line, re.I):
            block = '\n'.join(lines[max(0, i - 2):min(len(lines), i + 18)])
            if block not in blocks:
                blocks.append(block)
    # A bounded prefix lets each source contribute before annotation limits.
    return '\n---\n'.join(blocks)[:2800]


def extract_networkstack_lifecycle(text):
    """Collect bounded lifecycle records, not broad NetworkSecurityConfig noise."""
    pattern = re.compile(r'(?i)com\.android\.networkstack|networkstackconnector|'
                         r'network stack|networkstack.*(?:die|died|dead|kill|disconnect|crash)|'
                         r'(?:am_proc_died|am_kill|am_proc_start).*networkstack')
    lines = [line[:500] for line in text.splitlines() if pattern.search(line)]
    return '\n'.join(lines[-50:])[-9000:]


def extract_zygote_death_context(text):
    """Keep neighboring log records around a zygote death, without assigning cause."""
    lines = text.splitlines()
    selected = set()
    for i, line in enumerate(lines):
        if re.search(r'(?i)system zygote died with exception|zygote.*(?:fatal signal|died|fatal exception)', line):
            selected.update(range(max(0, i - 12), min(len(lines), i + 25)))
    return '\n'.join(lines[i][:500] for i in sorted(selected))[-9000:]


def extract_user_home_evidence(text):
    """Select explicit user-unlock and launcher lifecycle observations only."""
    pattern = re.compile(
        r'(?i)USER_UNLOCKED|user[_ ]?(?:0|0? unlocked)|unlock(?:ing|ed)? user|'
        r'usercontroller|finishUserUnlock|isUserUnlocked|unlockUserKey|'
        r'FallbackHome|com\.android\.launcher3|am_focused|am_resume_activity|'
        r'am_finish_activity|am_activity_launch_time|mCurrentFocus|mResumedActivity')
    return '\n'.join(line for line in text.splitlines() if pattern.search(line))[:7000]


def extract_resolver_lock_threads(text):
    """Return same-snapshot system_server main and any owning Java threads."""
    out = []
    for process in re.split(r'(?=----- pid \d+ at )', text):
        cmd = re.search(r'^Cmd line: ([^\r\n]*)', process, re.M)
        if not cmd or cmd.group(1).strip() != 'system_server':
            continue
        threads = re.findall(r'(?ms)^"[^"\n]+"[^\n]*\n.*?(?=^"[^"\n]+"|^----- end|\Z)', process)
        main = next((t for t in threads if t.startswith('"main"')), '')
        if not main or not re.search(r'- waiting to lock <0x[0-9a-fA-F]+>', main):
            continue
        out.append(main[:4000])
        # Follow lock chains only within this single ART process dump. Object
        # ids from a different dump are not reliable identities.
        pending = [main]
        seen_locks = set()
        seen_threads = {main}
        while pending and len(seen_locks) < 4:
            thread = pending.pop(0)
            for lock in re.findall(r'- waiting to lock <(0x[0-9a-fA-F]+)>', thread):
                if lock in seen_locks:
                    continue
                seen_locks.add(lock)
                owners = [t for t in threads if re.search(r'- locked <' + re.escape(lock) + r'>', t)]
                if not owners:
                    out.append('No owning thread recorded for ' + lock)
                for owner in owners[:3]:
                    if owner not in seen_threads:
                        seen_threads.add(owner)
                        out.append(owner[:4000])
                        pending.append(owner)
    return '\n--- THREAD ---\n'.join(out)[:15000]


def extract_system_server_mains(text):
    """Report system_server main stacks, even if sampled before the watchdog kill."""
    results = []
    for process in re.split(r'(?=----- pid \d+ at )', text):
        cmd = re.search(r'^Cmd line: ([^\r\n]*)', process, re.M)
        if not cmd or cmd.group(1).strip() != 'system_server':
            continue
        main = re.search(r'(?ms)^"main".*?(?=^"[^"\n]+"|^----- end|\Z)', process)
        if main:
            results.append(process.splitlines()[0] + '\n' + main.group(0)[:3500])
    return '\n--- PROCESS ---\n'.join(results)[:7000]


def extract_deadline_evidence(text):
    """Return final retained lifecycle/graphics lines; timestamps are guest logs."""
    pattern = re.compile(
        r'(?i)system server process .*created|Entered the Android system server|'
        r'WATCHDOG KILLING|system_server_watchdog|System zygote died|'
        r'am_proc_(?:start|died).*system_server|sys\.boot_completed|'
        r'USER_UNLOCKED|QuickstepLauncher|Displayed.*launcher3|FallbackHome|'
        r'ActivityTaskManager.*(?:START|home)|SurfaceFlinger.*(?:power mode|display)|'
        r'GRALLOC-GBM|NEXUS_PROPERTY|NEXUS_USER_HOME_SAMPLE')
    lines = [line for line in text.splitlines() if pattern.search(line)]
    return '\n'.join(lines[-30:])[-6500:]


def extract_hwc_initialization(text):
    """Select HAL initialization lines, without inferring a cause from silence."""
    pattern = re.compile(
        r'(?i)drm.?hwc|DrmDevice|DrmConnector|DrmCrtc|DrmPlane|'
        r'hwcomposer|graphics[.]composer|libhardware|hwservicemanager|'
        r'gralloc|drmSetMaster|drmSetClientCap|drmMode|'
        r'failed to (?:initialize|open|get resources|import)|'
        r'linker.*(?:error|cannot|could not)|avc:.*(?:drm|composer)')
    return '\n'.join(line[:500] for line in text.splitlines() if pattern.search(line))[:16000]


def extract_input_evidence(text):
    """Preserve bounded device, dispatcher, focus and raw-event observations."""
    lines = text.splitlines()
    selected = set()
    in_events = False
    for i, line in enumerate(lines):
        if line.startswith('NEXUS_INPUT_EVENTS_BEGIN'):
            in_events = True
        if (in_events or re.search(r'(?i)NEXUS_INPUT_|virtio|event[0-9]+|'
                                  r'NEXUS_LAUNCHER_|InputReader|InputDispatcher|FocusedWindow|FocusedApplication|Nexus Input|touchscreen|keyboard|'
                                  r'Generic[.]kl|[.]idc|permission denied', line)):
            selected.add(i)
        # dumpsys lists focused windows on the following indented lines.
        if re.search(r'^\s*Focused(?:Windows|Applications):\s*$', line):
            for j in range(i + 1, min(len(lines), i + 8)):
                if not lines[j].strip() or not lines[j].startswith(' '):
                    break
                selected.add(j)
        if line.startswith('NEXUS_INPUT_EVENTS_END'):
            in_events = False
    return '\n'.join(lines[i][:400] for i in sorted(selected))[:12000]


def recent_dispatcher_observations(text):
    """Read dispatcher RecentQueue observations, never infer window delivery.

    Android 11 retains both released/dropped and dispatched inbound events in
    this queue, and the dump does not associate them with target windows. Event
    detail may also be redacted on non-debuggable builds.
    """
    result = {'recent_queue_present': False, 'recent_home_down': False,
              'recent_home_up': False, 'recent_motion_down': False,
              'recent_motion_up': False}
    section = re.search(r'(?ms)^NEXUS_INPUT_DUMPSYS_BEGIN\s*$\n(.*?)^NEXUS_INPUT_DUMPSYS_END rc=0\s*$', text)
    if not section:
        return result
    queue = re.search(r'(?m)^(?P<indent>[ \t]*)RecentQueue: (?:length=[0-9]+|<empty>)\s*$', section.group(1))
    if not queue:
        return result
    result['recent_queue_present'] = True
    rest = section.group(1)[queue.end():]
    indent = len(queue.group('indent').expandtabs(8))
    for line in rest.splitlines():
        if not line.strip():
            continue
        depth = len(line) - len(line.lstrip(' \t'))
        if depth <= indent:
            break
        row = line.strip()
        action = re.search(r'(?i)\baction=(?:ACTION_)?(DOWN|UP)\b', row)
        if not action:
            continue
        action = action.group(1).lower()
        if re.match(r'KeyEvent\(', row) and re.search(r'\bkeyCode=(?:3|KEYCODE_HOME)(?:[,)]|$)', row):
            result['recent_home_' + action] = True
        elif re.match(r'MotionEvent\(', row):
            result['recent_motion_' + action] = True
    return result


def correlate_input_evidence(text):
    """Summarize bounded guest evdev observations, without inventing dispatch proof.

    getevent timestamps and a focused-window snapshot cannot prove that Android
    dispatched an event to that window. Android 11 may compile dispatcher event
    logging out entirely; a future verifier needs event-specific, current-boot
    dispatch records correlated to these probes. Missing/truncated capture,
    device changes and out-of-order events must fail closed.
    """
    result = {'capture_complete': False, 'evdev_home': False, 'evdev_touch': False,
              'dispatcher_key_verified': False, 'dispatcher_touch_verified': False,
              'guest_input_verified': False,
              'reason': 'event-specific dispatcher delivery correlation unavailable'}
    result.update(recent_dispatcher_observations(text))
    # Policy and global pointer-monitor observations are not window delivery.
    # In particular, these constant markers carry no event identity or target.
    result.update({'policy_key_marker_observed': False, 'pointer_monitor_marker_observed': False})
    dispatch = re.search(r'(?ms)^NEXUS_INPUT_DISPATCH_LOG_BEGIN\s*$\n(.*?)^NEXUS_INPUT_DISPATCH_LOG_END rc=0\s*$', text)
    if dispatch:
        for line in dispatch.group(1).splitlines():
            if re.search(r'\bNexusInputVerifier(?:\s*\(\s*\d+\))?\s*:', line):
                if 'NEXUS_INPUT_DELIVERED type=POLICY_KEY key=3' in line:
                    result['policy_key_marker_observed'] = True
                if 'NEXUS_INPUT_DELIVERED type=POINTER_TOUCH' in line:
                    result['pointer_monitor_marker_observed'] = True

    match = re.search(r'(?ms)^NEXUS_INPUT_EVENTS_BEGIN\s*$\n(.*?)^NEXUS_INPUT_EVENTS_END rc=(\d+)\s*$', text)
    if not match:
        result['reason'] = 'complete bounded getevent capture unavailable'
        return result
    result['capture_complete'] = True
    event = re.compile(r'^\[\s*([0-9]+(?:\.[0-9]+)?)\]\s+(/dev/input/event[0-9]+):\s+(\S+)\s+(\S+)\s+(\S+)')
    by_device = {}
    for line in match.group(1).splitlines():
        item = event.match(line.strip())
        if not item:
            continue
        ts, dev, typ, code, value = item.groups()
        by_device.setdefault(dev, []).append((float(ts), typ.upper(), code.upper(), value.upper()))
    # Each probe must be ordered on one evdev node. Distinct nodes are allowed
    # for a keyboard and touchscreen. Window bounded to avoid joining old input.
    for records in by_device.values():
        for i, (t, typ, code, val) in enumerate(records):
            if typ in ('EV_KEY', '0001') and code in ('KEY_HOMEPAGE', '00AC') and val in ('DOWN', '00000001'):
                result['evdev_home'] |= any(t <= u <= t + 5 and ty in ('EV_KEY', '0001') and
                    co in ('KEY_HOMEPAGE', '00AC') and va in ('UP', '00000000')
                    for u, ty, co, va in records[i+1:])
            if typ in ('EV_ABS', '0003') and code in ('ABS_MT_TRACKING_ID', '0039') and val not in ('FFFFFFFF', '-1'):
                later = [(u, ty, co, va) for u, ty, co, va in records[i+1:] if t <= u <= t + 5]
                axes = set()
                for _, ty, co, _ in later:
                    if ty in ('EV_ABS', '0003') and co in ('ABS_MT_POSITION_X', '0035'):
                        axes.add('x')
                    if ty in ('EV_ABS', '0003') and co in ('ABS_MT_POSITION_Y', '0036'):
                        axes.add('y')
                    if ty in ('EV_SYN', '0000') and co in ('SYN_REPORT', '0000') and axes == {'x', 'y'}:
                        result['evdev_touch'] = True
                        break
    return result


def extract_launcher_gate_diagnostic(text):
    """Select the bounded last gate dump without inferring that a gate passed."""
    pattern = re.compile(r'(?i)mCurrentFocus|mFocusedApp|FocusedWindows|FocusedApplications|'
                         r'displayId=0|QuickstepLauncher|Displayed com\.android\.launcher3|'
                         r'Exception|Error|timed? out|permission denied')
    return '\n'.join(line[:500] for line in text.splitlines() if pattern.search(line))[-9000:]


def extract_window_state(text):
    """Retain real window/layer state, without inferring successful rendering."""
    lines = text.splitlines()
    selected = set()
    for i, line in enumerate(lines):
        if re.search(r'(?i)QuickstepLauncher|FallbackHome|mDrawState|HAS_DRAWN|isVisible|mCurrentFocus|mFocusedApp|NEXUS_(?:HOME_DUMPSYS|DUMPSYS|SF_DUMP|HOTPLUG_SF)', line):
            selected.add(i)
            if re.search(r'(?i)Window #.*(?:QuickstepLauncher|FallbackHome)', line):
                selected.update(range(i, min(len(lines), i + 35)))
    return '\n'.join(lines[i][:500] for i in sorted(selected))[:9000]


def extract_sf_runtime_evidence(text):
    """Keep bounded SF dump power/layer lines, not noisy logcat matches."""
    lines = text.splitlines()
    selected = set()
    allowed = set()
    inside = False
    for i, line in enumerate(lines):
        if re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_BEGIN', line):
            inside = True
        if inside:
            allowed.add(i)
        if inside and re.search(r'(?i)power.?mode|\bDPMS\b|active.?buffer|alpha[=: ]|QuickstepLauncher|'
                                r'display device|display state', line):
            selected.update(range(max(0, i - 1), min(len(lines), i + 4)))
        if re.match(r'NEXUS_(?:SF_DUMP|HOTPLUG_SF)_END', line):
            inside = False
    return '\n'.join(lines[i][:400] for i in sorted(selected & allowed))[:6000]


def extract_hotplug_evidence(text):
    """Report connector and compositor observations, without inferring callbacks."""
    lines = text.splitlines()
    pattern = re.compile(r'(?i)NEXUS_HOTPLUG_|NEXUS_COMPOSER_|NEXUS_DRM_|NEXUS_HWC_LOG_|'
                         r'hotplug|onHotplug|Virtual-1|drmMode|drmSet|'
                         r'DrmHwcTwo|hwc-drm|pipeline|primary plane|plane resources|universal plane|atomic cap|master access|CommitFrame|PresentDisplay|NULL-DISPLAY|'
                         r'display.*(?:disconnected|connected)|CRTC|ACTIVE[=:]')
    selected = set()
    for i, line in enumerate(lines):
        if pattern.search(line):
            selected.add(i)
        if line.startswith('NEXUS_DRM_FILE '):
            selected.update(range(i, min(len(lines), i+12)))
        if line.startswith('NEXUS_DRM_EARLY_PARAMETER '):
            selected.update(range(i, min(len(lines), i+2)))
        if line.startswith('NEXUS_COMPOSER_PID '):
            selected.update(range(i, min(len(lines), i+25)))
    return '\n'.join(lines[i][:400] for i in sorted(selected))[:12000]


def extract_allocator_evidence(text):
    """Select allocator and mapper lifecycle observations, not inferred success."""
    pattern = re.compile(r'(?i)NEXUS_ALLOCATOR_|graphics[.]allocator|graphics[.]mapper|'
                         r'vendor[.]gralloc-2-0|gralloc[.](?:gbm|default)|'
                         r'(?:linker|hw_get_module).*gralloc')
    lines = [line[:500] for line in text.splitlines() if pattern.search(line)]
    return '\n'.join(lines[:100])[:12000]


def extract_composition_evidence(text):
    """Separate presentation failures from noisy unsupported layer metadata."""
    pattern = re.compile(
        r'(?i)NEXUS_COMPOSITION|NEXUS_ALLOCATOR_|NEXUS_COMPOSER_|NEXUS_SF_DUMP|NEXUS_DRM_|NEXUS_DMESG_|NEXUS_HWC_LOG_|'
        r'client composition|composition type|client target|present(?:Display|AndCommit)?|'
        r'page.?flip|atomic commit|drmMode|drm.?hwcomposer|hwcomposer|'
        r'GRALLOC-GBM|GraphicBuffer|EGL_BAD|RenderEngine|'
        r'virtio.?gpu|/dev/dri|permission denied|EACCES|'
        r'connector|crtc|framebuffer|pixel format|display device|active config')
    lines = text.splitlines()
    selected = set()
    for i, line in enumerate(lines):
        if pattern.search(line):
            selected.add(i)
        # The sysfs value appears on a separate line after its path. Preserve
        # it and the adjacent mode list, without interpreting it as a commit.
        if line.startswith('NEXUS_DRM_FILE '):
            selected.update(range(i, min(len(lines), i + 10)))
        if line.startswith('NEXUS_COMPOSER_PID '):
            selected.update(range(i, min(len(lines), i + 60)))
        if line.startswith('NEXUS_ALLOCATOR_MANIFEST_BEGIN') or line.startswith('NEXUS_ALLOCATOR_PID '):
            selected.update(range(i, min(len(lines), i + 45)))
        if line.startswith('NEXUS_COMPOSER_MANIFEST_BEGIN'):
            selected.update(range(i, min(len(lines), i + 40)))
        if line.strip() == '-- drm_hwcomposer --':
            selected.update(range(i, min(len(lines), i + 80)))
    return '\n'.join(lines[i][:400] for i in sorted(selected))[:12000]


def extract_anr_events(text):
    """Select observed ANR event records; do not infer why a thread stalled."""
    pattern = re.compile(r'(?i)am_anr|ANR in |Reason:|Input dispatching timed out|Broadcast of Intent')
    return '\n'.join(line[:500] for line in text.splitlines() if pattern.search(line))[-6000:]


def extract_systemui_anr_main(text):
    """Only same-process SystemUI main stacks from a bounded trace."""
    parts = []
    for block in re.split(r'(?=----- pid \d+ at )', text):
        if not re.search(r'^Cmd line: com[.]android[.]systemui\s*$', block, re.M):
            continue
        main = re.search(r'(?ms)^"main"[^\n]*\n.*?(?=^"[^"\n]+"|^----- end|\Z)', block)
        if main:
            parts.append(block.splitlines()[0] + '\nCmd line: com.android.systemui\n' + main.group(0)[:4500])
    return '\n'.join(parts)[:4500]


def extract_anr_process_summaries(text):
    """Report trace identities and main stacks; traces can also be SIGQUIT samples."""
    result = []
    for block in re.split(r'(?=----- pid \d+ at )', text):
        cmd = re.search(r'^Cmd line: ([^\r\n]+)', block, re.M)
        if not cmd:
            continue
        header = block.splitlines()[0]
        main = re.search(r'(?ms)^"main"[^\n]*\n.*?(?=^"[^"\n]+"|^----- end|\Z)', block)
        result.append(header + '\nCmd line: ' + cmd.group(1)[:200] + '\n' +
                      (main.group(0)[:3500] if main else 'main thread absent'))
    return '\n--- PROCESS ---\n'.join(result)[:12000]


def inspect(source, output, allow_journal_replay=False, capture_crashes=None):
    output.mkdir(exist_ok=False)
    image = output / 'data.raw'
    size = 0
    with gzip.open(source, 'rb') as src, image.open('xb') as dst:
        while chunk := src.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_IMAGE:
                raise ValueError('decompressed partition exceeds bound')
            dst.write(chunk)
    with image.open('rb') as f:
        f.seek(1080)
        if f.read(2) != b'\x53\xef':
            raise ValueError('snapshot is not ext filesystem')
    replayed_note = 'no journal replay'
    if allow_journal_replay:
        info = replay_journal(image)
        replayed_note = f'userspace journal_only replay ({info[:240]})'
    if capture_crashes is not None:
        capture_crash_files(image, capture_crashes)
    # Snapshot evidence is not a live dumpsys at the deadline: emit both
    # missing-file status and last observed records rather than infer state.
    trigger = output / 'nexus-home-trigger.log'
    command(image, f'dump /nexus-home-trigger.log {trigger}')
    if trigger.is_file() and trigger.stat().st_size <= MAX_FILE:
        text = trigger.read_text(encoding='utf-8', errors='replace')
        matches = [line for line in text.splitlines() if re.search(
            r'(?i)NEXUS_|User #\d+|state=RUNNING_[A-Z_]+|mCurrentFocus|mFocusedApp|mResumedActivity|'
            r'QuickstepLauncher|FallbackHome|Error:|Exception', line)]
        emit_notice('HOME_TRIGGER_EVIDENCE', '\n'.join(matches)[:3000])
    else:
        emit_notice('HOME_TRIGGER_EVIDENCE', 'not captured')
    for name in ('nexus-sysserver3.log', 'nexus-events.buf', 'nexus-graphics-diag.log',
                 'nexus-user-home-0.log', 'nexus-user-home-30.log'):
        dest = output / ('deadline-' + name)
        command(image, f'dump /{name} {dest}')
        if not dest.is_file():
            if name.startswith('nexus-user-home-'):
                emit_notice('DEADLINE_' + name.replace('.', '_'), 'not captured')
            continue
        if dest.stat().st_size > MAX_FILE:
            raise ValueError('oversized deadline log: ' + name)
        selected = extract_deadline_evidence(dest.read_text(encoding='utf-8', errors='replace'))
        if selected:
            emit_notice('DEADLINE_' + name.replace('.', '_'), selected[-3000:])
    # Boot DY4 reached a resumed home with a completed boot, yet scanout
    # stayed black: the composition story lives in the SF/composer logs the
    # DIAG dumps, and the launcher gate wrote its dumpsys snapshots next to
    # them. Emit them before the /anr listing can abort the flow.
    for extra in ('nexus-preactivate.log', 'nexus-composition.log', 'nexus-hotplug.log',
                  'nexus-launcher-window.tmp', 'nexus-launcher-input.tmp',
                  'nexus-launcher-displayed.tmp'):
        dest = output / ('gfx-' + extra.replace('/', '_'))
        try:
            command(image, f'dump /{extra} {dest}')
        except Exception:
            continue
        if dest.is_file() and dest.stat().st_size > 0:
            emit_notice('GFX_EVIDENCE_' + extra.replace('/', '_').replace('.', '_'),
                        dest.read_text(encoding='utf-8', errors='replace')[-3000:])
        else:
            emit_notice('GFX_EVIDENCE_' + extra.replace('/', '_').replace('.', '_'),
                        'absent on the exported data partition')
    # Stack sampler (nexus.watchdog_stack_diagnostic=1): the sampler log names
    # each captured backtrace via NEXUS_STACK_SAMPLE lines; dump each file and
    # emit bounded thread/frame selections so a stalled first draw's native
    # stack reaches the check-run annotations without artifact downloads.
    stack_sampler = output / 'nexus-stack-sampler.log'
    try:
        data_root = command(image, 'ls -p /').stdout
    except Exception:
        data_root = ''
    emit_notice('DATA_ROOT_LISTING', (data_root or '(empty listing)')[-2500:])
    command(image, f'dump /nexus-stack-sampler.log {stack_sampler}')
    if stack_sampler.is_file() and stack_sampler.stat().st_size > 0:
        sampler_text = stack_sampler.read_text(encoding='utf-8', errors='replace')
        emit_notice('STACK_SAMPLER_LOG', sampler_text[:3000])
        samples = re.findall(
            r'NEXUS_STACK_SAMPLE count=(\d+) tag=(\S+) pid=(\d+) rc=(\d+)', sampler_text)
        # The emitting step keeps only its first ~10 ::notice:: lines, and the
        # deadline section already spends three. Fit the whole stack story into
        # five notices: keep thread blocks whose frames touch the graphics or
        # render stack, sample newest-first, pack chunks tightly.
        interesting = re.compile(
            r'swiftshader|libhwui|libEGL|libGLESv2|[Gg]ralloc|Skia|skiagl|'
            r'RenderThread|android\.ui|HardwareRenderer|"main"', re.I)
        texts = []
        for count, tag, pid, rc in reversed(samples):
            if len(texts) >= 5:
                break
            name = 'nexus-stack-%s-%s.log' % (tag, count)
            dest = output / ('stack-' + name)
            try:
                command(image, f'dump /{name} {dest}')
            except Exception:
                continue
            if not dest.is_file() or dest.stat().st_size > MAX_FILE:
                continue
            body = dest.read_text(encoding='utf-8', errors='replace')
            blocks, current = [], []
            for line in body.splitlines():
                if line.startswith('----- '):
                    if current:
                        blocks.append(current)
                    current = [line]
                elif current:
                    current.append(line)
            if current:
                blocks.append(current)
            kept = [b for b in blocks if interesting.search('\n'.join(b))]
            if not kept:
                continue
            texts.append('STACK_DUMP %s sample=%s rc=%s\n' % (tag, count, rc) +
                         '\n'.join(line[:130] for b in kept for line in b))
        packed = '\n\n'.join(texts)
        for index in range(0, len(packed), 2800):
            if index // 2800 >= 5:
                break
            emit_notice('STACK_DUMP_%d' % (index // 2800), packed[index:index + 2800])
        if not packed:
            emit_notice('STACK_DUMP_none',
                        'no graphics/render thread frames kept in %d samples' % len(samples))
    else:
        emit_notice('STACK_SAMPLER_LOG',
                    'not captured or empty on the exported data partition')
    # Who held DRM master: the master-matrix monitor samples the debugfs
    # clients table (or /proc holder lists) and the primary-order monitor
    # tracks composer/allocator card0 opens. Their logs name the holder the
    # composer's 300 EBUSY retries saw.
    for extra in ('nexus-master-matrix-root.tmp', 'nexus-master-matrix.log',
                  'local/tmp/nexus-primary-order.log'):
        dest = output / ('master-' + extra.replace('/', '_'))
        try:
            command(image, f'dump /{extra} {dest}')
        except Exception:
            continue
        if dest.is_file() and dest.stat().st_size > 0:
            emit_notice('MASTER_EVIDENCE_' + extra.replace('/', '_').replace('.', '_'),
                        dest.read_text(encoding='utf-8', errors='replace')[-2600:])
    input_log = output / 'input-diagnostic.log'
    command(image, f'dump /nexus-input-diag.log {input_log}')
    if input_log.is_file() and input_log.stat().st_size <= MAX_FILE:
        input_text = input_log.read_text(encoding='utf-8', errors='replace')
        emit_notice('INPUT_CORRELATION', json.dumps(correlate_input_evidence(input_text)))
        selected = extract_input_evidence(input_text)
        for index in range(0, len(selected), 3000):
            emit_notice('INPUT_EVIDENCE_' + str(index // 3000), selected[index:index + 3000])
    else:
        emit_notice('INPUT_EVIDENCE', 'not captured')
    # These are last-written temporary gate snapshots, not necessarily simultaneous.
    for name in ('nexus-launcher-window.tmp', 'nexus-launcher-input.tmp',
                 'nexus-launcher-displayed.tmp', 'nexus-launcher-focus-recheck.tmp',
                 'nexus-launcher-input-recheck.tmp'):
        dest = output / ('gate-' + name)
        command(image, f'dump /{name} {dest}')
        if not dest.is_file() or dest.stat().st_size > MAX_FILE:
            emit_notice('LAUNCHER_GATE_' + name.replace('.', '_'), 'not captured')
            continue
        selected = extract_launcher_gate_diagnostic(dest.read_text(encoding='utf-8', errors='replace'))
        if not selected:
            emit_notice('LAUNCHER_GATE_' + name.replace('.', '_'), 'empty or no matching records')
        for index in range(0, len(selected), 3000):
            emit_notice('LAUNCHER_GATE_' + name.replace('.', '_') + '_' + str(index // 3000),
                        selected[index:index + 3000])
    for name in ('nexus-composition.log', 'nexus-hotplug.log'):
        dest = output / ('sf-runtime-' + name)
        command(image, f'dump /{name} {dest}')
        if dest.is_file() and dest.stat().st_size <= MAX_FILE:
            selected = extract_sf_runtime_evidence(dest.read_text(encoding='utf-8', errors='replace'))
            if selected:
                emit_notice('SF_RUNTIME_' + name.replace('.', '_'), selected[:3000])
    # Trace_N is used on this guest, not only anr_* or traces.txt. Capture
    # process identities and main stacks after gate evidence and before broader notices exhaust the
    # Actions annotation budget. Contents are observations, not a diagnosis.
    listing = command(image, 'ls -p /anr').stdout
    count = 0
    for line in sorted(listing.splitlines(), reverse=True):
        parts = line.split('/')
        if len(parts) < 7 or not re.fullmatch(r'100[0-7]{3}', parts[2]):
            continue
        name, size = parts[5], parts[6]
        if not re.fullmatch(r'(?:anr_[A-Za-z0-9_.-]+|traces\.txt|trace_[0-9]+)', name):
            continue
        if not size.isdigit() or int(size) > MAX_FILE:
            continue
        dest = output / ('early-anr-' + name)
        command(image, f'dump /anr/{name} {dest}')
        if dest.is_file():
            count += 1
            selected = extract_anr_process_summaries(dest.read_text(encoding='utf-8', errors='replace'))
            emit_notice('ANR_PROCESS_' + name.replace('.', '_'), selected[:2800])
            if count >= 3:
                break
    # Retain SystemUI-specific stacks and reasons without assuming any stack
    # sample caused a particular dialog. File names are validated before dump.
    for name in ('nexus-events.buf', 'nexus-sysserver3.log', 'nexus-graphics-diag.log'):
        dest = output / ('anr-events-' + name)
        command(image, f'dump /{name} {dest}')
        if dest.is_file() and dest.stat().st_size <= MAX_FILE:
            selected = extract_anr_events(dest.read_text(encoding='utf-8', errors='replace'))
            if selected:
                emit_notice('ANR_EVENTS_' + name.replace('.', '_'), selected[-2800:])
    checked = 0
    for line in sorted(listing.splitlines(), reverse=True):
        parts = line.split('/')
        if len(parts) < 7 or not re.fullmatch(r'100[0-7]{3}', parts[2]):
            continue
        name, size = parts[5], parts[6]
        if not re.fullmatch(r'anr_[A-Za-z0-9_.-]+', name) or not size.isdigit() or int(size) > MAX_FILE:
            continue
        checked += 1
        dest = output / ('systemui-anr-' + name)
        command(image, f'dump /anr/{name} {dest}')
        if dest.is_file():
            selected = extract_systemui_anr_main(dest.read_text(encoding='utf-8', errors='replace'))
            if selected:
                emit_notice('SYSTEMUI_ANR_MAIN_' + name, selected[:2800])
        if checked >= 8:
            break
    # Window/layer samples can be missing or incomplete if dumpsys timed out.
    for name in ('nexus-home-trigger.log', 'nexus-user-home-0.log', 'nexus-user-home-30.log',
                 'nexus-hotplug.log', 'nexus-composition.log'):
        dest = output / ('window-state-' + name)
        command(image, f'dump /{name} {dest}')
        if dest.is_file() and dest.stat().st_size <= MAX_FILE:
            selected = extract_window_state(dest.read_text(encoding='utf-8', errors='replace'))
            for index in range(0, len(selected), 3000):
                emit_notice('WINDOW_STATE_' + name.replace('.', '_') + '_' + str(index // 3000),
                            selected[index:index + 3000])
    # Preserve crash context before broad, potentially noisy annotations.
    for name in ('nexus-crash.buf', 'nexus-crash2.buf', 'nexus-sysserver.log',
                 'nexus-sysserver2.log', 'nexus-sysserver3.log', 'nexus-graphics-diag.log'):
        dest = output / ('zygote-context-' + name)
        command(image, f'dump /{name} {dest}')
        if dest.is_file() and dest.stat().st_size <= MAX_FILE:
            selected = extract_zygote_death_context(dest.read_text(encoding='utf-8', errors='replace'))
            for index in range(0, len(selected), 3000):
                emit_notice('ZYGOTE_CONTEXT_' + name.replace('.', '_') + '_' + str(index // 3000),
                            selected[index:index + 3000])
    for name in ('nexus-events.buf', 'nexus-events.kills', 'nexus-crash.buf',
                 'nexus-crash2.buf', 'nexus-sysserver.log', 'nexus-sysserver2.log',
                 'nexus-sysserver3.log', 'nexus-graphics-diag.log'):
        dest = output / ('network-lifecycle-' + name)
        command(image, f'dump /{name} {dest}')
        if dest.is_file() and dest.stat().st_size <= MAX_FILE:
            selected = extract_networkstack_lifecycle(dest.read_text(encoding='utf-8', errors='replace'))
            for index in range(0, len(selected), 3000):
                emit_notice('NETWORK_LIFECYCLE_' + name.replace('.', '_') + '_' + str(index // 3000),
                            selected[index:index + 3000])
    # Inspect the process-specific ANR trace, not just the event naming a service.
    anr_listing = command(image, 'ls -p /anr').stdout
    emit_notice('ANR_LISTING', anr_listing[-2500:])
    for line in anr_listing.splitlines():
        parts = line.split('/')
        if len(parts) < 7 or not re.fullmatch(r'100[0-7]{3}', parts[2]):
            continue
        name, size = parts[5], parts[6]
        if not re.fullmatch(r'(?:anr_[A-Za-z0-9_.-]+|traces\.txt)', name) or not size.isdigit() or int(size) > MAX_FILE:
            continue
        dest = output / ('captured-' + name)
        command(image, f'dump /anr/{name} {dest}')
        if not dest.is_file():
            continue
        text = dest.read_text(encoding='utf-8', errors='replace')
        for block in re.split(r'(?=----- pid \d+ at )', text):
            if re.search(r'Cmd line: com\.android\.networkstack\.process', block):
                main = re.search(r'(?ms)^"main".*?(?=^"[^"\n]+"|^----- end|\Z)', block)
                emit_notice('NETWORKSTACK_ANR_' + name.replace('.', '_'),
                            (block[:800] + '\n' + (main.group(0) if main else 'main thread absent'))[:7000])
    # Connector evidence must not be crowded out by mapper library maps.
    for name in ('nexus-drm-early.log', 'nexus-hotplug.log', 'nexus-composition.log', 'nexus-sysserver.log', 'nexus-sysserver2.log',
                 'nexus-sysserver3.log', 'nexus-graphics-diag.log'):
        dest = output / ('hotplug-' + name)
        command(image, f'dump /{name} {dest}')
        if not dest.is_file() or dest.stat().st_size > MAX_FILE:
            if name == 'nexus-composition.log':
                emit_notice('HOTPLUG_COMPOSITION', 'not captured')
            continue
        selected = extract_hotplug_evidence(dest.read_text(encoding='utf-8', errors='replace'))
        for index in range(0, len(selected), 3000):
            emit_notice('HOTPLUG_' + name.replace('.', '_') + '_' + str(index // 3000),
                        selected[index:index + 3000])
    # Publish allocator observations separately, ahead of broad noisy HWC logs.
    for name in ('nexus-composition.log', 'nexus-sysserver.log', 'nexus-sysserver2.log',
                 'nexus-sysserver3.log', 'nexus-graphics-diag.log'):
        dest = output / ('allocator-' + name)
        command(image, f'dump /{name} {dest}')
        if not dest.is_file() or dest.stat().st_size > MAX_FILE:
            if name == 'nexus-composition.log':
                emit_notice('ALLOCATOR_COMPOSITION', 'not captured')
            continue
        selected = extract_allocator_evidence(dest.read_text(encoding='utf-8', errors='replace'))
        for index in range(0, len(selected), 3000):
            emit_notice('ALLOCATOR_' + name.replace('.', '_') + '_' + str(index // 3000),
                        selected[index:index + 3000])
    # Early startup records may have scrolled out of post-boot logcat.
    for name in ('nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-sysserver3.log', 'nexus-graphics-diag.log'):
        dest = output / ('hwc-init-' + name)
        command(image, f'dump /{name} {dest}')
        if not dest.is_file() or dest.stat().st_size > MAX_FILE:
            continue
        selected = extract_hwc_initialization(dest.read_text(encoding='utf-8', errors='replace'))
        for index in range(0, len(selected), 3000):
            emit_notice('HWC_INIT_' + name.replace('.', '_') + '_' + str(index // 3000),
                        selected[index:index + 3000])
    # Give graphics diagnosis a separate bounded budget before stack traces;
    # do not label optional metadata UNSUPPORTED as a failed presentation.
    for name in ('nexus-composition.log', 'nexus-sysserver.log', 'nexus-sysserver2.log',
                 'nexus-sysserver3.log', 'nexus-graphics-diag.log'):
        dest = output / ('composition-' + name)
        command(image, f'dump /{name} {dest}')
        if not dest.is_file() or dest.stat().st_size > MAX_FILE:
            continue
        selected = extract_composition_evidence(dest.read_text(encoding='utf-8', errors='replace'))
        for index in range(0, len(selected), 3000):
            emit_notice('COMPOSITION_' + name.replace('.', '_') + '_' + str(index // 3000),
                        selected[index:index + 3000])
    # Emit lock-holder evidence first: Actions limits notices per step, and a
    # watchdog's main-only stack cannot identify the thread owning the monitor.
    anr_dir = command(image, 'ls -p /anr').stdout
    emit_notice('LOCK_TRACE_LISTING', anr_dir[-1800:])
    # Newer trace_N files first so nested owners survive Actions notice limits.
    def trace_priority(entry):
        fields = entry.split('/')
        name = fields[5] if len(fields) > 5 else ''
        match = re.fullmatch(r'trace_([0-9]+)', name)
        return (1, int(match.group(1))) if match else (0, 0)
    for entry in sorted(anr_dir.splitlines(), key=trace_priority, reverse=True):
        parts = entry.split('/')
        if len(parts) < 7 or not re.fullmatch(r'100[0-7]{3}', parts[2]):
            continue
        name, size = parts[5], parts[6]
        if (not re.fullmatch(r'(?:anr_[A-Za-z0-9_.-]+|traces\.txt|trace_[0-9]+)', name)
                or not size.isdigit() or int(size) > MAX_FILE):
            continue
        dest = output / ('locktrace-' + name)
        command(image, f'dump /anr/{name} {dest}')
        if dest.is_file():
            text = dest.read_text(encoding='utf-8', errors='replace')
            main = extract_system_server_mains(text)
            if main:
                emit_notice('SYSTEM_SERVER_MAIN_' + name.replace('.', '_'), main[:3500])
            evidence = extract_resolver_lock_threads(text)
            for index in reversed(range(0, len(evidence), 3000)):
                emit_notice('RESOLVER_LOCK_' + name.replace('.', '_') + '_' + str(index // 3000),
                            evidence[index:index + 3000])
    # Correlate launcher crashes with HW bitmap/renderer errors in retained buffers.
    for name in ('nexus-sysserver.log', 'nexus-sysserver2.log', 'nexus-sysserver3.log',
                 'nexus-graphics-diag.log', 'nexus-crash.buf'):
        dest = output / ('launcher-graphics-' + name)
        command(image, f'dump /{name} {dest}')
        if not dest.is_file() or dest.stat().st_size > MAX_FILE:
            continue
        lines = dest.read_text(encoding='utf-8', errors='replace').splitlines()
        chosen = set()
        for i, line in enumerate(lines):
            if re.search(r'(?i)DotRenderer|createHardwareBitmap|hardware bitmap|'
                         r'BitmapRenderer|GraphicBuffer|gralloc|RenderThread|hwui|'
                         r'FATAL EXCEPTION|Failed to allocate|EGL_BAD', line):
                chosen.update(range(max(0, i - 1), min(len(lines), i + 4)))
        evidence = '\n'.join(lines[i] for i in sorted(chosen))[:9000]
        for index in range(0, len(evidence), 3000):
            emit_notice('LAUNCHER_GRAPHICS_' + name.replace('.', '_') + '_' + str(index // 3000),
                        evidence[index:index + 3000])
    for name in ('nexus-user-home-0.log', 'nexus-user-home-30.log'):
        dest = output / name
        command(image, f'dump /{name} {dest}')
        if not dest.is_file() or dest.stat().st_size > MAX_FILE:
            continue
        lines = dest.read_text(encoding='utf-8', errors='replace').splitlines()
        pattern = re.compile(r'(?i)NEXUS_|user.*(?:state|unlock|running|started)|'
                             r'keyguard|mCurrentFocus|mFocusedApp|mResumedActivity|'
                             r'FallbackHome|com\.android\.launcher3|mCurrentUser|'
                             r'crypto|screen_state|mPowerState|card[0-9]+|renderD[0-9]+|graphics')
        evidence = '\n'.join(line for line in lines if pattern.search(line))[:14000]
        for index in range(0, len(evidence), 3500):
            emit_notice('USER_HOME_RUNTIME_' + name.replace('.', '_') + '_' + str(index // 3500),
                        evidence[index:index + 3500])
    for name in ('nexus-events.buf', 'nexus-sysserver.log', 'nexus-sysserver2.log',
                 'nexus-sysserver3.log', 'nexus-graphics-diag.log'):
        dest = output / ('user-home-' + name)
        command(image, f'dump /{name} {dest}')
        if dest.is_file() and dest.stat().st_size <= MAX_FILE:
            evidence = extract_user_home_evidence(dest.read_text(encoding='utf-8', errors='replace'))
            if evidence:
                for index in range(0, len(evidence), 3500):
                    emit_notice('USER_HOME_' + name.replace('.', '_') + '_' + str(index // 3500),
                                evidence[index:index + 3500])
    # Focused lines name the process/component and any ActivityManager exit or
    # low-memory event; a disconnect by itself does not establish its cause.
    for name in ('nexus-events.buf', 'nexus-events.kills', 'nexus-sysserver.log',
                 'nexus-sysserver2.log', 'nexus-sysserver3.log', 'nexus-graphics-diag.log'):
        dest = output / ('network-focus-' + name)
        command(image, f'dump /{name} {dest}')
        if not dest.is_file() or dest.stat().st_size > MAX_FILE:
            continue
        lines = dest.read_text(encoding='utf-8', errors='replace').splitlines()
        matches = [line for line in lines if re.search(
            r'(?i)networkstack|network stack|am_proc_died|am_kill|lowmemorykiller', line)]
        if matches:
            emit_notice('NETWORK_FOCUS_' + name.replace('.', '_'), '\n'.join(matches[-20:])[-2800:])
    # Crash blocks must be emitted before broad inventories, or Actions' limit
    # on annotations per step can discard the relevant lines.
    for name in ('nexus-crash.buf', 'nexus-sysserver.log', 'nexus-sysserver2.log',
                 'nexus-sysserver3.log', 'nexus-graphics-diag.log'):
        dest = output / ('crash-context-' + name)
        command(image, f'dump /{name} {dest}')
        if dest.is_file() and dest.stat().st_size <= MAX_FILE:
            evidence = extract_crash_blocks(dest.read_text(encoding='utf-8', errors='replace'))
            if evidence:
                emit_notice('CRASH_CONTEXT_' + name.replace('.', '_'), evidence)
    root_listing = command(image, 'ls -p /')
    listing = command(image, 'ls -p /tombstones')
    names = parse_listing(listing.stdout)
    emit_notice('DATA_ROOT_AND_TOMBSTONES', (
        f'mode={replayed_note}\nroot:\n{root_listing.stdout[-1200:]}\ntombstones:\n{listing.stdout[-1500:]}'
    ))
    reports = output / 'tombstones'
    reports.mkdir()
    for index, name in enumerate(names):
        dest = reports / name
        command(image, f'dump /tombstones/{name} {dest}')
        if not dest.is_file() or dest.stat().st_size > MAX_FILE:
            raise ValueError('debugfs did not produce expected bounded tombstone')
        text = dest.read_text(encoding='utf-8', errors='replace')
        if index < 2:
            headline = '\n'.join(text.splitlines()[:95])[-8000:]
            emit_notice(f'TOMBSTONE_DETAIL_{name}', headline)
    emit_notice('TOMBSTONE_FILES', f'{len(names)}; {replayed_note}')
    diag = output / 'graphics-diag.log'
    command(image, f'dump /nexus-graphics-diag.log {diag}')
    if diag.is_file() and diag.stat().st_size > 0:
        if diag.stat().st_size > MAX_FILE:
            raise ValueError('oversized diagnostic log')
        raw_lines = diag.read_text(encoding='utf-8', errors='replace').splitlines()
        seen = set()
        lines = []
        for line in raw_lines:
            if line not in seen:
                seen.add(line)
                lines.append(line)
        for tag, pattern in {
            'properties': r'NEXUS_GRAPHICS_DIAG|NEXUS_PROPERTY|/dev/dri|card0|renderD128|/dev/input|event[0-9]|/dev/binder|/dev/ashmem',
            'composer': r'(?i)hwcomposer|surfaceflinger|drm|gralloc|composer|EGL|swiftshader|minigbm|virtio_gpu|linker|RenderEngine',
            'all_errors': r'\s[EF]\s+[^:]+:',
            'input_and_boot': r'(?i)EventHub|InputReader|bootanim|SystemServer|ActivityManager|WindowManager|PackageManager|Launcher',
            'zygote_and_apex': r'(?i)zygote|icu|apex|tzdata|i18n|abort|fatal|avc:\s*denied',
            # The framework's own startup timeline, in order, without filters.
            'system_server': r'SystemServer|ActivityManager|ActivityTaskManager|WindowManager|Launcher3|dex2oat|PerformDexOpt|SystemServerInit',
            'composer_errors': r'(?i)CompositionEngine|setLayerBuffer|setLayerName|Unsupported|allocate|GraphicBuffer|gbm_|drm_|virtio_gpu',
        }.items():
            matches = [line for line in lines if re.search(pattern, line)]
            emit_notice(f'GUEST_DIAG_{tag.upper()}', '\n'.join(matches[:110])[:8500])
    else:
        if diag.exists():
            diag.unlink()
        emit_notice('GUEST_DIAG_UNAVAILABLE', f'missing or empty ({replayed_note})')
    # Earlier snapshots can contain additional unfiltered buffers beyond the
    # selective serial and graphics annotations. Keep each bounded independently.
    for name in ('nexus-graphics-diag.log', 'nexus-sysserver.log',
                 'nexus-sysserver2.log', 'nexus-sysserver3.log', 'nexus-crash.buf'):
        dest = output / name
        command(image, f'dump /{name} {dest}')
        if not dest.is_file():
            continue
        if dest.stat().st_size > MAX_FILE:
            raise ValueError('oversized guest log: ' + name)
        evidence = extract_log_evidence(dest.read_text(encoding='utf-8', errors='replace'))
        if evidence:
            # Print chunks below GitHub's per-annotation cap.
            for index in range(0, min(len(evidence), 24000), 3000):
                emit_notice('NETWORK_HOME_' + name.replace('.', '_') + '_' + str(index // 3000),
                            evidence[index:index + 3000])
    image.unlink()
    return names


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('snapshot', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--replay-journal', action='store_true')
    p.add_argument('--capture-crashes', type=Path, help='Copy bounded raw crash files from disposable snapshot')
    args = p.parse_args()
    inspect(args.snapshot, args.output, allow_journal_replay=args.replay_journal,
            capture_crashes=args.capture_crashes)


if __name__ == '__main__':
    main()
